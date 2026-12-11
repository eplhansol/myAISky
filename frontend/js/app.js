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
