/* Read the same application records used by terminal logging; no simulated events. */
(() => {
  const byId = id => document.getElementById(id);
  const sidebar = byId('activity-sidebar'), toggle = byId('activity-toggle');
  const resize = byId('activity-resize');
  const widthKey = 'inventory-activity-width';
  let preferredWidth = 340, pointer = null;
  try {
    const saved = Number(localStorage.getItem(widthKey));
    if (Number.isFinite(saved) && saved > 0) preferredWidth = saved;
  } catch (_) { /* Browser storage is optional. */ }
  function bounds() {
    const max = Math.floor(Math.min(720, innerWidth >= 1100 ? innerWidth - 640 : innerWidth * .95));
    return {min: Math.min(260, max), max};
  }
  function setWidth(value, remember = false) {
    const {min, max} = bounds();
    const width = Math.round(Math.max(min, Math.min(max, value)));
    document.documentElement.style.setProperty('--activity-width', `${width}px`);
    resize.setAttribute('aria-valuemin', min);
    resize.setAttribute('aria-valuemax', max);
    resize.setAttribute('aria-valuenow', width);
    resize.setAttribute('aria-valuetext', `${width} pixels`);
    if (remember) {
      preferredWidth = width;
      try {localStorage.setItem(widthKey, String(width));} catch (_) {}
    }
  }
  setWidth(preferredWidth);
  window.addEventListener('resize', () => setWidth(preferredWidth));
  resize.onpointerdown = event => {
    if (event.button !== 0) return;
    event.preventDefault(); pointer = event.pointerId;
    resize.setPointerCapture(pointer);
    document.body.classList.add('activity-resizing');
  };
  resize.onpointermove = event => {
    if (event.pointerId === pointer) setWidth(innerWidth - event.clientX, true);
  };
  function endResize() {
    pointer = null; document.body.classList.remove('activity-resizing');
  }
  resize.onpointerup = resize.onpointercancel = resize.onlostpointercapture = endResize;
  resize.onkeydown = event => {
    const {min, max} = bounds(), current = Number(resize.getAttribute('aria-valuenow'));
    const values = {ArrowLeft: current + 20, ArrowRight: current - 20, Home: min, End: max};
    if (!(event.key in values)) return;
    event.preventDefault(); setWidth(values[event.key], true);
  };
  const list = byId('log-entries'), status = byId('logs-status');
  let cursor = 0, entries = [], paused = false, loading = false;
  function render() {
    const bottom = list.scrollHeight - list.scrollTop - list.clientHeight < 32;
    const previousTop = list.scrollTop;
    const level = byId('logs-level').value;
    list.replaceChildren();
    for (const entry of entries) {
      if (level === 'WARNING' && !['WARNING', 'ERROR', 'CRITICAL'].includes(entry.level)) continue;
      if (level === 'ERROR' && !['ERROR', 'CRITICAL'].includes(entry.level)) continue;
      const line = document.createElement('div'); line.className = 'log-entry'; line.dataset.level = entry.level;
      line.textContent = `${new Date(entry.time * 1000).toLocaleTimeString()} | ${entry.level} | ${entry.source} | ${entry.message}`;
      line.title = line.textContent; list.append(line);
    }
    list.scrollTop = bottom ? list.scrollHeight : previousTop;
  }
  async function poll() {
    if (sidebar.hidden || !byId('logs-view').open || document.hidden || paused || loading) return;
    loading = true;
    try {
      const response = await fetch(`/api/logs?after=${cursor}`, {cache:'no-store'});
      if (!response.ok) throw new Error('Logs unavailable');
      const data = await response.json();
      if (data.reset) entries = [];
      entries = [...entries, ...data.entries].slice(-500); cursor = data.cursor;
      if (data.entries.length || data.reset) render();
      status.textContent = paused ? 'Paused' : `Live · updated ${new Date().toLocaleTimeString()}`;
    } catch (_) {status.textContent = 'Logs unavailable — retrying';}
    finally {loading = false;}
  }
  toggle.onclick = () => {
    sidebar.hidden = !sidebar.hidden;
    document.body.classList.toggle('activity-open', !sidebar.hidden);
    toggle.setAttribute('aria-expanded', String(!sidebar.hidden));
    toggle.textContent = sidebar.hidden ? 'Activity' : 'Close activity';
    poll();
  };
  byId('logs-pause').onclick = () => {
    paused = !paused; byId('logs-pause').textContent = paused ? 'Resume' : 'Pause';
    status.textContent = paused ? 'Paused' : 'Updating…'; poll();
  };
  byId('logs-clear').onclick = () => {entries = []; render();};
  byId('logs-level').onchange = render;
  byId('logs-view').ontoggle = poll;
  document.addEventListener('visibilitychange', poll);
  document.addEventListener('keydown', event => {if (event.key === 'Escape' && !sidebar.hidden) {toggle.click(); toggle.focus();}});
  setInterval(poll, 2000);
})();
