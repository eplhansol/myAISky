"""myAISky — AI Weather & Agent Monitoring Dashboard (1교시 백엔드)

실행:  uvicorn app:app --reload --port 8000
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
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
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

    _stats["syncs"] += 1
    _cache.update(data=data, at=now_ts)
    if data.trend:
        temps = [p.temperature for p in data.trend]
        log("AnalysisAgent", "INFO", f"24시간 기온 폭 {min(temps):.1f}~{max(temps):.1f}℃")
    return data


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
# /images/sky.jpg 처럼 이미지 폴더를 그대로 연다 → CSS 에서 url('/images/sky.jpg')
app.mount("/images", StaticFiles(directory=BASE_DIR / "images"), name="images")
log("System", "OK", "myAISky 서버 시작 · 24/7 Sandbox Active")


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
            "uptime_minutes": int(up.total_seconds() // 60), "kma_key": bool(KMA_KEY)}


@app.get("/", response_class=HTMLResponse)
def index():
    return DASHBOARD_HTML


DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>myAISky · AI Weather & Agent Monitoring</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/static/pretendard.min.css">
<style>
  :root {
    --cream: #F8F5EE; --cream-2: #EFEADF; --ink: #2E2A25; --muted: #8A8174;
    --line: #E3DCCD; --sky: #4F7FA8; --sky-soft: #DCE7F0; --ok: #4E8A5B; --warn: #C08A2E;
    --charcoal: #232326; --charcoal-2: #2E2E33;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; min-height: 100%; }
  body {
    font-family: Pretendard, -apple-system, "Segoe UI", sans-serif;
    color: var(--ink);
    background-color: #9DB6CC;
    background-image: url('/images/sky.jpg');
    background-size: cover; background-position: center; background-attachment: fixed;
    padding: 40px 24px;
  }
  .wrap {
    max-width: 1180px; margin: 0 auto;
    background: rgba(248, 245, 238, 0.94);
    border-radius: 24px;
    box-shadow: 0 24px 60px rgba(30, 40, 60, 0.22), 0 2px 6px rgba(30, 40, 60, 0.08);
    padding: 32px 36px 36px;
    backdrop-filter: blur(6px);
  }
  header { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; margin-bottom: 28px; }
  h1 { margin: 0; font-size: 34px; font-weight: 800; letter-spacing: -0.02em; }
  h1 span { color: var(--sky); }
  .sub { margin-top: 4px; color: var(--muted); font-size: 14px; letter-spacing: 0.01em; }
  .badge {
    display: inline-flex; align-items: center; gap: 8px; white-space: nowrap;
    background: #fff; border: 1px solid var(--line); border-radius: 999px;
    padding: 8px 14px; font-size: 13px; font-weight: 600; color: var(--ok);
  }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--ok); box-shadow: 0 0 0 0 rgba(78,138,91,.5); animation: pulse 2s infinite; }
  @keyframes pulse { 70% { box-shadow: 0 0 0 8px rgba(78,138,91,0); } 100% { box-shadow: 0 0 0 0 rgba(78,138,91,0); } }

  .stats { display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; margin-bottom: 18px; }
  .card { background: #fff; border: 1px solid var(--line); border-radius: 16px; padding: 18px 20px; }
  .stat .label { font-size: 12px; color: var(--muted); font-weight: 600; }
  .stat .value { font-size: 28px; font-weight: 700; margin-top: 6px; letter-spacing: -0.02em; }
  .stat .value small { font-size: 14px; color: var(--muted); font-weight: 500; margin-left: 2px; }
  .stat .hint { font-size: 12px; color: var(--muted); margin-top: 4px; }

  .main { display: grid; grid-template-columns: 1.45fr 1fr; gap: 18px; }
  .card h2 { margin: 0 0 14px; font-size: 15px; font-weight: 700; display: flex; justify-content: space-between; align-items: baseline; }
  .card h2 em { font-style: normal; font-size: 12px; color: var(--muted); font-weight: 500; }
  .now { display: flex; align-items: center; gap: 18px; padding: 6px 0 16px; border-bottom: 1px solid var(--cream-2); }
  .now .icon { font-size: 52px; line-height: 1; }
  .now .temp { font-size: 54px; font-weight: 800; letter-spacing: -0.04em; }
  .now .cond { font-size: 17px; font-weight: 600; }
  .now .meta { font-size: 13px; color: var(--muted); margin-top: 4px; }
  .chart { margin-top: 14px; }
  .chart svg { width: 100%; height: 190px; display: block; }
  .insight { margin-top: 10px; font-size: 13px; background: var(--sky-soft); color: #2F5373; border-radius: 10px; padding: 10px 12px; }

  .logs { background: var(--charcoal); border-color: var(--charcoal); color: #E6E3DD; display: flex; flex-direction: column; }
  .logs h2 { color: #F3EFE7; }
  .logs h2 em { color: #8E8A84; }
  .logbox { font-family: "JetBrains Mono", Consolas, monospace; font-size: 12.5px; line-height: 1.7;
            background: var(--charcoal-2); border-radius: 10px; padding: 12px 14px; flex: 1;
            min-height: 330px; max-height: 420px; overflow-y: auto; }
  .logline { white-space: pre-wrap; word-break: break-all; }
  .logline .t { color: #7D7A75; }
  .logline .a { color: #9CC3E6; }
  .lv-OK { color: #8FD19E; } .lv-INFO { color: #C9C5BE; } .lv-WARN { color: #F0C674; } .lv-ERROR { color: #F28B82; }

  .control { margin-top: 18px; display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
  .control .title { font-size: 15px; font-weight: 700; }
  .control .desc { font-size: 13px; color: var(--muted); margin-top: 2px; }
  .btns { display: flex; gap: 10px; }
  button {
    font: inherit; font-size: 14px; font-weight: 600; border-radius: 12px; padding: 11px 18px;
    border: 1px solid var(--line); background: #fff; color: var(--ink); cursor: pointer; transition: .15s;
  }
  button:hover { border-color: var(--sky); color: var(--sky); }
  button.primary { background: var(--sky); border-color: var(--sky); color: #fff; }
  button.primary:hover { background: #3F6D94; color: #fff; }
  button:disabled { opacity: .55; cursor: wait; }
  #report { display: none; margin-top: 14px; white-space: pre-wrap; font-size: 13.5px; line-height: 1.7;
            background: var(--cream); border: 1px dashed var(--line); border-radius: 12px; padding: 14px 16px; }

  @media (max-width: 900px) {
    body { padding: 16px 10px; }
    .wrap { padding: 22px 18px; }
    .stats { grid-template-columns: repeat(2, 1fr); }
    .main { grid-template-columns: 1fr; }
    header { flex-direction: column; }
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>my<span>AI</span>Sky</h1>
      <div class="sub">AI Weather &amp; Agent Monitoring Dashboard</div>
    </div>
    <div class="badge"><span class="dot"></span>24/7 Sandbox Active</div>
  </header>

  <section class="stats">
    <div class="card stat"><div class="label">현재 기온</div><div class="value" id="s-temp">–</div><div class="hint" id="s-loc">불러오는 중</div></div>
    <div class="card stat"><div class="label">습도</div><div class="value" id="s-hum">–</div><div class="hint">상대습도</div></div>
    <div class="card stat"><div class="label">풍속</div><div class="value" id="s-wind">–</div><div class="hint">지상 10m</div></div>
    <div class="card stat"><div class="label">동기화</div><div class="value" id="s-sync">–</div><div class="hint" id="s-src">데이터 소스</div></div>
  </section>

  <section class="main">
    <div class="card">
      <h2>실시간 기상 분석 <em id="obs">–</em></h2>
      <div class="now">
        <div class="icon" id="w-icon">🌤️</div>
        <div>
          <div class="temp" id="w-temp">–</div>
        </div>
        <div>
          <div class="cond" id="w-cond">–</div>
          <div class="meta" id="w-meta">–</div>
        </div>
      </div>
      <div class="chart">
        <h2 style="margin:0 0 6px">온도 트렌드 <em>지난 12시간 · 앞으로 12시간</em></h2>
        <svg id="chart" viewBox="0 0 640 190" preserveAspectRatio="none"></svg>
      </div>
      <div class="insight" id="insight">분석 대기 중</div>
    </div>

    <div class="card logs">
      <h2>AI 에이전트 실시간 로그 <em id="log-count">0건</em></h2>
      <div class="logbox" id="logbox"></div>
    </div>
  </section>

  <section class="card control">
    <div>
      <div class="title">Manual Control Panel</div>
      <div class="desc">데이터를 지금 다시 받거나 현재 상태로 리포트를 만듭니다.</div>
    </div>
    <div class="btns">
      <button id="btn-sync" class="primary">데이터 동기화</button>
      <button id="btn-report">리포트 생성</button>
    </div>
  </section>
  <div id="report"></div>
</div>

<script>
const $ = id => document.getElementById(id);
const fmtTime = iso => new Date(iso).toLocaleTimeString('ko-KR', {hour: '2-digit', minute: '2-digit'});

function renderWeather(w) {
  $('s-temp').innerHTML = `${w.temperature.toFixed(1)}<small>℃</small>`;
  $('s-loc').textContent = `${w.location} · ${w.condition}`;
  $('s-hum').innerHTML = w.humidity == null ? '–' : `${Math.round(w.humidity)}<small>%</small>`;
  $('s-wind').innerHTML = w.wind_speed == null ? '–' : `${w.wind_speed.toFixed(1)}<small>m/s</small>`;
  $('s-src').textContent = w.source;
  $('obs').textContent = `기준 ${fmtTime(w.observed_at)} · 받은 시각 ${fmtTime(w.fetched_at)}`;
  $('w-icon').textContent = w.icon;
  $('w-temp').textContent = `${w.temperature.toFixed(1)}°`;
  $('w-cond').textContent = `${w.location} · ${w.condition}`;
  $('w-meta').textContent = `습도 ${w.humidity ?? '–'}% · 바람 ${w.wind_speed ?? '–'}m/s`;
  drawChart(w.trend || []);
}

function drawChart(trend) {
  const svg = $('chart');
  if (!trend.length) { svg.innerHTML = '<text x="320" y="95" text-anchor="middle" fill="#8A8174" font-size="13">추이 데이터 없음</text>'; $('insight').textContent = '기온 추이를 받지 못했습니다.'; return; }
  const W = 640, H = 190, P = {l: 34, r: 12, t: 14, b: 26};
  const temps = trend.map(p => p.temperature);
  const lo = Math.floor(Math.min(...temps) - 1), hi = Math.ceil(Math.max(...temps) + 1);
  const x = i => P.l + i * (W - P.l - P.r) / (trend.length - 1);
  const y = v => P.t + (hi - v) * (H - P.t - P.b) / (hi - lo);
  const pts = trend.map((p, i) => `${x(i).toFixed(1)},${y(p.temperature).toFixed(1)}`);
  const mid = Math.floor(trend.length / 2);
  let g = '';
  for (let k = 0; k <= 3; k++) {
    const v = lo + (hi - lo) * k / 3, yy = y(v);
    g += `<line x1="${P.l}" x2="${W - P.r}" y1="${yy}" y2="${yy}" stroke="#EFEADF"/>`;
    g += `<text x="${P.l - 6}" y="${yy + 4}" text-anchor="end" font-size="10" fill="#8A8174">${v.toFixed(0)}°</text>`;
  }
  trend.forEach((p, i) => { if (i % 4 === 0) g += `<text x="${x(i)}" y="${H - 8}" text-anchor="middle" font-size="10" fill="#8A8174">${p.time}</text>`; });
  g += `<rect x="${x(mid)}" y="${P.t}" width="${W - P.r - x(mid)}" height="${H - P.t - P.b}" fill="#DCE7F0" opacity=".45"/>`;
  g += `<polygon points="${x(0)},${H - P.b} ${pts.join(' ')} ${x(trend.length - 1)},${H - P.b}" fill="#4F7FA8" opacity=".10"/>`;
  g += `<polyline points="${pts.join(' ')}" fill="none" stroke="#4F7FA8" stroke-width="2.2" stroke-linejoin="round"/>`;
  g += `<line x1="${x(mid)}" x2="${x(mid)}" y1="${P.t}" y2="${H - P.b}" stroke="#4F7FA8" stroke-dasharray="3 3"/>`;
  g += `<circle cx="${x(mid)}" cy="${y(trend[mid].temperature)}" r="4.5" fill="#fff" stroke="#4F7FA8" stroke-width="2"/>`;
  g += `<text x="${x(mid) + 6}" y="${P.t + 10}" font-size="10" fill="#4F7FA8">지금</text>`;
  svg.innerHTML = g;

  const fut = temps.slice(mid), d = fut[fut.length - 1] - fut[0];
  const trendTxt = d > 1 ? `앞으로 12시간 ${d.toFixed(1)}℃ 오를 전망입니다.` : d < -1 ? `앞으로 12시간 ${Math.abs(d).toFixed(1)}℃ 내려갈 전망입니다.` : '앞으로 12시간 기온 변화는 크지 않습니다.';
  $('insight').textContent = `24시간 범위 ${Math.min(...temps).toFixed(1)}~${Math.max(...temps).toFixed(1)}℃. ${trendTxt}`;
}

async function loadLogs() {
  const logs = await fetch('/api/logs?limit=80').then(r => r.json());
  const box = $('logbox'), atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 30;
  box.innerHTML = logs.map(l => `<div class="logline"><span class="t">${l.time}</span> <span class="lv-${l.level}">[${l.level}]</span> <span class="a">${l.agent}</span> ${l.message.replace(/</g, '&lt;')}</div>`).join('');
  $('log-count').textContent = `${logs.length}건`;
  if (atBottom) box.scrollTop = box.scrollHeight;
}

async function loadStats() {
  const s = await fetch('/api/stats').then(r => r.json());
  $('s-sync').innerHTML = `${s.syncs}<small>회</small>`;
}

async function refresh() {
  const w = await fetch('/api/weather').then(r => r.json());
  renderWeather(w);
  await Promise.all([loadLogs(), loadStats()]);
}

async function withBusy(btn, fn) {
  btn.disabled = true;
  try { await fn(); } finally { btn.disabled = false; await Promise.all([loadLogs(), loadStats()]); }
}

$('btn-sync').onclick = e => withBusy(e.target, async () => renderWeather(await fetch('/api/sync', {method: 'POST'}).then(r => r.json())));
$('btn-report').onclick = e => withBusy(e.target, async () => {
  const r = await fetch('/api/report', {method: 'POST'}).then(r => r.json());
  $('report').style.display = 'block';
  $('report').textContent = r.report;
});

refresh();
setInterval(loadLogs, 5000);
setInterval(refresh, 10 * 60 * 1000);
</script>
</body>
</html>
"""


if __name__ == "__main__":
    import uvicorn

    print("\n  myAISky 실행 중 →  http://127.0.0.1:8000\n")
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=False)
