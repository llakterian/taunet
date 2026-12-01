let STATIC_DATA = null;

async function get(path) {
  if (STATIC_DATA) return STATIC_DATA[path.replace('/api/', '')];
  try {
    const r = await fetch(path, {cache: 'no-store'});
    if (!r.ok) throw new Error(path + ' ' + r.status);
    return await r.json();
  } catch (e) {
    // Parallel calls: the first may already have loaded the snapshot, so always
    // consult STATIC_DATA here rather than only on the first failure.
    if (!STATIC_DATA) {
      const snap = await fetch('data.json', {cache: 'no-store'});
      if (snap.ok) STATIC_DATA = await snap.json();
    }
    if (STATIC_DATA) return STATIC_DATA[path.replace('/api/', '')];
    throw e;
  }
}

const $ = (s) => document.querySelector(s);
// HTML entity map written with ASCII escapes only.
const ESCAPES = {};
ESCAPES['\u0026'] = '\u0026amp;';
ESCAPES['\u003c'] = '\u0026lt;';
ESCAPES['\u003e'] = '\u0026gt;';
ESCAPES['\u0022'] = '\u0026quot;';
ESCAPES['\u0027'] = '\u0026apos;';
const esc = (s) => String(s === null || s === undefined ? '' : s)
  .replace(/[\u0026\u003c\u003e\u0022\u0027]/g, c => ESCAPES[c]);

function toast(msg) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove('show'), 2600);
}

const CLASS_BADGE = {
  PAID: '<span class="badge paid">PAID</span>',
  VDP: '<span class="badge vdp">VDP</span>',
  UNKNOWN: '<span class="badge warn">CLASS UNKNOWN</span>'
};
const REACH_BADGE = {
  REACHABLE: '<span class="badge ok">PAYMENT REACHABLE</span>',
  RESTRICTED: '<span class="badge deny">PAYMENT RESTRICTED</span>',
  UNKNOWN: ''
};
const VERIF_BADGE = {
  verified: '<span class="badge ok">POLICY VERIFIED</span>',
  enriched: '<span class="badge">POLICY PAGE READ</span>',
  unverified: '<span class="badge warn">UNVERIFIED</span>'
};

function when(days, basis) {
  if (days > 900) return 'date unknown';
  return basis === 'launch' ? `launched ${days}d ago` : `indexed ${days}d ago`;
}

function policyUrl(p) {
  return p.policy_url
    ? `<a href="${esc(p.policy_url)}" target="_blank" rel="noopener noreferrer">policy</a>`
    : 'no policy link';
}

function programRow(p) {
  const knownIssues = (p.known_issues_url || '') !== '';
  return `<div class="row">
    <div class="title">
      <button class="open-gate" data-id="${p.id}">${esc(p.name)}</button>
      ${CLASS_BADGE[p.reward_class] || CLASS_BADGE.UNKNOWN}
      ${REACH_BADGE[p.payment_reachability] || ''}
      ${VERIF_BADGE[p.verification] || ''}
      ${p.terms_flag ? `<span class="badge deny">${esc(p.terms_flag)}</span>` : ''}
      ${knownIssues ? '<span class="badge">KNOWN ISSUES PAGE</span>' : ''}
    </div>
    <div class="meta">
      <span class="badge hot">score ${p.score}</span>
      <span class="badge">${esc(p.platform || '?')}</span>
      <span>${esc(p.reward_max ? '$' + Number(p.reward_max).toLocaleString() + ' ' + (p.reward_currency || '') : 'reward unknown')}</span>
      <span>${when(p.freshness_days, p.freshness_basis)}</span>
      ${policyUrl(p)}
    </div>
    ${p.vesting && p.vesting !== 'none'
      ? `<div class="meta subtle">payout terms: vesting ${esc(p.vesting)}, asset ${esc(p.payout_asset || 'unknown')}</div>`
      : ''}
  </div>`;
}

function changeRow(c) {
  const toggleId = 'raw-' + c.id;
  const link = c.policy_url
    ? `<a href="${esc(c.policy_url)}" target="_blank" rel="noopener noreferrer">policy</a>` : '';
  return `<div class="row">
    <div class="title">
      ${esc(c.program || 'unmatched')}
      <button class="raw-toggle" data-target="${toggleId}" aria-expanded="false">show raw payload</button>
    </div>
    <div class="meta">
      <span class="badge hot">${esc(c.event_type)}</span>
      <span>${esc((c.detected_at || '').slice(0, 16))}</span>
      <span>${esc(c.detail || '')}${link ? ' ' + link : ''}</span>
    </div>
    <pre class="raw" id="${toggleId}" hidden>${esc(c.detail || '')}</pre>
  </div>`;
}

function clauseRow(c) {
  return `<div class="row">
    <div class="title">${esc(c.program)}</div>
    <div class="meta">
      <span class="badge deny">CLAUSE CHANGED</span>
      <span>${esc(c.changed_terms)}</span>
      <span>${esc((c.fetched_at || '').slice(0, 16))}</span>
      <span>${c.jsonld_modified ? 'page dateModified: ' + esc(c.jsonld_modified) : ''}</span>
      <a href="${esc(c.url)}" target="_blank" rel="noopener noreferrer">policy</a>
    </div>
  </div>`;
}

