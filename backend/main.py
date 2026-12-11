"""myAISky — AI Weather & Agent Monitoring Dashboard (백엔드)

실행(프로젝트 루트에서):  uvicorn backend.main:app --reload --port 8000   (Windows: run.bat)
화면은 frontend/ 폴더(index.html · css · js · images)를 그대로 내보낸다.
받아 온 기상 데이터는 backend/weather_logs.db(SQLite)에 쌓인다.
기상청 키가 있으면 환경 변수 KMA_SERVICE_KEY 에 넣는다(공공데이터포털 '기상청_단기예보 조회서비스').
키가 없으면 키가 필요 없는 Open-Meteo 로 받아 온다. 둘 다 실패하면 예시 값을 보여 준다.
"""

from __future__ import annotations

import math
import os
import threading
from collections import deque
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

# 기본 위치: 서울(기상청 격자 60,127 / 위경도 37.5665, 126.9780)
LOCATION = {
    "name": os.getenv("MYAISKY_CITY", "서울"),
    "nx": int(os.getenv("MYAISKY_NX", "60")),
    "ny": int(os.getenv("MYAISKY_NY", "127")),
    "lat": float(os.getenv("MYAISKY_LAT", "37.5665")),
    "lon": float(os.getenv("MYAISKY_LON", "126.9780")),
}
KMA_KEY = os.getenv("KMA_SERVICE_KEY", "").strip()
CACHE_SECONDS = 600  # 같은 데이터를 10분 안에 다시 받지 않는다
HTTP_TIMEOUT = 6


# ── 데이터 모델 ──────────────────────────────────────────────
class TrendPoint(BaseModel):
    time: str          # "HH:MM"
    temperature: float


class WeatherData(BaseModel):
    location: str
    temperature: float            # ℃
    humidity: Optional[float]     # %
    wind_speed: Optional[float]   # m/s
    condition: str                # 맑음·비·눈 …
    icon: str
    source: str                   # 기상청 / Open-Meteo / 예시 데이터
    observed_at: str              # 관측(기준) 시각, KST ISO
    fetched_at: str               # 서버가 받은 시각, KST ISO
    trend: list[TrendPoint] = []  # 최근 12시간 + 앞으로 12시간 기온


class LogEntry(BaseModel):
    time: str
    agent: str
    level: str   # INFO · OK · WARN · ERROR
    message: str


# ── 에이전트 로그 (메모리) ────────────────────────────────────
_logs: deque[LogEntry] = deque(maxlen=200)
_lock = threading.Lock()


def log(agent: str, level: str, message: str) -> None:
    with _lock:
        _logs.append(LogEntry(time=datetime.now(KST).strftime("%H:%M:%S"),
                              agent=agent, level=level, message=message))


# ── 기상청 초단기실황 ────────────────────────────────────────
PTY_MAP = {"0": ("맑음", "☀️"), "1": ("비", "🌧️"), "2": ("비/눈", "🌨️"), "3": ("눈", "❄️"),
           "5": ("빗방울", "🌦️"), "6": ("빗방울눈날림", "🌨️"), "7": ("눈날림", "🌨️")}


