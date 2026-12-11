"""myAISky — AI Weather & Agent Monitoring Dashboard (백엔드)

실행(프로젝트 루트에서):  uvicorn backend.main:app --reload --port 8000   (Windows: run.bat)
화면은 frontend/ 폴더(index.html · css · js · images)를 그대로 내보낸다.
받아 온 기상 데이터는 backend/weather_logs.db(SQLite)에 쌓인다(관측 시각마다 한 줄, 10분마다 자동 수집).

기상청 단기예보 조회서비스(공공데이터포털)를 쓴다. 설정은 프로젝트 루트의 .env 또는 환경 변수:
  KMA_SERVICE_KEY  인증키(필수, .env 는 git 에 올라가지 않는다)
  KMA_BASE_URL     https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0
  MYAISKY_NX / MYAISKY_NY   기본 격자 좌표(기본 60, 127 = 서울 시청). 브라우저 위치 허용 시 내 위치 격자를 쓴다
데이터 출처는 Korea Meteorological Administration (KMA) 하나다.
  현재값·지난 12시간: 초단기실황(getUltraSrtNcst) · 앞으로 6시간: 초단기예보 · 앞으로 12시간 그래프: 단기예보
기상청이 잠시 실패하면 마지막으로 받은 값을 그대로 보여 주고, 한 번도 못 받았으면 예시 값을 보여 준다.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
from collections import deque
from logging.handlers import RotatingFileHandler
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import requests
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend import database as db

BASE_DIR = Path(__file__).resolve().parent          # backend/
FRONTEND_DIR = BASE_DIR.parent / "frontend"         # frontend/
KST = timezone(timedelta(hours=9))


def _load_dotenv(path: Path) -> None:
    """프로젝트 루트 .env 를 읽어 환경 변수로 넣는다(이미 있는 값은 덮지 않는다). 외부 패키지 없이."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv(BASE_DIR.parent / ".env")

# 기본 위치(위치 권한이 없을 때): 서울 시청 일대(기상청 격자 60,127). 브라우저가 내 위치를 알려 주면 그 격자로 바뀐다
LOCATION = {
    "name": os.getenv("MYAISKY_CITY", "서울"),
    "nx": int(os.getenv("MYAISKY_NX", "60")),
    "ny": int(os.getenv("MYAISKY_NY", "127")),
}
def grid_to_latlon(nx: int, ny: int) -> tuple[float, float]:
    """기상청 격자(nx, ny) → 위경도. 기상청 람베르트 정각원추도법 역변환(격자 간격 5km)."""
    RE, GRID, SLAT1, SLAT2, OLON, OLAT, XO, YO = 6371.00877, 5.0, 30.0, 60.0, 126.0, 38.0, 43, 136
    D = math.pi / 180
    re = RE / GRID
    s1, s2, olon, olat = SLAT1 * D, SLAT2 * D, OLON * D, OLAT * D
    sn = math.log(math.cos(s1) / math.cos(s2)) / math.log(math.tan(math.pi / 4 + s2 / 2) / math.tan(math.pi / 4 + s1 / 2))
    sf = math.tan(math.pi / 4 + s1 / 2) ** sn * math.cos(s1) / sn
    ro = re * sf / math.tan(math.pi / 4 + olat / 2) ** sn
    xn, yn = nx - XO, ro - (ny - YO)
    ra = math.copysign(math.sqrt(xn * xn + yn * yn), sn)
    alat = 2 * math.atan((re * sf / ra) ** (1 / sn)) - math.pi / 2
    theta = 0.0 if xn == 0 else (math.pi / 2 if yn == 0 else math.atan2(xn, yn))
    return round(alat / D, 4), round((theta / sn + olon) / D, 4)


def latlon_to_grid(lat: float, lon: float) -> tuple[int, int]:
    """위경도 → 기상청 격자(nx, ny). grid_to_latlon 의 정변환."""
    RE, GRID, SLAT1, SLAT2, OLON, OLAT, XO, YO = 6371.00877, 5.0, 30.0, 60.0, 126.0, 38.0, 43, 136
    D = math.pi / 180
    re = RE / GRID
    s1, s2, olon, olat = SLAT1 * D, SLAT2 * D, OLON * D, OLAT * D
    sn = math.log(math.cos(s1) / math.cos(s2)) / math.log(math.tan(math.pi / 4 + s2 / 2) / math.tan(math.pi / 4 + s1 / 2))
    sf = math.tan(math.pi / 4 + s1 / 2) ** sn * math.cos(s1) / sn
    ro = re * sf / math.tan(math.pi / 4 + olat / 2) ** sn
    ra = re * sf / math.tan(math.pi / 4 + lat * D / 2) ** sn
    theta = lon * D - olon
    if theta > math.pi:
        theta -= 2 * math.pi
    if theta < -math.pi:
        theta += 2 * math.pi
    theta *= sn
    return int(ra * math.sin(theta) + XO + 0.5), int(ro - ra * math.cos(theta) + YO + 0.5)


