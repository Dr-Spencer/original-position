// Shared by the big screen and the phones.
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
const store = {
  get(k) { try { return sessionStorage.getItem(k) || localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { sessionStorage.setItem(k, v); localStorage.setItem(k, v); } catch {} },
  drop(k) { try { sessionStorage.removeItem(k); localStorage.removeItem(k); } catch {} },
};

async function post(path, body, token) {
  let r;
  try {
    r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Token': token || '' }, body: JSON.stringify(body) });
  } catch { throw new Error('No connection. Check your internet and try again.'); }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || 'Something went wrong.');
  return d;
}

// Keeps asking the server for the newest state. onGone runs if the game no longer knows us.
function follow(room, token, onState, onGone) {
  let v = 0, live = true, ctl = null;
  (async () => {
    while (live) {
      ctl = new AbortController();
      const limit = setTimeout(() => ctl.abort(), 30000);
      try {
        const r = await fetch(`/api/state?room=${room}&v=${v}`, { headers: { 'X-Token': token }, signal: ctl.signal, cache: 'no-store' });
        const d = await r.json();
        if (!live) return;
        if (r.status === 400) { live = false; return onGone(d.error); }
        if (!r.ok) throw 0;
        document.body.classList.remove('offline');
        v = d.v;
        onState(d);
      } catch (e) {
        if (!live) return;
        if (!(e && e.name === 'AbortError')) { document.body.classList.add('offline'); console.warn('reconnecting', e); }
        await new Promise(f => setTimeout(f, 1200));
      } finally { clearTimeout(limit); }
    }
  })();
  // A phone that was asleep reconnects as soon as it wakes.
  document.addEventListener('visibilitychange', () => { if (!document.hidden && ctl) ctl.abort(); });
}

// Replaces a region only when its content really changed, so typing and scrolling survive updates.
const drawn = new Map();
function put(id, html) {
  if (drawn.get(id) === html) return false;
  drawn.set(id, html);
  $(id).innerHTML = html;
  return true;
}

let clock = null;
function setClock(d) { clock = d.left == null ? null : { end: performance.now() + d.left * 1000, paused: d.paused, left: d.left }; drawClock(); }
function drawClock() {
  const el = $('clock');
  if (!el) return;
  if (!clock) { el.textContent = ''; return; }
  const s = Math.max(0, Math.ceil(clock.paused ? clock.left : (clock.end - performance.now()) / 1000));
  el.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}${clock.paused ? ' paused' : ''}`;
  el.classList.toggle('low', s <= 10 && !clock.paused);
}
setInterval(drawClock, 250);

const STANCE = { for: 'For', against: 'Against', thought: 'Thought' };
const PASS = { majority: 'more than half', twothirds: 'two thirds', unanimous: 'everyone' };
const place = n => n >= 99 ? 'Richest 1%' : n >= 90 ? `Richest ${100 - n}%` : n < 20 ? `Poorest ${n + 1}%` : `Better off than ${n}% of people`;

// One identical figure per player: nobody can be told apart behind the veil.
const figure = (x, y, s, fill, shade) => `<g transform="translate(${x} ${y}) scale(${s})">
  <path d="M-62 200V96C-62 40-34 18 0 18S62 40 62 96V200Z" fill="${fill}"/>
  <path d="M8 18.500C38 22 62 44 62 96V200H22C34 140 30 70 8 18.500Z" fill="${shade}"/>
  <ellipse cx="0" cy="-24" rx="32" ry="37" fill="${fill}"/>
  <path d="M8-60C44-50 42 4 6 12.500C22-8 24-40 8-60Z" fill="${shade}"/></g>`;

function crowd(n) {
  n = Math.max(5, Math.min(n, 22));
  const gap = 1200 / n, s = Math.min(.6, gap / 118);
  let g = '';
  for (let i = 0; i < n; i++) g += figure(gap * (i + .5), 180 - 192 * s + (i % 2 ? -7 : 0), s, '#ff7455', '#d94f35');
  return g;
}
function cloth(from, to) {
  let g = '';
  const w = 50;
  for (let x = from; x < to; x += w) {
    const k = (x / w) % 4, low = 152 + [0, 6, 2, 8][k];
    g += `<path d="M${x} 0H${x + w + 1}V${low}Q${x + w / 2} ${low + 12} ${x} ${low}Z" fill="${['#dfe6f2', '#c3cfe2', '#eef2f9', '#b3c1d8'][k]}"/>`;
  }
  return g;
}
const veilScene = n => `<svg class="scene" viewBox="0 0 1200 180" preserveAspectRatio="xMidYMax slice" aria-hidden="true">${crowd(n)}
  <g class="cl" opacity=".78">${cloth(0, 600)}</g><g class="cr" opacity=".78">${cloth(600, 1200)}</g></svg>`;

function effectsList(list, max) {
  if (!list.length) return '<p>These rules barely touch your position.</p>';
  return `<ul class="effects">${list.slice(0, max).map(e => `<li class="${e.score > 0 ? 'good' : 'bad'}"><b>${e.score > 0 ? 'Helps' : 'Hurts'}</b><span>${esc(e.line)}<small>${esc(e.rule)}, ${e.adopted ? 'adopted' : 'rejected'}</small></span></li>`).join('')}</ul>`;
}