def fetch_kma_current() -> WeatherData:
    """기상청 초단기실황(getUltraSrtNcst)으로 현재 기온·습도·풍속·강수 형태를 받는다.

    실황은 매시 정각 기준으로 약 40분 뒤에 올라오므로 40분을 빼고 그 시의 정각을 기준 시각으로 쓴다.
    """
    if not KMA_KEY:
        raise RuntimeError("KMA_SERVICE_KEY 없음")
    base = datetime.now(KST) - timedelta(minutes=40)
    params = {
        "serviceKey": KMA_KEY,   # 포털의 '디코딩' 키를 넣는다
        "pageNo": 1, "numOfRows": 20, "dataType": "JSON",
        "base_date": base.strftime("%Y%m%d"), "base_time": base.strftime("%H00"),
        "nx": LOCATION["nx"], "ny": LOCATION["ny"],
    }
    url = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getUltraSrtNcst"
    r = requests.get(url, params=params, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    body = r.json()["response"]
    if body["header"]["resultCode"] != "00":
        raise RuntimeError(f"기상청 응답 오류: {body['header']['resultMsg']}")
    items = {i["category"]: i["obsrValue"] for i in body["body"]["items"]["item"]}
    cond, icon = PTY_MAP.get(str(items.get("PTY", "0")), ("맑음", "☀️"))
    now = datetime.now(KST)
    return WeatherData(
        location=LOCATION["name"],
        temperature=float(items["T1H"]),
        humidity=float(items["REH"]) if "REH" in items else None,
        wind_speed=float(items["WSD"]) if "WSD" in items else None,
        condition=cond, icon=icon, source="기상청 초단기실황",
        observed_at=base.replace(minute=0, second=0, microsecond=0).isoformat(),
        fetched_at=now.isoformat(),
    )


# ── Open-Meteo (키 불필요) ───────────────────────────────────
WMO_MAP = [((0,), "맑음", "☀️"), ((1, 2), "구름 조금", "🌤️"), ((3,), "흐림", "☁️"),
           ((45, 48), "안개", "🌫️"), ((51, 53, 55, 56, 57), "이슬비", "🌦️"),
           ((61, 63, 65, 66, 67, 80, 81, 82), "비", "🌧️"),
           ((71, 73, 75, 77, 85, 86), "눈", "❄️"), ((95, 96, 99), "뇌우", "⛈️")]


def _wmo(code: int) -> tuple[str, str]:
    for codes, name, icon in WMO_MAP:
        if code in codes:
            return name, icon
    return "알 수 없음", "🌡️"


def fetch_open_meteo() -> WeatherData:
    """Open-Meteo 로 현재 날씨와 앞뒤 12시간 기온을 받는다."""
    params = {
        "latitude": LOCATION["lat"], "longitude": LOCATION["lon"],
        "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
        "hourly": "temperature_2m", "past_hours": 12, "forecast_hours": 13,
        "wind_speed_unit": "ms", "timezone": "Asia/Seoul",
    }
    r = requests.get("https://api.open-meteo.com/v1/forecast", params=params, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    d = r.json()
    cur = d["current"]
    cond, icon = _wmo(int(cur["weather_code"]))
    trend = [TrendPoint(time=t[-5:], temperature=v)
             for t, v in zip(d["hourly"]["time"], d["hourly"]["temperature_2m"]) if v is not None]
    return WeatherData(
        location=LOCATION["name"], temperature=cur["temperature_2m"],
        humidity=cur.get("relative_humidity_2m"), wind_speed=cur.get("wind_speed_10m"),
        condition=cond, icon=icon, source="Open-Meteo",
        observed_at=cur["time"] + ":00+09:00", fetched_at=datetime.now(KST).isoformat(),
        trend=trend,
    )


def demo_weather() -> WeatherData:
    """네트워크가 막힌 샌드박스에서도 화면이 비지 않게 하는 예시 값."""
    now = datetime.now(KST)
    trend = [TrendPoint(time=(now + timedelta(hours=h)).strftime("%H:00"),
                        temperature=round(4 + 3 * math.sin((now.hour + h - 9) / 24 * 6.283), 1))
             for h in range(-12, 13)]
    return WeatherData(location=LOCATION["name"], temperature=trend[12].temperature, humidity=55,
                       wind_speed=2.1, condition="예시 데이터", icon="🌤️", source="예시 데이터",
                       observed_at=now.isoformat(), fetched_at=now.isoformat(), trend=trend)


# ── 수집 + 캐시 ─────────────────────────────────────────────
_cache: dict = {"data": None, "at": 0.0}
_stats = {"syncs": 0, "failures": 0, "reports": 0, "started": datetime.now(KST)}


def get_weather(force: bool = False) -> WeatherData:
    """기상청 → Open-Meteo → 예시 순서로 시도한다. 10분 동안은 캐시를 돌려준다."""
    now_ts = datetime.now().timestamp()
    if not force and _cache["data"] and now_ts - _cache["at"] < CACHE_SECONDS:
        return _cache["data"]

    log("WeatherAgent", "INFO", f"{LOCATION['name']} 기상 데이터 수집 시작")
    data: Optional[WeatherData] = None
    trend: list[TrendPoint] = []

    try:
        om = fetch_open_meteo()
        trend = om.trend
        data = om
    except Exception as e:  # noqa: BLE001
        _stats["failures"] += 1
        log("WeatherAgent", "WARN", f"Open-Meteo 실패: {e.__class__.__name__}")

    if KMA_KEY:
        try:
            kma = fetch_kma_current()
            kma.trend = trend           # 기온 추이는 Open-Meteo 것을 붙인다
            data = kma
        except Exception as e:  # noqa: BLE001
            _stats["failures"] += 1
            log("WeatherAgent", "WARN", f"기상청 실패, 대체 소스 사용: {e}")

    if data is None:
        data = demo_weather()
        log("WeatherAgent", "WARN", "외부 API에 닿지 않아 예시 데이터로 표시")
    else:
        log("WeatherAgent", "OK", f"{data.source} · {data.temperature:.1f}℃ {data.condition}")
        save_to_db(data)

    _stats["syncs"] += 1
    _cache.update(data=data, at=now_ts)
    if data.trend:
        temps = [p.temperature for p in data.trend]
        log("AnalysisAgent", "INFO", f"24시간 기온 폭 {min(temps):.1f}~{max(temps):.1f}℃")
    return data


def save_to_db(w: WeatherData) -> Optional[dict]:
    """실제로 받은 데이터만 SQLite 에 적재한다(예시 데이터는 넣지 않는다)."""
    try:
        row = db.insert_log(w.temperature, w.condition, w.fetched_at)
        log("StorageAgent", "OK", f"weather_logs #{row['id']} 적재")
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
        future = [p.temperature for p in w.trend[len(w.trend) // 2:]]
        diff = future[-1] - future[0]
        lines.append(f"앞뒤 24시간 최저 {min(temps):.1f}℃ / 최고 {max(temps):.1f}℃")
        lines.append("앞으로 12시간: " + ("오르는 추세" if diff > 1 else "내려가는 추세" if diff < -1 else "큰 변화 없음")
                     + f" ({diff:+.1f}℃)")
    return "\n".join(lines)


# ── FastAPI ─────────────────────────────────────────────────
app = FastAPI(title="myAISky", description="AI Weather & Agent Monitoring Dashboard")
# frontend/ 전체를 /static 으로 연다 → /static/css/style.css, /static/images/sky.jpg …
app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")
db.init_db()
log("System", "OK", f"myAISky 서버 시작 · DB {db.DB_PATH.name} 준비 · 24/7 Sandbox Active")


class WeatherLog(BaseModel):
    id: int
    temperature: float
    condition: str
    timestamp: str


class WeatherLogIn(BaseModel):
    temperature: float = Field(..., ge=-90, le=60, description="기온(℃)")
    condition: str = Field(..., min_length=1, max_length=50, description="날씨 상태(맑음·비 …)")
    timestamp: Optional[datetime] = Field(None, description="비우면 지금(KST)")


@app.get("/api/weather", response_model=WeatherData)
def api_weather():
    """현재 기상 데이터(JSON)."""
    return get_weather()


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
            "db_rows": db.count_logs()}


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