# 기상청 격자 범위(한반도 영역). 밖이면 기상청 자료가 없다
GRID_NX_RANGE, GRID_NY_RANGE = (1, 149), (1, 253)
# 브라우저가 알려 준 내 위치의 격자를 기억하는 파일(정확한 좌표는 저장하지 않는다)
LOCATION_FILE = BASE_DIR / "my_location.json"
LOCATION_MODE = "default"   # default = .env 기본 위치 · browser = 브라우저가 알려 준 내 위치
GRID_LAT, GRID_LON = 0.0, 0.0


def _apply_grid(nx: int, ny: int) -> None:
    """현재 격자를 바꾸고, 표시·지역 이름용 위경도를 그 격자 중심으로 맞춘다."""
    global GRID_LAT, GRID_LON
    LOCATION["nx"], LOCATION["ny"] = nx, ny
    GRID_LAT, GRID_LON = grid_to_latlon(nx, ny)


_apply_grid(LOCATION["nx"], LOCATION["ny"])
try:  # 지난번에 브라우저가 알려 준 위치가 있으면 그걸로 시작(자동 수집도 그 위치)
    _saved = json.loads(LOCATION_FILE.read_text(encoding="utf-8"))
    LOCATION_MODE = "browser"
    _apply_grid(int(_saved["nx"]), int(_saved["ny"]))
except (OSError, ValueError, KeyError):
    pass

KMA_KEY = os.getenv("KMA_SERVICE_KEY", "").strip()
KMA_BASE_URL = os.getenv("KMA_BASE_URL", "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0").rstrip("/")
CACHE_SECONDS = 600     # 같은 데이터를 10분 안에 다시 받지 않는다
COLLECT_SECONDS = max(10, int(os.getenv("MYAISKY_COLLECT_SECONDS", "600")))  # 백그라운드 자동 수집 간격(초)
HTTP_TIMEOUT = 8


# ── 데이터 모델 ──────────────────────────────────────────────
class TrendPoint(BaseModel):
    time: str          # "HH:MM"
    temperature: float


class ForecastPoint(BaseModel):
    time: str          # "HH:MM"
    temperature: float
    condition: str
    icon: str


class WeatherData(BaseModel):
    location: str
    temperature: float            # ℃
    humidity: Optional[float]     # %
    wind_speed: Optional[float]   # m/s
    rain_1h: Optional[float] = None  # 1시간 강수량(mm)
    condition: str                # 맑음·구름많음·흐림·비·눈 …
    icon: str
    source: str                   # Korea Meteorological Administration (KMA) / 예시 데이터
    provider: Optional[str] = None  # 제공 기관·서비스 이름
    grid: Optional[str] = None    # 기상청 격자 "nx,ny"
    area: Optional[str] = None    # 격자가 가리키는 행정구역(예: 서울특별시 종로구 익선동)
    location_mode: str = "default"  # browser = 내 위치 · default = .env 기본 위치
    lat: Optional[float] = None   # 격자 중심 위경도
    lon: Optional[float] = None
    observed_at: str              # 관측(기준) 시각, KST ISO
    fetched_at: str               # 서버가 받은 시각, KST ISO
    trend: list[TrendPoint] = []  # 지난 12시간(실황) + 지금 + 앞으로 12시간(단기예보) 기온
    trend_now: Optional[int] = None  # trend 에서 '지금'의 자리
    stale: bool = False           # 기상청이 잠시 실패해 마지막 값을 다시 보여 주는 중
    forecast: list[ForecastPoint] = []  # 기상청 초단기예보 앞으로 6시간


class LogEntry(BaseModel):
    time: str
    agent: str
    level: str   # INFO · OK · WARN · ERROR
    message: str


# ── 에이전트 로그 (메모리) ────────────────────────────────────
_logs: deque[LogEntry] = deque(maxlen=200)
_lock = threading.Lock()