function newsRow(n) {
  const link = n.url ? `<a href="${esc(n.url)}" target="_blank" rel="noopener noreferrer">read</a>` : '';
  return `<div class="row">
    <div class="title">${esc(n.title)}</div>
    <div class="meta"><span class="badge">${esc(n.source || '?')}</span>
    <span>${esc((n.published || '').slice(0, 16))}</span>${link}</div>
  </div>`;
}

async function load() {
  try {
    const [s, p, c, cl, n, d] = await Promise.all([
      get('/api/summary'), get('/api/programs'), get('/api/changes'),
      get('/api/clauses'), get('/api/news'), get('/api/digest'),
    ]);
    const counters = [
      ['all programs (all time)', s.programs],
      ['paid', s.paid],
      ['disclosure only', s.vdp],
      ['class unknown', s.unknown_class],
      ['launched last 7d', s.launched_7d],
      ['indexed last 7d', s.indexed_7d],
      ['policy versions stored', s.policy_versions],
      ['payment restricted', s.restricted],
    ];
    $('#counters').innerHTML = counters.map(([k, v]) =>
      `<div class="counter"><b>${Number(v).toLocaleString()}</b><span>${k}</span></div>`).join('');
    $('#lastRun').textContent =
      'Last completed module: ' + s.last_run +
      ' · verified ' + (s.verified || 0) + ', policy read ' + (s.policy_read || 0) +
      ', unverified ' + (s.unverified || 0);
    $('#overviewPrograms').innerHTML = p.slice(0, 6).map(programRow).join('') || 'nothing new';
    $('#overviewChanges').innerHTML = c.slice(0, 6).map(changeRow).join('') || 'no movement';
    $('#allPrograms').innerHTML = p.map(programRow).join('') || 'nothing new';
    $('#programCount').textContent = '(' + p.length + ' shown, all time)';
    $('#allChanges').innerHTML = c.map(changeRow).join('') || 'no movement';
    $('#allClauses').innerHTML = cl.map(clauseRow).join('') || 'no clause change recorded yet';
    $('#allNews').innerHTML = n.map(newsRow).join('') || 'no news';
    $('#digestText').textContent = d.text;
  } catch (e) {
    toast('Load failed: ' + e.message);
  }
}

document.addEventListener('click', (ev) => {
  const toggle = ev.target.closest('.raw-toggle');
  if (toggle) {
    const pre = document.getElementById(toggle.dataset.target);
    const hidden = pre.hasAttribute('hidden');
    if (hidden) pre.removeAttribute('hidden'); else pre.setAttribute('hidden', '');
    toggle.textContent = hidden ? 'hide raw payload' : 'show raw payload';
    toggle.setAttribute('aria-expanded', hidden ? 'true' : 'false');
    return;
  }
  const openGate = ev.target.closest('.open-gate');
  if (openGate) {
    document.querySelector('[data-section="gate"]').click();
    $('#gateId').value = openGate.dataset.id;
    runGate();
  }
});

async function runGate() {
  const id = ($('#gateId').value || '').trim();
  const poc = $('#gatePoc').value || '';
  if (!id) { toast('Enter a program id'); return; }
  try {
    const g = await get('/api/gate?id=' + encodeURIComponent(id) +
                        '&poc=' + encodeURIComponent(poc));
    if (!g || !g.program) { $('#gateResult').textContent = 'No program with that id.'; return; }
    const rows = g.gate.map(item => {
      const st = (g.checks || {})[item.id] || '';
      const cls = st === 'BLOCK' ? 'deny' : st === 'WARN' ? 'warn' : 'ok';
      return `<li><span class="badge ${cls}">${st || 'PENDING'}</span> ${esc(item.label)}</li>`;
    });
    const reasons = (g.reasons && g.reasons.length)
      ? '<p class="subtle">reasons: ' + g.reasons.map(esc).join('; ') + '</p>' : '';
    $('#gateResult').innerHTML =
      `<div class="title">${esc(g.program.name)} <span class="badge ${g.verdict === 'BLOCK' ? 'deny' : g.verdict === 'WARN' ? 'warn' : 'ok'}">${esc(g.verdict)}</span></div>` +
      `<p class="subtle">privileged calls found: ${esc((g.privileged_calls || []).join(', ') || 'none')} · samples seen: ${g.unit_samples}</p>` +
      '<ul class="gate-list">' + rows.join('') + '</ul>' + reasons;
  } catch (e) {
    $('#gateResult').textContent = 'Gate lookup failed: ' + e.message;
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

$('#refresh').addEventListener('click', async () => { await load(); toast('Refreshed'); });
$('#gateRun').addEventListener('click', runGate);

document.documentElement.dataset.theme = localStorage.getItem('taunet-theme') || 'dark';
const gateFromHash = location.hash.match(/gate\/(\d+)/);
if (gateFromHash) {
  $('#gateId').value = gateFromHash[1];
  document.querySelector('[data-section="gate"]').click();
}
load();