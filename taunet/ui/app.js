const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

let STATIC_DATA = null;
async function get(path) {
  if (STATIC_DATA) return STATIC_DATA[path.replace('/api/', '')];
  try {
    const r = await fetch(path, {cache: 'no-store'});
    if (!r.ok) throw new Error(path + ' ' + r.status);
    return await r.json();
  } catch (e) {
    // Several get() calls run in parallel. The first one may have already
    // loaded the snapshot while the rest were still failing on /api, so
    // always consult STATIC_DATA here rather than only on the first failure.
    if (!STATIC_DATA) {
      const snap = await fetch('data.json', {cache: 'no-store'});
      if (snap.ok) STATIC_DATA = await snap.json();
    }
    if (STATIC_DATA) return STATIC_DATA[path.replace('/api/', '')];
    throw e;
  }
}

function toast(msg) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove('show'), 2200);
}

function programRow(p) {
  const link = p.policy_url ? `<a href="${esc(p.policy_url)}" target="_blank" rel="noreferrer">policy</a>` : 'no link';
  const unverified = p.verification === 'unverified' ? '<span class="badge warn">unverified</span>' : '';
  const reward = p.reward_max ? `$${Number(p.reward_max).toLocaleString()} ${esc(p.reward_currency || '')}` : 'reward unknown';
  const when = (p.launch_date || p.added_at || '').slice(0, 10);
  const tags = (p.tags || '').split(',').filter(Boolean).slice(0, 3)
    .map(t => `<span class="badge">${esc(t.trim())}</span>`).join('');
  return `<div class="row">
    <div class="title">${esc(p.name)}</div>
    <div class="meta">
      <span class="badge hot">score ${p.score}</span>
      <span class="badge">${esc(p.platform || '?')}</span>
      <span>${esc(reward)}</span><span>${esc(when)}</span>
      ${unverified}${tags}${link}
    </div>
  </div>`;
}

function changeRow(c) {
  const link = c.policy_url ? `<a href="${esc(c.policy_url)}" target="_blank" rel="noreferrer">policy</a>` : '';
  return `<div class="row">
    <div class="title">${esc(c.program || 'unmatched')}</div>
    <div class="meta"><span class="badge hot">${esc(c.event_type)}</span>
      <span>${esc((c.detected_at || '').slice(0, 16))}</span>
      <span>${esc((c.detail || '').slice(0, 130))}</span>${link}</div>
  </div>`;
}

function newsRow(n) {
  const link = n.url ? `<a href="${esc(n.url)}" target="_blank" rel="noreferrer">read</a>` : '';
  return `<div class="row"><div class="title">${esc(n.title)}</div>
    <div class="meta"><span class="badge">${esc(n.source || '?')}</span>
    <span>${esc((n.published || '').slice(0, 16))}</span>${link}</div></div>`;
}

async function load() {
  try {
    const [s, p, c, n, d] = await Promise.all([
      get('/api/summary'), get('/api/programs'), get('/api/changes'),
      get('/api/news'), get('/api/digest'),
    ]);
    const counters = [
      ['programs', s.programs], ['scopes', s.scopes], ['feed items', s.feed_items],
      ['change events', s.change_feed], ['verified', s.verified],
    ];
    $('#counters').innerHTML = counters.map(([k, v]) =>
      `<div class="counter"><b>${Number(v).toLocaleString()}</b><span>${k}</span></div>`).join('');
    $('#lastRun').textContent = 'Last completed module: ' + s.last_run;
    $('#overviewPrograms').innerHTML = p.slice(0, 5).map(programRow).join('') || 'nothing new';
    $('#overviewChanges').innerHTML = c.slice(0, 5).map(changeRow).join('') || 'no movement';
    $('#allPrograms').innerHTML = p.map(programRow).join('') || 'nothing new';
    $('#programCount').textContent = '(' + p.length + ')';
    $('#allChanges').innerHTML = c.map(changeRow).join('') || 'no movement';
    $('#allNews').innerHTML = n.map(newsRow).join('') || 'no news';
    $('#digestText').textContent = d.text;
  } catch (e) {
    toast('Load failed: ' + e.message);
  }
}

$('#pills').addEventListener('click', (e) => {
  const btn = e.target.closest('.pill');
  if (!btn) return;
  document.querySelectorAll('.pill').forEach(b => b.classList.toggle('active', b === btn));
  document.querySelectorAll('.view').forEach(v => v.classList.toggle('active', v.id === btn.dataset.section));
});

$('#themeToggle').addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  document.documentElement.dataset.theme = next;
  localStorage.setItem('taunet-theme', next);
});

$('#refresh').addEventListener('click', async () => {
  await load();
  toast('Refreshed');
});

document.documentElement.dataset.theme = localStorage.getItem('taunet-theme') || 'dark';
load();