# 같은 로그를 파일에도 남긴다(재시작해도 남도록). logs/myaisky.log · 1MB씩 5개까지 돌려 쓴다. logs/ 는 git 에 올리지 않는다
LOG_DIR = BASE_DIR.parent / "logs"
_file_log = logging.getLogger("myaisky")
_file_log.propagate = False
if not _file_log.handlers:
    try:
        LOG_DIR.mkdir(exist_ok=True)
        _h = RotatingFileHandler(LOG_DIR / "myaisky.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8")
        _h.setFormatter(logging.Formatter("%(message)s"))
        _file_log.addHandler(_h)
        _file_log.setLevel(logging.INFO)
    except OSError:
        pass  # 파일 로그를 못 쓰면 메모리 로그만 쓴다


def log(agent: str, level: str, message: str) -> None:
    now = datetime.now(KST)
    with _lock:
        _logs.append(LogEntry(time=now.strftime("%H:%M:%S"),
                              agent=agent, level=level, message=message))
    try:
        print(f"[{now:%H:%M:%S}] {level:<5} {agent:<14} {message}", flush=True)  # 터미널에도 찍는다
    except Exception:  # noqa: BLE001  콘솔이 없거나 글자를 못 쓰는 환경에서도 서비스는 계속
        pass
    try:
        _file_log.info(f"{now:%Y-%m-%d %H:%M:%S} [{level}] {agent}: {message}")
    except Exception:  # noqa: BLE001  파일 로그 실패가 서비스를 멈추면 안 된다
        pass


# ── 기상청 단기예보 조회서비스 ────────────────────────────────
# 강수 형태(PTY): 0 없음 · 1 비 · 2 비/눈 · 3 눈 · 5 빗방울 · 6 빗방울눈날림 · 7 눈날림
PTY_MAP = {"1": ("비", "🌧️"), "2": ("비/눈", "🌨️"), "3": ("눈", "❄️"),
           "5": ("빗방울", "🌦️"), "6": ("빗방울·눈날림", "🌨️"), "7": ("눈날림", "🌨️")}
# 하늘 상태(SKY): 1 맑음 · 3 구름많음 · 4 흐림  (낮 아이콘, 밤 아이콘)
SKY_MAP = {"1": ("맑음", "☀️", "🌙"), "3": ("구름많음", "⛅", "☁️"), "4": ("흐림", "☁️", "☁️")}


class KmaError(RuntimeError):
    pass


_area_cache: dict[str, Optional[str]] = {}


def grid_area_name() -> Optional[str]:
    """격자 중심 좌표의 행정구역 이름. OpenStreetMap Nominatim 으로 한 번만 찾고 기억해 둔다."""
    key = f"{GRID_LAT},{GRID_LON}"
    if key in _area_cache:
        return _area_cache[key]
    # 기본 위치에서만 직접 지정한 이름을 쓴다(내 위치일 때는 늘 실제 격자 위치를 찾는다)
    name = (os.getenv("MYAISKY_AREA") or None) if LOCATION_MODE == "default" else None
    if not name:
        try:
            r = requests.get("https://nominatim.openstreetmap.org/reverse",
                             params={"format": "jsonv2", "lat": GRID_LAT, "lon": GRID_LON,
                                     "zoom": 14, "accept-language": "ko"},
                             headers={"User-Agent": "myAISky-dashboard/1.0"}, timeout=HTTP_TIMEOUT)
            a = r.json().get("address", {})
            parts = [a.get("province") or a.get("city") or a.get("state"),
                     a.get("borough") or a.get("county") or a.get("city_district") or a.get("district"),
                     a.get("quarter") or a.get("suburb") or a.get("village") or a.get("neighbourhood")]
            name = " ".join(dict.fromkeys(p for p in parts if p)) or None
            if not name:  # 주소 칸 이름이 다를 때: display_name 을 뒤집어 앞 세 덩어리
                bits = [b.strip() for b in r.json().get("display_name", "").split(",")]
                bits = [b for b in bits if b and not b.isdigit() and b != "대한민국"]
                name = " ".join(reversed(bits[:3])) or None
            log("WeatherAgent", "INFO", f"격자 {LOCATION['nx']},{LOCATION['ny']} 위치 확인 → {name}")
        except Exception as e:  # noqa: BLE001
            log("WeatherAgent", "WARN", f"격자 위치 이름 조회 실패: {e.__class__.__name__}")
            return None  # 실패는 기억하지 않고 다음에 다시 시도
    _area_cache[key] = name
    return name


