const $ = id => document.getElementById(id);
const fmtTime = iso => new Date(iso).toLocaleTimeString('ko-KR', {hour: '2-digit', minute: '2-digit'});

const esc = v => String(v).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const fmtDateTime = iso => new Date(iso).toLocaleString('ko-KR', {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'});

function renderWeather(w) {
  const isKma = w.source.includes('KMA');
  $('s-temp').innerHTML = `${w.temperature.toFixed(1)}<small>℃</small>`;
  $('s-loc').textContent = `${w.location} · ${w.condition}`;
  $('s-hum').innerHTML = w.humidity == null ? '–' : `${Math.round(w.humidity)}<small>%</small>`;
  $('s-wind').innerHTML = w.wind_speed == null ? '–' : `${w.wind_speed.toFixed(1)}<small>m/s</small>`;

  const src = $('w-src');
  src.textContent = isKma ? (w.stale ? `${w.source} · 이전 값` : w.source) : w.source;
  src.className = 'src ' + (isKma && !w.stale ? 'kma' : 'alt');
  $('obs').textContent = `관측 ${fmtTime(w.observed_at)} · 받은 시각 ${fmtTime(w.fetched_at)}`;

  $('w-icon').textContent = w.icon;
  $('w-temp').textContent = `${w.temperature.toFixed(1)}°`;
  $('w-cond').textContent = `${w.location} · ${w.condition}`;
  const parts = [];
  if (w.humidity != null) parts.push(`습도 <b>${Math.round(w.humidity)}%</b>`);
  if (w.wind_speed != null) parts.push(`바람 <b>${w.wind_speed.toFixed(1)}m/s</b>`);
  if (w.rain_1h != null) parts.push(`1시간 강수 <b>${w.rain_1h}mm</b>`);
  $('w-meta').innerHTML = parts.join(' · ') || '–';

  renderOrigin(w, isKma);
  renderForecast(w.forecast || []);
  drawChart(w.trend || [], w.trend_now);
}

let locNote = '';   // 위치 권한 상태 안내

function renderOrigin(w, isKma) {
  const mine = w.location_mode === 'browser';
  $('origin').className = 'origin ' + (isKma ? 'kma' : 'alt');
  const where = esc(w.area || (w.grid ? `격자 ${w.grid}` : '지역 확인 중'));
  const tag = mine ? '<span class="og-tag mine">📍 내 위치</span>' : '<span class="og-tag">기본 위치</span>';
  $('og-title').innerHTML = isKma
    ? `${tag} ${esc(w.source)} · <b>${where}</b> 일대${w.stale ? ' · <span class="og-warn">기상청 응답이 없어 마지막 값 표시 중</span>' : ''}`
    : `${tag} <b>${esc(w.source)}</b> · ${where} · 기상청 데이터를 받지 못했습니다`;
  const coord = w.lat != null ? `칸 중심 북위 ${w.lat.toFixed(2)}° · 동경 ${w.lon.toFixed(2)}°` : '';
  $('og-sub').textContent = [w.grid ? `격자 ${w.grid} (5km 칸)` : '', coord, '', w.provider, locNote]
    .filter(Boolean).join(' · ');
  const btn = $('og-btn');
  btn.textContent = mine ? '기본 위치로' : '📍 내 위치로';
  btn.dataset.mode = mine ? 'reset' : 'locate';
}

// 브라우저에 위치를 물어 그 격자의 날씨를 받는다. 정확한 좌표는 서버가 5km 격자로 바꾼 뒤 버린다
function locate({silent = false} = {}) {
  return new Promise(resolve => {
    if (!navigator.geolocation) { locNote = '이 브라우저는 위치를 지원하지 않아 기본 위치를 보여 줍니다'; return resolve(null); }
    navigator.geolocation.getCurrentPosition(async pos => {
      const r = await fetch('/api/location', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({lat: pos.coords.latitude, lon: pos.coords.longitude})});
      if (!r.ok) { locNote = (await r.json()).detail || '내 위치의 날씨를 받지 못했습니다'; return resolve(null); }
      locNote = '';
      resolve(await r.json());
    }, err => {
      locNote = err.code === err.PERMISSION_DENIED
        ? '위치 권한이 꺼져 있어 기본 위치를 보여 줍니다 (주소창 왼쪽 자물쇠에서 허용)'
        : '위치를 찾지 못해 기본 위치를 보여 줍니다';
      if (!silent) alertNote();
      resolve(null);
    }, {enableHighAccuracy: false, timeout: 10000, maximumAge: 10 * 60 * 1000});
  });
}
function alertNote() { $('og-sub').textContent = locNote; }

function renderForecast(fc) {
  const row = $('fc-row');
  if (!fc.length) { row.innerHTML = '<div class="fc-empty">기상청 예보가 없습니다 (대체 소스 사용 중)</div>'; return; }
  row.innerHTML = fc.map(f => `
    <div class="fc-cell">
      <div class="ft">${esc(f.time)}</div>
      <div class="fi">${esc(f.icon)}</div>
      <div class="fv">${f.temperature.toFixed(0)}°</div>
      <div class="fcn">${esc(f.condition)}</div>
    </div>`).join('');
}

async function loadDbRows() {
  const rows = await fetch('/api/weather-logs?limit=5').then(r => r.json());
  $('db-rows').innerHTML = rows.length
    ? rows.map(r => `<tr><td>${r.id}</td><td>${esc(fmtDateTime(r.timestamp))}</td><td>${esc(r.area ? r.area.split(' ').slice(-2).join(' ') : (r.grid ? '격자 ' + r.grid : '–'))}</td><td>${r.temperature.toFixed(1)}℃</td><td>${esc(r.condition)}</td></tr>`).join('')
    : '<tr><td colspan="5" class="fc-empty">아직 적재된 기록이 없습니다</td></tr>';
}

function drawChart(trend, nowIdx) {
  const svg = $('chart');
  if (!trend.length) { svg.innerHTML = '<text x="320" y="95" text-anchor="middle" fill="#8A8174" font-size="13">추이 데이터 없음</text>'; $('insight').textContent = '기온 추이를 받지 못했습니다.'; return; }
  const W = 640, H = 190, P = {l: 34, r: 12, t: 14, b: 26};
  const temps = trend.map(p => p.temperature);
  const lo = Math.floor(Math.min(...temps) - 1), hi = Math.ceil(Math.max(...temps) + 1);
  const x = i => P.l + i * (W - P.l - P.r) / Math.max(1, trend.length - 1);
  const y = v => P.t + (hi - v) * (H - P.t - P.b) / (hi - lo);
  const pts = trend.map((p, i) => `${x(i).toFixed(1)},${y(p.temperature).toFixed(1)}`);
  const mid = Number.isInteger(nowIdx) ? nowIdx : Math.floor(trend.length / 2);
  let g = '';
  for (let k = 0; k <= 3; k++) {
    const v = lo + (hi - lo) * k / 3, yy = y(v);
    g += `<line x1="${P.l}" x2="${W - P.r}" y1="${yy}" y2="${yy}" stroke="#EFEADF"/>`;
    g += `<text x="${P.l - 6}" y="${yy + 4}" text-anchor="end" font-size="10" fill="#8A8174">${v.toFixed(0)}°</text>`;
  }
  trend.forEach((p, i) => { if ((i - mid) % 4 === 0) g += `<text x="${x(i)}" y="${H - 8}" text-anchor="middle" font-size="10" fill="#8A8174">${p.time}</text>`; });
  g += `<rect x="${x(mid)}" y="${P.t}" width="${W - P.r - x(mid)}" height="${H - P.t - P.b}" fill="#DCE7F0" opacity=".45"/>`;
  g += `<polygon points="${x(0)},${H - P.b} ${pts.join(' ')} ${x(trend.length - 1)},${H - P.b}" fill="#4F7FA8" opacity=".10"/>`;
  g += `<polyline points="${pts.join(' ')}" fill="none" stroke="#4F7FA8" stroke-width="2.2" stroke-linejoin="round"/>`;
  g += `<line x1="${x(mid)}" x2="${x(mid)}" y1="${P.t}" y2="${H - P.b}" stroke="#4F7FA8" stroke-dasharray="3 3"/>`;
  g += `<circle cx="${x(mid)}" cy="${y(trend[mid].temperature)}" r="4.5" fill="#fff" stroke="#4F7FA8" stroke-width="2"/>`;
  g += `<text x="${x(mid) + 6}" y="${P.t + 10}" font-size="10" fill="#4F7FA8">지금</text>`;
  svg.innerHTML = g;

  const fut = temps.slice(mid), d = fut.length > 1 ? fut[fut.length - 1] - fut[0] : 0;
  const trendTxt = d > 1 ? `앞으로 12시간 ${d.toFixed(1)}℃ 오를 전망입니다.` : d < -1 ? `앞으로 12시간 ${Math.abs(d).toFixed(1)}℃ 내려갈 전망입니다.` : '앞으로 12시간 기온 변화는 크지 않습니다.';
  $('insight').textContent = `지난 12시간~앞으로 12시간 범위 ${Math.min(...temps).toFixed(1)}~${Math.max(...temps).toFixed(1)}℃. ${trendTxt}`;
}


async function loadLogs() {
  const logs = await fetch('/api/logs?limit=80').then(r => r.json());
  const box = $('logbox'), atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 30;
  box.innerHTML = logs.map(l => `<div class="logline"><span class="t">${l.time}</span> <span class="lv-${l.level}">[${l.level}]</span> <span class="a">${esc(l.agent)}</span> ${esc(l.message)}</div>`).join('');
  $('log-count').textContent = `${logs.length}건`;
  if (atBottom) box.scrollTop = box.scrollHeight;
}

async function loadStats() {
  const s = await fetch('/api/stats').then(r => r.json());
  $('s-db').innerHTML = `${s.db_rows}<small>건</small>`;
  $('s-src').textContent = `동기화 ${s.syncs}회 · 10분마다 자동`;
  $('db-total').textContent = `weather_logs 전체 ${s.db_rows}건`;
}

async function refresh() {
  const w = await fetch('/api/weather').then(r => r.json());
  renderWeather(w);
  await Promise.all([loadLogs(), loadStats(), loadDbRows()]);
}

async function start() {
  // 처음 열 때 내 위치를 먼저 시도하고, 안 되면 서버가 기억하는 위치(또는 기본 위치)로
  const w = await locate({silent: true});
  if (w) { renderWeather(w); await Promise.all([loadLogs(), loadStats(), loadDbRows()]); }
  else await refresh();
}

async function withBusy(btn, fn) {
  btn.disabled = true;
  try { await fn(); } finally { btn.disabled = false; await Promise.all([loadLogs(), loadStats(), loadDbRows()]); }
}

$('btn-sync').onclick = e => withBusy(e.target, async () => renderWeather(await fetch('/api/sync', {method: 'POST'}).then(r => r.json())));
$('og-btn').onclick = e => withBusy(e.target, async () => {
  if (e.target.dataset.mode === 'reset') {
    locNote = '';
    renderWeather(await fetch('/api/location', {method: 'DELETE'}).then(r => r.json()));
  } else {
    const w = await locate();
    if (w) renderWeather(w);
  }
});
$('btn-report').onclick = e => withBusy(e.target, async () => {
  const r = await fetch('/api/report', {method: 'POST'}).then(r => r.json());
  $('report').style.display = 'block';
  $('report').textContent = r.report;
});

start();
setInterval(loadLogs, 5000);
setInterval(() => { loadStats(); loadDbRows(); }, 30 * 1000);
setInterval(refresh, 10 * 60 * 1000);
