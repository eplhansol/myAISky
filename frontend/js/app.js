const $ = id => document.getElementById(id);
const fmtTime = iso => new Date(iso).toLocaleTimeString('ko-KR', {hour: '2-digit', minute: '2-digit'});

const esc = v => String(v).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const fmtDateTime = iso => new Date(iso).toLocaleString('ko-KR', {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'});

function renderWeather(w) {
  const isKma = w.source.startsWith('기상청');
  $('s-temp').innerHTML = `${w.temperature.toFixed(1)}<small>℃</small>`;
  $('s-loc').textContent = `${w.location} · ${w.condition}`;
  $('s-hum').innerHTML = w.humidity == null ? '–' : `${Math.round(w.humidity)}<small>%</small>`;
  $('s-wind').innerHTML = w.wind_speed == null ? '–' : `${w.wind_speed.toFixed(1)}<small>m/s</small>`;

  const src = $('w-src');
  src.textContent = isKma ? `${w.source} · 격자 ${w.grid}` : `${w.source} (대체)`;
  src.className = 'src ' + (isKma ? 'kma' : 'alt');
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
  drawChart(w.trend || []);
}

function renderOrigin(w, isKma) {
  const coord = w.lat != null ? `북위 ${w.lat.toFixed(2)}° · 동경 ${w.lon.toFixed(2)}°` : '';
  $('origin').className = 'origin ' + (isKma ? 'kma' : 'alt');
  if (isKma) {
    $('og-title').innerHTML = `기상청 · <b>${esc(w.area || '지역 확인 중')}</b> 일대`;
    $('og-sub').textContent = [`격자 ${w.grid} (5km 칸)`, coord, '초단기실황 + 초단기예보', w.provider].filter(Boolean).join(' · ');
  } else {
    $('og-title').innerHTML = `<b>${esc(w.source)}</b> · 기상청 연결에 실패해 대체 소스를 보여 주는 중`;
    $('og-sub').textContent = [coord, w.provider].filter(Boolean).join(' · ');
  }
}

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
    ? rows.map(r => `<tr><td>${r.id}</td><td>${esc(fmtDateTime(r.timestamp))}</td><td>${r.temperature.toFixed(1)}℃</td><td>${esc(r.condition)}</td></tr>`).join('')
    : '<tr><td colspan="4" class="fc-empty">아직 적재된 기록이 없습니다</td></tr>';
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

async function withBusy(btn, fn) {
  btn.disabled = true;
  try { await fn(); } finally { btn.disabled = false; await Promise.all([loadLogs(), loadStats(), loadDbRows()]); }
}

$('btn-sync').onclick = e => withBusy(e.target, async () => renderWeather(await fetch('/api/sync', {method: 'POST'}).then(r => r.json())));
$('btn-report').onclick = e => withBusy(e.target, async () => {
  const r = await fetch('/api/report', {method: 'POST'}).then(r => r.json());
  $('report').style.display = 'block';
  $('report').textContent = r.report;
});

refresh();
setInterval(loadLogs, 5000);
setInterval(() => { loadStats(); loadDbRows(); }, 30 * 1000);
setInterval(refresh, 10 * 60 * 1000);