def _kma_condition(pty: Optional[str], sky: Optional[str], hour: int) -> tuple[str, str]:
    """강수가 있으면 강수 형태, 없으면 하늘 상태로 날씨를 정한다."""
    if pty and pty in PTY_MAP:
        return PTY_MAP[pty]
    night = hour >= 18 or hour < 6
    name, day_icon, night_icon = SKY_MAP.get(sky or "", ("강수 없음", "🌤️", "🌙"))
    return name, night_icon if night else day_icon


SOURCE_KMA = "Korea Meteorological Administration (KMA)"


def _kma_call(operation: str, base: datetime, minute: str, rows: int = 100, retry_hours: int = 1) -> list[dict]:
    """기상청 API 한 번 호출. 아직 발표 전(NO_DATA)이면 retry_hours 앞 발표분으로 한 번 더 시도한다(0이면 안 함)."""
    last_msg = ""
    for back in ((0, retry_hours) if retry_hours else (0,)):
        b = base - timedelta(hours=back)
        params = {
            "serviceKey": KMA_KEY,          # 환경 변수(.env)의 인증키
            "pageNo": 1, "numOfRows": rows, "dataType": "JSON",
            "base_date": b.strftime("%Y%m%d"), "base_time": b.strftime("%H") + minute,
            "nx": LOCATION["nx"], "ny": LOCATION["ny"],
        }
        # requests 예외 문구에는 serviceKey 가 든 URL 이 들어가므로 상태 코드·예외 이름만 남긴다
        try:
            r = requests.get(f"{KMA_BASE_URL}/{operation}", params=params, timeout=HTTP_TIMEOUT)
            r.raise_for_status()
        except requests.HTTPError as e:
            raise KmaError(f"{operation} HTTP {e.response.status_code if e.response is not None else '?'}") from None
        except requests.RequestException as e:
            raise KmaError(f"{operation} 연결 실패: {e.__class__.__name__}") from None
        try:
            res = r.json()["response"]
            code, last_msg = res["header"]["resultCode"], res["header"]["resultMsg"]
        except ValueError:  # 키 오류 등은 JSON 대신 XML 로 온다
            raise KmaError(f"{operation} 응답이 JSON 이 아님: {r.text[:120]}") from None
        except (KeyError, TypeError):
            raise KmaError(f"{operation} 응답 구조가 다름(header 없음)") from None
        if code == "00":
            try:
                items = res["body"]["items"]["item"]
            except (KeyError, TypeError):
                items = None
            if not items:
                raise KmaError(f"{operation} 응답에 items 없음")
            return items
        if code != "03":  # 03 = NO_DATA(아직 발표 전)
            break
    raise KmaError(f"{operation} 실패: {last_msg}")


_past_cache: dict[tuple, float] = {}     # (nx, ny, 관측 시각) → 기온. 지난 관측값은 바뀌지 않는다
_vilage_cache: dict[tuple, dict] = {}    # (nx, ny, 발표 시각) → {예보 시각: 기온}


def kma_past_temps(obs_base: datetime, hours: int = 12) -> list[tuple[datetime, float]]:
    """지난 hours 시간의 매시 정각 기온(초단기실황). 한 번 받은 시각은 기억해서 다시 부르지 않는다."""
    nx, ny = LOCATION["nx"], LOCATION["ny"]
    times = [obs_base - timedelta(hours=h) for h in range(hours, 0, -1)]
    missing = [t for t in times if (nx, ny, t) not in _past_cache]

    def one(t: datetime) -> None:
        try:
            items = _kma_call("getUltraSrtNcst", t, "00", retry_hours=0)
            v = next(float(i["obsrValue"]) for i in items if i["category"] == "T1H")
            _past_cache[(nx, ny, t)] = v
        except Exception:  # noqa: BLE001 — 빠진 시각은 그래프에서 건너뛴다
            pass

    if missing:
        with ThreadPoolExecutor(max_workers=6) as ex:
            list(ex.map(one, missing))
    return [(t, _past_cache[(nx, ny, t)]) for t in times if (nx, ny, t) in _past_cache]


