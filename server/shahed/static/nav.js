// Общая шапка: вкладки, режим (авто/день/ночь), состояние микрофона.
// Подключение: <div id="nav"></div><script src="/nav.js"></script>
(function () {
  const TABS = [['/', 'Сейчас'], ['/events', 'События'], ['/archive', 'Архив'], ['/algos', 'Алгоритмы'], ['/stats', 'Статистика'], ['/debug', 'Отладка']];
  const css = `
  .navbar { display:flex; flex-wrap:wrap; align-items:center; gap:6px 10px; margin:0 0 12px; padding:6px;
    background:#171a21; border:1px solid #262b36; border-radius:12px; }
  .navbar .tabs { display:flex; gap:2px; flex-wrap:wrap; }
  .navbar .tabs a { color:#8a92a6; text-decoration:none; padding:7px 13px; border-radius:8px; font-weight:600; font-size:14px; }
  .navbar .tabs a.on { background:#262c38; color:#e6e8ee; }
  .navbar .tabs a:hover { color:#e6e8ee; }
  .navbar .sp { flex:1; }
  .navbar .st { display:flex; align-items:center; gap:6px; font-size:12px; color:#8a92a6; white-space:nowrap; }
  .navbar .dot { width:9px; height:9px; border-radius:50%; background:#f25555; display:inline-block; }
  .navbar .dot.ok { background:#3ecf8e; } .navbar .dot.warn { background:#f5a524; }
  .navbar .modes { display:inline-flex; border:1px solid #323948; border-radius:8px; overflow:hidden; }
  .navbar .modes button { background:#1d212a; color:#c9cedb; border:0; border-radius:0; padding:6px 10px; font:inherit; font-size:13px; cursor:pointer; }
  .navbar .modes button.on { background:#6ea8fe; color:#0b1020; font-weight:700; }
  .navbar .cur { font-size:12px; color:#8a92a6; }
  .navbar .al { font-size:12px; padding:5px 10px; border-radius:99px; text-decoration:none; white-space:nowrap; background:#1f2a22; color:#8fd9b0; }
  .navbar .al.on { background:#f25555; color:#fff; font-weight:700; animation: alblink 1.6s infinite; }
  .navbar .al.cfg { background:#2a2618; color:#f5c451; }
  @keyframes alblink { 50% { background:#b52d2d; } }
  @media (pointer: coarse) { .navbar .tabs a { padding:9px 12px; } .navbar .modes button { padding:8px 11px; } }`;
  const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);

  const host = document.getElementById('nav') || (() => { const d = document.createElement('div'); document.querySelector('main').prepend(d); return d; })();
  const here = location.pathname.replace(/\/$/, '') || '/';
  host.innerHTML = `<div class="navbar">
    <div class="tabs">${TABS.map(([h, n]) => `<a href="${h}" class="${(h === '/' ? here === '/' : here.startsWith(h)) ? 'on' : ''}">${n}</a>`).join('')}</div>
    <span class="sp"></span>
    <a class="al" id="navAl" href="/#alert">…</a>
    <select class="st" id="navWake" title="моё состояние: как доставлять сценарии" style="background:#1d212a;color:#c9cedb;border:1px solid #323948;border-radius:8px;padding:4px 6px">
      <option value="auto">Авто</option><option value="sleep">😴 Сплю</option><option value="awake">☀ Не сплю</option><option value="pause">⏸ Пауза</option>
    </select>
    <a class="st" id="navCpu" href="/algos" title="нагрузка на сервер" style="text-decoration:none">CPU —</a>
    <span class="st" title="микрофон"><span class="dot" id="navDot"></span><span id="navSrc">—</span></span>
    <span class="modes" title="режим чувствительности">
      <button data-m="auto">Авто</button><button data-m="day">☀ День</button><button data-m="night">🌙 Ночь</button>
    </span><span class="cur" id="navCur"></span>
  </div>`;

  const NAV = window.NAV = { mode: null };
  function showMode(m) {
    NAV.mode = m;
    host.querySelectorAll('.modes button').forEach(b => b.classList.toggle('on', b.dataset.m === m.setting));
    document.getElementById('navCur').textContent = m.setting === 'auto'
      ? (m.boosted ? 'тревога → чувствительность как ночью' : `сейчас ${m.current === 'night' ? '🌙 ночь' : '☀ день'} (ночь ${m.night_from}:00–${m.night_to}:00)`) : '';
    window.dispatchEvent(new CustomEvent('modechange', { detail: m }));
  }
  host.querySelectorAll('.modes button').forEach(b => b.onclick = async () => {
    const r = await fetch('/api/mode', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ setting: b.dataset.m }) });
    showMode(await r.json());
  });
  async function poll() {
    try {
      const [m, s, a, sys, wk] = await Promise.all([fetch('/api/mode').then(r => r.json()), fetch('/api/status').then(r => r.json()),
        fetch('/api/alert').then(r => r.json()), fetch('/api/system').then(r => r.json()), fetch('/api/wake').then(r => r.json())]);
      const ws = document.getElementById('navWake');
      if (document.activeElement !== ws) {
        ws.value = wk.setting;
        ws.options[0].textContent = wk.setting === 'auto' ? `Авто: ${wk.name}` : 'Авто';
        ws.title = wk.until ? `до ${new Date(wk.until * 1000).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })}` : 'моё состояние';
      }
      if (sys.now) {
        const c = document.getElementById('navCpu');
        c.textContent = `CPU ${Math.round(sys.now.cpu)}% · наш ${Math.round(sys.now.proc_core)}%` + (sys.now.temp ? ` · ${Math.round(sys.now.temp)}°` : '');
        c.style.color = sys.now.cpu > 85 || sys.now.temp > 85 ? '#f25555' : sys.now.cpu > 60 ? '#f5a524' : '';
      }
      if (!NAV.mode || NAV.mode.current !== m.current || NAV.mode.setting !== m.setting || NAV.mode.boosted !== m.boosted) showMode(m);
      const al = document.getElementById('navAl');
      NAV.alert = a;
      if (!a.cfg.oblast && !a.cfg.keywords) { al.className = 'al cfg'; al.textContent = '⚙ укажи область для тревог'; al.href = '/events#alertcfg'; }
      else if (a.active) {
        al.className = 'al on'; al.href = '/#alert';
        al.textContent = '🚨 ТРЕВОГА' + (a.near?.length ? ' · ⚠ РЯДОМ' : '') + (a.threats.length ? ' · ' + [...new Set(a.threats.map(t => t.name))].join(', ') : '');
      } else { al.className = 'al'; al.href = '/#alert'; al.textContent = '✓ тревоги нет'; }
      window.dispatchEvent(new CustomEvent('alertstate', { detail: a }));
      const live = s.source && s.audio_age != null && s.audio_age < 3, w = s.stat || {};
      document.getElementById('navDot').className = 'dot' + (live ? ' ok' : s.source ? ' warn' : '');
      document.getElementById('navSrc').textContent = !s.source ? 'микрофон не подключён' : !live ? 'нет звука'
        : s.source.startsWith('net:') ? `Wi-Fi ${w.rssi ?? ''} дБм` : 'USB';
    } catch (e) { document.getElementById('navDot').className = 'dot'; document.getElementById('navSrc').textContent = 'нет связи с сервером'; }
  }
  document.getElementById('navWake').onchange = async e => {
    await fetch('/api/wake', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ setting: e.target.value }) });
    poll();
  };
  poll(); setInterval(poll, 5000);
})();