def kma_future_temps(obs_base: datetime, hours: int = 12) -> list[tuple[datetime, float]]:
    """앞으로 hours 시간의 매시 기온(단기예보 getVilageFcst 의 TMP).

    단기예보는 02·05·08·11·14·17·20·23시 발표, 약 10분 뒤 제공. 가장 최근 발표분을 쓰고 발표 시각마다 한 번만 받는다.
    """
    now = datetime.now(KST) - timedelta(minutes=15)
    issue_hours = [2, 5, 8, 11, 14, 17, 20, 23]
    past_issues = [h for h in issue_hours if h <= now.hour]
    base = (now.replace(hour=past_issues[-1]) if past_issues
            else (now - timedelta(days=1)).replace(hour=23)).replace(minute=0, second=0, microsecond=0)
    key = (LOCATION["nx"], LOCATION["ny"], base)
    if key not in _vilage_cache:
        items = _kma_call("getVilageFcst", base, "00", rows=1000, retry_hours=3)
        temps = {}
        for i in items:
            if i["category"] == "TMP":
                t = datetime.strptime(i["fcstDate"] + i["fcstTime"], "%Y%m%d%H%M").replace(tzinfo=KST)
                temps[t] = float(i["fcstValue"])
        _vilage_cache.clear()          # 지난 발표분은 버린다
        _vilage_cache[key] = temps
    temps = _vilage_cache[key]
    want = [obs_base + timedelta(hours=h) for h in range(1, hours + 1)]
    return [(t, temps[t]) for t in want if t in temps]


def kma_trend(w: "WeatherData") -> None:
    """지난 12시간 실황 + 지금 + 앞으로 12시간 단기예보로 기온 추이를 채운다."""
    obs = datetime.fromisoformat(w.observed_at)
    pts: list[TrendPoint] = []
    try:
        pts += [TrendPoint(time=t.strftime("%H:%M"), temperature=v) for t, v in kma_past_temps(obs)]
    except Exception as e:  # noqa: BLE001
        log("WeatherAgent", "WARN", f"지난 12시간 실황 일부 실패: {e.__class__.__name__}")
    now_idx = len(pts)
    pts.append(TrendPoint(time=obs.strftime("%H:%M"), temperature=w.temperature))
    try:
        pts += [TrendPoint(time=t.strftime("%H:%M"), temperature=v) for t, v in kma_future_temps(obs)]
    except Exception as e:  # noqa: BLE001
        log("WeatherAgent", "WARN", f"단기예보(앞으로 12시간) 실패: {e}")
    w.trend, w.trend_now = pts, now_idx


def fetch_kma_current() -> WeatherData:
    """오늘 날짜·격자(nx, ny) 기준 실시간 기온과 날씨 상태.

    - 초단기실황(getUltraSrtNcst): 매시 정각 관측, 약 40분 뒤 발표 → 기온·습도·풍속·강수량·강수 형태
    - 초단기예보(getUltraSrtFcst): 매시 30분 발표, 약 45분 뒤 제공 → 하늘 상태(맑음/구름많음/흐림)와 6시간 예보
    실황에는 하늘 상태가 없어서 '맑음'인지 '흐림'인지는 예보의 가장 가까운 시각 값으로 채운다.
    """
    if not KMA_KEY:
        raise KmaError("KMA_SERVICE_KEY 없음")
    now = datetime.now(KST)

    ncst_base = (now - timedelta(minutes=40)).replace(minute=0, second=0, microsecond=0)
    ncst = _kma_call("getUltraSrtNcst", ncst_base, "00")
    obs = {i["category"]: i["obsrValue"] for i in ncst}
    observed = datetime.strptime(ncst[0]["baseDate"] + ncst[0]["baseTime"], "%Y%m%d%H%M").replace(tzinfo=KST)

    slots: dict[str, dict[str, str]] = {}
    try:
        fcst = _kma_call("getUltraSrtFcst", (now - timedelta(minutes=45)).replace(second=0, microsecond=0), "30")
        for i in fcst:
            slots.setdefault(i["fcstDate"] + i["fcstTime"], {})[i["category"]] = i["fcstValue"]
    except Exception as e:  # noqa: BLE001 — 예보가 없어도 실황만으로 보여 준다
        log("WeatherAgent", "WARN", f"초단기예보 실패, 하늘 상태 없이 표시: {e}")

    keys = sorted(slots)
    first = slots[keys[0]] if keys else {}
    cond, icon = _kma_condition(str(obs.get("PTY", "0")), first.get("SKY"), now.hour)

    forecast = []
    for k in keys[:6]:
        s = slots[k]
        if "T1H" not in s:
            continue
        hour = int(k[8:10])
        c, ic = _kma_condition(s.get("PTY"), s.get("SKY"), hour)
        forecast.append(ForecastPoint(time=f"{k[8:10]}:{k[10:12]}", temperature=float(s["T1H"]), condition=c, icon=ic))

    def num(key: str) -> Optional[float]:
        try:
            return float(obs[key])
        except (KeyError, ValueError):
            return None

    area = grid_area_name()
    # 지역 이름을 직접 정하지 않았으면 격자가 실제로 가리키는 곳(구·동)을 쓴다
    custom = os.getenv("MYAISKY_CITY") if LOCATION_MODE == "default" else None
    place = custom or (" ".join(area.split()[-2:]) if area else f"격자 {LOCATION['nx']},{LOCATION['ny']}")
    return WeatherData(
        location=place,
        temperature=float(obs["T1H"]),
        humidity=num("REH"), wind_speed=num("WSD"), rain_1h=num("RN1"),
        condition=cond, icon=icon, source=SOURCE_KMA,
        provider="기상청 초단기실황 getUltraSrtNcst · 단기예보 조회서비스(공공데이터포털)",
        grid=f"{LOCATION['nx']},{LOCATION['ny']}", area=area, lat=GRID_LAT, lon=GRID_LON,
        observed_at=observed.isoformat(), fetched_at=now.isoformat(),
        forecast=forecast,
    )


def demo_weather() -> WeatherData:
    """기상청에 한 번도 닿지 못했을 때(키 없음·네트워크 차단) 화면이 비지 않게 하는 예시 값. DB 에는 넣지 않는다."""
    now = datetime.now(KST)
    trend = [TrendPoint(time=(now + timedelta(hours=h)).strftime("%H:00"),
                        temperature=round(4 + 3 * math.sin((now.hour + h - 9) / 24 * 6.283), 1))
             for h in range(-12, 13)]
    return WeatherData(location=LOCATION["name"], temperature=trend[12].temperature, humidity=55, trend_now=12,
                       wind_speed=2.1, condition="예시 데이터", icon="🌤️", source="예시 데이터",
                       observed_at=now.isoformat(), fetched_at=now.isoformat(), trend=trend)


# ── 수집 + 캐시 ─────────────────────────────────────────────
_cache: dict = {"data": None, "at": 0.0}
_stats = {"syncs": 0, "failures": 0, "reports": 0, "started": datetime.now(KST)}


_last_good: dict = {"data": None}


def get_weather(force: bool = False) -> WeatherData:
    """Korea Meteorological Administration (KMA) 에서 받는다. 10분 동안은 캐시를 돌려준다.

    기상청이 실패하면 같은 격자의 마지막 값을 '이전 값'으로 보여 주고, 그것도 없으면 예시 값을 보여 준다.
    """
    now_ts = datetime.now().timestamp()
    if not force and _cache["data"] and now_ts - _cache["at"] < CACHE_SECONDS:
        return _cache["data"]

    area_known = _area_cache.get(f"{GRID_LAT},{GRID_LON}")
    log("WeatherAgent", "INFO", f"{SOURCE_KMA} 데이터 수집 시작 · 격자 {LOCATION['nx']},{LOCATION['ny']}"
        + (f"({area_known})" if area_known else ""))
    data: Optional[WeatherData] = None

    if not KMA_KEY:
        log("WeatherAgent", "ERROR", "KMA_SERVICE_KEY 가 없습니다 (.env 확인)")
    else:
        try:
            data = fetch_kma_current()
            kma_trend(data)
        except Exception as e:  # noqa: BLE001
            data = None
            _stats["failures"] += 1
            log("WeatherAgent", "WARN", f"{SOURCE_KMA} 호출 실패: {e}")

    grid = f"{LOCATION['nx']},{LOCATION['ny']}"
    if data is not None:
        log("WeatherAgent", "OK", f"{data.source} · {data.temperature:.1f}℃ {data.condition}")
        save_to_db(data)
        _last_good["data"] = data
    elif _last_good["data"] is not None and _last_good["data"].grid == grid:
        data = _last_good["data"].model_copy(update={"stale": True})
        log("WeatherAgent", "WARN", f"이전 값 유지 (관측 {data.observed_at[11:16]})")
    else:
        data = demo_weather()
        log("WeatherAgent", "WARN", "기상청 데이터를 받지 못해 예시 데이터로 표시")

    data.location_mode = LOCATION_MODE
    _stats["syncs"] += 1
    _cache.update(data=data, at=now_ts)
    if data.trend:
        temps = [p.temperature for p in data.trend]
        log("AnalysisAgent", "INFO", f"24시간 기온 폭 {min(temps):.1f}~{max(temps):.1f}℃")
    return data


def save_to_db(w: WeatherData) -> Optional[dict]:
    """실제로 받은 데이터만 SQLite 에 적재한다(예시 데이터는 넣지 않는다).

    timestamp 는 관측 시각이다. 같은 관측 시각은 한 번만 넣어서 10분마다 받아도 중복이 쌓이지 않는다.
    """
    try:
        if db.has_timestamp(w.observed_at, w.grid):
            log("StorageAgent", "INFO", f"{w.observed_at[11:16]} 관측분(격자 {w.grid})은 이미 적재됨")
            return None
        row = db.insert_log(w.temperature, w.condition, w.observed_at, grid=w.grid, area=w.area)
        log("StorageAgent", "OK", f"weather_logs #{row['id']} 적재 · {w.temperature:.1f}℃ {w.condition}")
        return row
    except Exception as e:  # noqa: BLE001
        log("StorageAgent", "ERROR", f"DB 적재 실패: {e.__class__.__name__}")
        return None


def build_report(w: WeatherData) -> str:
    lines = [f"[myAISky 리포트] {datetime.now(KST):%Y-%m-%d %H:%M}",
             f"위치: {w.location} · 출처: {w.source}",
             f"현재: {w.temperature:.1f}℃ {w.condition}"
             + (f" · 습도 {w.humidity:.0f}%" if w.humidity is not None else "")
             + (f" · 바람 {w.wind_speed:.1f}m/s" if w.wind_speed is not None else "")]
    if w.trend:
        temps = [p.temperature for p in w.trend]
        future = [p.temperature for p in w.trend[(w.trend_now or 0):]] or [w.temperature]
        diff = future[-1] - future[0]
        lines.append(f"지난 12시간~앞으로 12시간 최저 {min(temps):.1f}℃ / 최고 {max(temps):.1f}℃")
        lines.append("앞으로 12시간: " + ("오르는 추세" if diff > 1 else "내려가는 추세" if diff < -1 else "큰 변화 없음")
                     + f" ({diff:+.1f}℃)")
    return "\n".join(lines)


# ── FastAPI ─────────────────────────────────────────────────
_stop = threading.Event()
_collector_state: dict = {"thread": None, "last_run": None}


def _collector() -> None:
    """서버가 켜져 있는 동안 COLLECT_SECONDS 마다 기상청 데이터를 받아 DB 에 적재한다."""
    while not _stop.is_set():
        _collector_state["last_run"] = datetime.now(KST)
        try:
            get_weather(force=True)
            log("Scheduler", "INFO", f"DB 누적 {db.count_logs()}건 · 다음 수집 {COLLECT_SECONDS}초 뒤")
        except Exception as e:  # noqa: BLE001
            log("Scheduler", "ERROR", f"자동 수집 실패: {e.__class__.__name__}")
        _stop.wait(COLLECT_SECONDS)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    log("System", "OK", f"myAISky 서버 시작 · DB {db.DB_PATH.name} 준비 · 24/7 Sandbox Active")
    log("Scheduler", "INFO", f"자동 수집 시작 · {COLLECT_SECONDS}초 간격")
    _stop.clear()
    t = threading.Thread(target=_collector, name="kma-collector", daemon=True)
    _collector_state["thread"] = t
    t.start()
    yield
    _stop.set()


app = FastAPI(title="myAISky", description="AI Weather & Agent Monitoring Dashboard", lifespan=lifespan)
# frontend/ 전체를 /static 으로 연다 → /static/css/style.css, /static/images/sky.jpg …
app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


class WeatherLog(BaseModel):
    id: int
    temperature: float
    condition: str
    timestamp: str
    grid: Optional[str] = None
    area: Optional[str] = None


class LocationIn(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)


class WeatherLogIn(BaseModel):
    temperature: float = Field(..., ge=-90, le=60, description="기온(℃)")
    condition: str = Field(..., min_length=1, max_length=50, description="날씨 상태(맑음·비 …)")
    timestamp: Optional[datetime] = Field(None, description="비우면 지금(KST)")


@app.get("/api/weather", response_model=WeatherData)
def api_weather():
    """현재 기상 데이터(JSON)."""
    return get_weather()


@app.post("/api/location", response_model=WeatherData)
def api_set_location(body: LocationIn):
    """브라우저가 알려 준 내 위치(위경도)를 기상청 격자로 바꿔 그 칸의 날씨를 돌려준다.

    정확한 좌표는 저장하지도 바깥으로 보내지도 않는다. 격자(5km 칸) 번호만 기억하고,
    기상청에는 격자 번호만, 지역 이름 조회에는 그 칸의 중심 좌표만 쓴다.
    """
    global LOCATION_MODE
    nx, ny = latlon_to_grid(body.lat, body.lon)
    if not (GRID_NX_RANGE[0] <= nx <= GRID_NX_RANGE[1] and GRID_NY_RANGE[0] <= ny <= GRID_NY_RANGE[1]):
        raise HTTPException(status_code=422, detail="기상청 격자 범위(한반도) 밖의 위치입니다")
    changed = (nx, ny) != (LOCATION["nx"], LOCATION["ny"]) or LOCATION_MODE != "browser"
    LOCATION_MODE = "browser"
    _apply_grid(nx, ny)
    LOCATION_FILE.write_text(json.dumps({"nx": nx, "ny": ny}), encoding="utf-8")
    if changed:
        log("LocationAgent", "OK", f"내 위치 → 격자 {nx},{ny}")
    return get_weather(force=changed)


@app.delete("/api/location", response_model=WeatherData)
def api_reset_location():
    """내 위치를 잊고 .env 의 기본 위치로 돌아간다."""
    global LOCATION_MODE
    LOCATION_MODE = "default"
    LOCATION_FILE.unlink(missing_ok=True)
    _apply_grid(int(os.getenv("MYAISKY_NX", "60")), int(os.getenv("MYAISKY_NY", "127")))
    log("LocationAgent", "INFO", f"기본 위치로 되돌림 → 격자 {LOCATION['nx']},{LOCATION['ny']}")
    return get_weather(force=True)


@app.post("/api/sync", response_model=WeatherData)
def api_sync():
    """수동 동기화: 캐시를 무시하고 다시 받는다."""
    log("ControlPanel", "INFO", "수동 동기화 요청")
    return get_weather(force=True)


@app.post("/api/report")
def api_report():
    w = get_weather()
    _stats["reports"] += 1
    log("ReportAgent", "OK", "날씨 리포트 생성 완료")
    return {"report": build_report(w)}


@app.get("/api/logs", response_model=list[LogEntry])
def api_logs(limit: int = 50):
    with _lock:
        return list(_logs)[-limit:]


@app.get("/api/stats")
def api_stats():
    up = datetime.now(KST) - _stats["started"]
    return {"syncs": _stats["syncs"], "failures": _stats["failures"], "reports": _stats["reports"],
            "uptime_minutes": int(up.total_seconds() // 60), "kma_key": bool(KMA_KEY),
            "db_rows": db.count_logs(), **_collector_status()}


def _collector_status() -> dict:
    """수집 스레드가 살아 있는지, 마지막으로 돈 시각, 늦어졌는지(간격의 1.5배 넘게 안 돎)."""
    t, last = _collector_state["thread"], _collector_state["last_run"]
    late = last is not None and (datetime.now(KST) - last).total_seconds() > COLLECT_SECONDS * 1.5
    return {"collector_alive": bool(t and t.is_alive()),
            "collector_last_run": last.isoformat(timespec="seconds") if last else None,
            "collector_late": late}


# ── SQLite 적재 기록 ─────────────────────────────────────────
@app.get("/api/weather-logs", response_model=list[WeatherLog])
def api_weather_logs(limit: int = Query(50, ge=1, le=1000),
                     since: Optional[datetime] = Query(None, description="이 시각 이후만(ISO 8601)")):
    """적재된 기상 기록을 최신순으로 조회."""
    return db.list_logs(limit=limit, since=since.isoformat() if since else None)


@app.get("/api/weather-logs/{log_id}", response_model=WeatherLog)
def api_weather_log(log_id: int):
    row = db.get_log(log_id)
    if row is None:
        raise HTTPException(status_code=404, detail="해당 기록이 없습니다")
    return row


@app.post("/api/weather-logs", response_model=WeatherLog, status_code=201)
def api_weather_logs_create(body: Optional[WeatherLogIn] = None):
    """본문이 없으면 지금 날씨를 새로 받아 적재하고, 있으면 그 값을 그대로 적재한다."""
    if body is None:
        w = get_weather(force=True)
        if w.source == "예시 데이터":
            raise HTTPException(status_code=503, detail="외부 기상 API에 닿지 않아 적재하지 않았습니다")
        return db.list_logs(limit=1)[0]
    ts = (body.timestamp or datetime.now(KST))
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=KST)
    row = db.insert_log(body.temperature, body.condition.strip(), ts.isoformat())
    log("StorageAgent", "OK", f"weather_logs #{row['id']} 수동 적재")
    return row


# ── 대시보드 ────────────────────────────────────────────────
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(FRONTEND_DIR / "index.html")


if __name__ == "__main__":
    import uvicorn

    print("\n  myAISky 실행 중 →  http://127.0.0.1:8000\n")
    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000, reload=False)
