'use strict';
/* Approval console UI. Vanilla JS, no inline handlers or styles (CSP). State comes from GET /api/state; every change
   happens through POST calls that the server re-validates. */
const $ = s => document.querySelector(s);
const esc = t => String(t == null ? '' : t).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const ICON = {
  key: '<circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M16 7l3 3M14 9l2 2"/>',
  shield: '<path d="M12 3l8 3v6c0 4.5-3.2 8-8 9-4.8-1-8-4.5-8-9V6z"/>',
  lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/>',
  alert: '<path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17.2v.1"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  term: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 10l3 2-3 2M13 14h4"/>',
  pin: '<path d="M12 21s7-6.2 7-11a7 7 0 0 0-14 0c0 4.8 7 11 7 11z"/><circle cx="12" cy="10" r="2.5"/>',
  menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
  home: '<path d="M4 11l8-7 8 7v9H4z"/><path d="M10 20v-6h4v6"/>',
  list: '<path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01"/>',
  hourglass: '<path d="M7 3h10M7 21h10M8 3v3.5a4 4 0 0 0 1.6 3.2L12 12l-2.4 2.3A4 4 0 0 0 8 17.5V21M16 3v3.5a4 4 0 0 1-1.6 3.2L12 12l2.4 2.3A4 4 0 0 1 16 17.5V21"/>',
};
const icon = n => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + ICON[n] + '</svg>';

let S = null;               // last state from the server
let N = { product: 'Breakglass', agent: 'the agent', target: 'the server', access: 'root' };   // replaced by the server's names
const PH = /\{(agent|target|access|product)\}/g;
const T = t => t.replace(PH, (_, k) => esc(N[k]));      // HTML string with {placeholders}
const TX = t => t.replace(PH, (_, k) => N[k]);          // plain text (title, toasts, dialog titles)
let skew = 0;               // server clock - browser clock (seconds)
let busy = null;            // id of the action in flight (disables its button)
let sig = '';
const nowS = () => Date.now() / 1000 + skew;

/* ------------------------------------------------------------ formatting */
const pad = n => String(n).padStart(2, '0');
const clock = t => { const d = new Date(t * 1000); return pad(d.getHours()) + ':' + pad(d.getMinutes()); };
function when(t) {
  const d = new Date(t * 1000), n = new Date(nowS() * 1000);
  const day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(n) - day(d)) / 864e5);
  if (diff === 0) return 'Today ' + clock(t);
  if (diff === 1) return 'Yesterday ' + clock(t);
  return d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' }) + ' ' + clock(t);
}
function ago(t) {
  const s = Math.max(0, nowS() - t);
  if (s < 45) return 'just now';
  if (s < 3600) return Math.round(s / 60) + ' min ago';
  if (s < 86400) return Math.round(s / 3600) + ' h ago';
  return Math.round(s / 86400) + ' d ago';
}
function mmss(sec) {
  sec = Math.max(0, Math.ceil(sec));
  const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
  return h ? h + ':' + pad(m) + ':' + pad(s) : pad(m) + ':' + pad(s);
}
const shortId = c => c.replace(/^.*?(?=\d{8}T\d{6}-)/, '').slice(0, 26);
const dur = m => m >= 60 ? (m % 60 ? Math.floor(m / 60) + ' h ' + (m % 60) + ' min' : m / 60 + ' h') : m + ' min';

/* ------------------------------------------------------------ API */
async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  let j = {};
  try { j = await r.json(); } catch (e) { /* non-JSON error page */ }
  if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
}
const b64u = b => btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const unb = s => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - s.length % 4) % 4)), c => c.charCodeAt(0));
function credJSON(c) {
  const r = c.response, o = { id: c.id, rawId: b64u(c.rawId), type: c.type, clientExtensionResults: c.getClientExtensionResults() };
  o.response = r.attestationObject
    ? { clientDataJSON: b64u(r.clientDataJSON), attestationObject: b64u(r.attestationObject), transports: r.getTransports ? r.getTransports() : [] }
    : { clientDataJSON: b64u(r.clientDataJSON), authenticatorData: b64u(r.authenticatorData), signature: b64u(r.signature), userHandle: r.userHandle ? b64u(r.userHandle) : null };
  return o;
}

/* ------------------------------------------------------------ toasts + dialogs */
function toast(msg, bad) {
  const el = document.createElement('div');
  el.className = 'toast' + (bad ? ' bad' : '');
  el.innerHTML = icon(bad ? 'alert' : 'check') + '<span>' + esc(msg) + '</span>';
  $('#toasts').appendChild(el);
  setTimeout(() => el.remove(), bad ? 7000 : 4000);
}
function dialog(html) {
  const d = $('#dlg');
  d.innerHTML = '<div class="dlg-in">' + html + '</div>';
  if (!d.open) d.showModal();
  return new Promise(res => { d.onclose = () => res(d.returnValue); });
}
const closeDlg = v => { const d = $('#dlg'); d.returnValue = v; d.close(); };
async function confirmBox(title, text, yes, solid) {
  const p = dialog('<h2>' + esc(title) + '</h2><p>' + text + '</p><div class="actions"><button class="btn" data-act="dlg-no">Keep it</button>' +
    '<button class="btn danger ' + (solid ? 'solid' : '') + '" data-act="dlg-yes">' + esc(yes) + '</button></div>');
  return (await p) === 'yes';
}

/* ------------------------------------------------------------ views */
function chip(ic, label, val) { return '<li class="fact">' + icon(ic) + label + (val ? ' <b>' + val + '</b>' : '') + '</li>'; }

function idleView(s) {
  const last = s.history[0];
  const L = last ? LABEL[last.status] || { t: last.status } : null;
  return '<section class="card panel"><div class="idle"><div class="idle-ico">' + icon('lock') + '</div><div>' +
    '<span class="tag mut">No active access</span>' +
    T('<h1 class="headline">{agent} is running unprivileged</h1>') +
    T('<p class="lede">It can only get {access} on {target} while you have approved a request here, and only for the time you approved.</p>') +
    (last ? '<p class="last">Last request: <b>' + esc(last.reason) + '</b> &middot; ' + esc(L.t.toLowerCase()) + ' <span data-ago="' + last.at + '">' + ago(last.at) + '</span></p>' : '') +
    '</div></div></section>';
}

function pendingView(p, s) {
  const canApprove = s.credentials > 0;
  const isBusy = busy === 'approve:' + p.id;
  return '<section class="card panel"><span class="tag warn pulse"><i class="dot"></i>Approval requested</span>' +
    '<h1 class="headline">' + esc(p.reason) + '</h1>' +
    T('<p class="lede">{agent} asks for {access} on <b>{target}</b> for <b>') + esc(dur(p.minutes)) + '</b>. If you approve now, access ends at <b class="num" data-endsat="' + p.minutes + '"></b>.</p>' +
    '<ul class="facts">' + chip('clock', 'Duration', esc(dur(p.minutes))) + chip('pin', 'Only from', '<span class="mono">' + esc(s.policy.source) + '</span>') +
    chip('key', T('{agent} key'), '<span class="mono">' + esc(p.fp.replace('SHA256:', '').slice(0, 12)) + '&hellip;</span>') + '</ul>' +
    '<ul class="terms">' +
    '<li>' + icon('check') + '<span>Signed as a <b>single-use SSH certificate</b>, bound to that key and that address.</span></li>' +
    '<li>' + icon('check') + T('<span>Every command is <b>logged on {target}</b> with the certificate ID.</span></li>') +
    '<li>' + icon('check') + T('<span>You can <b>revoke it at any moment</b>; {agent} can also end it itself.</span></li></ul>') +
    '<div class="meter"><div class="meter-top"><span>Request expires unanswered</span><b class="num" data-count="' + p.expires + '">&nbsp;</b></div>' +
    '<div class="bar-track"><div class="bar-fill" data-bar-from="' + p.created + '" data-bar-to="' + p.expires + '"></div></div></div>' +
    '<div class="actions">' +
    (canApprove ? '<button class="btn primary" data-act="approve" data-id="' + esc(p.id) + '"' + (isBusy ? ' disabled' : '') + '>' +
      (isBusy ? '<i class="spin"></i>Touch your security key&hellip;' : icon('key') + 'Approve with security key') + '</button>' : '') +
    '<button class="btn danger" data-act="deny" data-id="' + esc(p.id) + '"' + (isBusy ? ' disabled' : '') + '>Deny</button></div>' +
    (canApprove ? '' : '<div class="notice bad">' + icon('alert') + '<span><b>No security key is registered.</b> Add one in the sidebar first.</span></div>') +
    '</section>';
}

function deliveringView(p, s) {
  const slow = nowS() - p.approved > 30;
  const off = !s.relay.online;
  return '<section class="card panel"><span class="tag warn pulse"><i class="dot"></i>Delivering</span>' +
    T('<h1 class="headline">Approved &mdash; handing the certificate to {agent}</h1>') +
    '<p class="lede">' + esc(p.reason) + ' &middot; ' + esc(dur(p.minutes)) + '</p>' +
    '<ol class="steps">' +
    '<li class="step done"><span class="mk">' + icon('check') + '</span><span>You approved with your security key</span><span class="t">' + clock(p.approved) + '</span></li>' +
    '<li class="step done"><span class="mk">' + icon('check') + '</span><span>Certificate signed</span><span class="t"></span></li>' +
    T('<li class="step now"><span class="mk"><i class="spin"></i></span><span>Installing on {agent}</span><span class="t num" data-since="') + p.approved + '"></span></li></ol>' +
    (off ? '<div class="notice bad">' + icon('alert') + T('<span><b>The relay on {target} is not answering.</b> It has not polled recently, so the certificate cannot be delivered.</span></div>')
      : slow ? '<div class="notice">' + icon('hourglass') + '<span><b>Taking longer than usual.</b> The relay rejected the certificate or the delivery is stuck.</span></div>' : '') +
    '<div class="meter"><div class="meter-top"><span>Gives up and revokes the certificate in</span><b class="num" data-count="' + p.deliver_by + '">&nbsp;</b></div>' +
    '<div class="bar-track"><div class="bar-fill" data-bar-from="' + p.approved + '" data-bar-to="' + p.deliver_by + '"></div></div></div>' +
    '<div class="actions"><button class="btn danger" data-act="cancel" data-id="' + esc(p.id) + '"' + (busy === 'cancel:' + p.id ? ' disabled' : '') + '>Cancel delivery</button></div></section>';
}

function activeView(a, s) {
  const rev = a.status === 'revoking';
  const who = a.revoke && a.revoke.by === 'agent' ? esc(N.agent) : 'you';
  const off = !s.relay.online;
  return '<section class="card panel"><div class="live">' +
    '<div class="ring ' + (rev ? 'revoking' : '') + '"><svg viewBox="0 0 120 120" aria-hidden="true"><circle class="trk" cx="60" cy="60" r="54" pathLength="100"/>' +
    '<circle class="val" cx="60" cy="60" r="54" pathLength="100" data-ring-from="' + a.started + '" data-ring-to="' + a.expires + '"/></svg>' +
    '<div class="ring-c"><div class="big num" data-count="' + a.expires + '">&nbsp;</div><div class="cap">' + (rev ? 'revoking' : 'remaining') + '</div></div></div>' +
    '<div>' + (rev ? '<span class="tag bad pulse"><i class="dot"></i>Revoking</span>' : T('<span class="tag ok"><i class="dot"></i>{access} access active</span>')) +
    '<h2 class="headline">' + esc(a.reason) + '</h2>' +
    '<ul class="facts">' + chip('clock', 'Ends', clock(a.expires)) + chip('term', 'Granted for', esc(dur(a.minutes))) + '</ul></div></div>' +
    '<div class="cert"><span class="faint">Certificate</span><code class="mono" title="' + esc(a.cert_id) + '">' + esc(a.cert_id) + '</code>' +
    '<button class="iconbtn" data-act="copy" data-v="' + esc(a.cert_id) + '" aria-label="Copy certificate ID" title="Copy">' + icon('copy') + '</button></div>' +
    (rev ? '<div class="notice ' + (off ? 'bad' : '') + '">' + icon(off ? 'alert' : 'hourglass') + '<span>' +
      (off ? T('<b>{target} has not confirmed.</b> The relay is not answering, so the revocation is not enforced yet. The certificate still expires on its own at ') + clock(a.expires) + '.'
        : nowS() - (a.revoke ? a.revoke.at : nowS()) > 30
          ? T('<b>{target} has not confirmed after ') + Math.round(nowS() - a.revoke.at) + T(' s.</b> Open sessions may be closed, but {target} may not be refusing the certificate. Check the relay log; it expires on its own at ') + clock(a.expires) + '.'
          : T('<b>Waiting for {target} to confirm.</b> Ended by ') + who + '; the certificate is being revoked and open sessions closed.') + '</span></div>'
      : '<div class="actions"><button class="btn danger" data-act="revoke" data-id="' + esc(a.id) + '"' + (busy === 'revoke:' + a.id ? ' disabled' : '') + '>' + icon('x') + 'Revoke access now</button></div>') +
    '</section>';
}

const LABEL = {
  delivered: { t: 'Granted', c: 'ok' }, completed: { t: 'Completed', c: 'ok' }, revoked: { t: 'Revoked', c: 'bad' },
  ended: { t: 'Ended', c: '' }, superseded: { t: 'Replaced', c: '' }, denied: { t: 'Denied', c: 'bad' },
  cancelled: { t: 'Cancelled', c: '' }, expired: { t: 'Unanswered', c: 'warn' }, failed: { t: 'Delivery failed', c: 'bad' },
  approved: { t: 'Approved', c: 'ok' },
};
const WHO = by => by === 'agent' ? 'by ' + esc(N.agent) : by === 'user' ? 'by you' : by === 'system' ? 'automatically' : '';

function evRow(x, s) {
  const L = LABEL[x.status] || { t: x.status, c: '' };
  const g = s && s.active && s.active.id === x.id ? s.active.status : '';
  const live = g === 'active', revk = g === 'revoking';
  const by = x.by && (x.status === 'revoked' || x.status === 'ended' || x.status === 'cancelled' || x.status === 'denied' || x.status === 'failed') ? WHO(x.by) : '';
  return '<li class="ev ' + (revk ? 'bad' : live ? 'ok' : L.c) + '"><i class="pip"></i><div><div class="why">' + esc(x.reason) + '</div>' +
    '<div class="meta"><span>' + esc(dur(x.minutes)) + '</span><span title="' + esc(when(x.at)) + '" data-ago="' + x.at + '">' + esc(ago(x.at)) + '</span>' +
    (x.cert_id ? '<button class="iconbtn txt" data-act="copy" data-v="' + esc(x.cert_id) + '" title="Copy certificate ID"><span class="mono">' + esc(shortId(x.cert_id)) + '</span></button>' : '') +
    '</div></div><div class="st">' + esc(revk ? 'Revoking' : live ? 'In progress' : L.t) + (by ? '<div class="by">' + by + '</div>' : '') + '</div></li>';
}

const RECENT = 5;           // rows of the live list shown on the page; the rest is in the permanent record ("Show more")
function feedView(s) {
  if (H.open) return histCard();
  const rows = s.history.slice(0, RECENT).map(x => evRow(x, s)).join('');
  return '<section class="card" id="feed"><div class="card-h"><h2>Activity</h2><span class="subn">latest ' + Math.min(RECENT, s.history.length) + '</span></div>' +
    (rows ? '<ul class="feed">' + rows + '</ul><div class="more"><button class="btn sm" data-act="hist-open">Show more</button></div>'
          : T('<div class="empty">Nothing yet. Requests from {agent} will show up here.</div>')) + '</section>';
}

/* ------------------------------------------------------------ history: the permanent record, filtered and paged */
const H = { open: false, status: '', q: '', from: '', to: '', page: 1, per: 10, data: null, err: '', loading: false, seq: 0, timer: null };
const HIST_STATUS = [['', 'Any result'], ['granted', 'Granted (any)'], ['notgranted', 'Not granted (any)'],
  ['completed', 'Completed'], ['ended', 'Ended'], ['revoked', 'Revoked'], ['superseded', 'Replaced'],
  ['denied', 'Denied'], ['cancelled', 'Cancelled'], ['expired', 'Unanswered'], ['failed', 'Delivery failed']];
const dayStart = v => { const [y, m, d] = v.split('-').map(Number); return Math.floor(new Date(y, m - 1, d).getTime() / 1000); };
function histURL() {
  const p = new URLSearchParams();
  if (H.status) p.set('status', H.status);
  if (H.q.trim()) p.set('q', H.q.trim().slice(0, 100));
  if (H.from) p.set('from', dayStart(H.from));
  if (H.to) p.set('to', dayStart(H.to) + 86399);
  p.set('page', H.page); p.set('per', H.per);
  return '/api/history?' + p;
}
async function histLoad() {
  if (H.from && H.to && H.from > H.to) { H.err = 'The first date is after the last date.'; H.data = null; drawHistBody(); return; }
  const mine = ++H.seq;
  H.loading = true; H.err = ''; drawHistBody();
  try {
    const d = await api(histURL());
    if (mine !== H.seq) return;                          // a newer request is in flight: ignore this answer
    H.data = d; H.page = d.page;
  } catch (e) {
    if (mine !== H.seq) return;
    H.err = e.message; H.data = null;
  }
  H.loading = false; drawHistBody();
}
function histBody() {
  if (H.err) return '<div class="empty">Could not load the history: ' + esc(H.err) + '<div class="actions-c"><button class="btn sm" data-act="hist-retry">Try again</button></div></div>';
  const d = H.data;
  if (!d) return '<div class="empty">Loading&hellip;</div>';
  if (!d.rows.length) return d.all === 0 ? '<div class="empty">Nothing recorded yet.</div>'
    : '<div class="empty">No request matches these filters.<div class="actions-c"><button class="btn sm" data-act="hist-clear">Clear filters</button></div></div>';
  return '<ul class="feed' + (H.loading ? ' dim' : '') + '">' + d.rows.map(x => evRow(x, null)).join('') + '</ul>' +
    '<div class="pager"><button class="btn sm" data-act="hist-prev"' + (d.page <= 1 ? ' disabled' : '') + '>Previous</button>' +
    '<span class="subn" role="status">Page ' + d.page + ' of ' + d.pages + ' &middot; ' + d.total + (d.total === 1 ? ' request' : ' requests') + '</span>' +
    '<button class="btn sm" data-act="hist-next"' + (d.page >= d.pages ? ' disabled' : '') + '>Next</button></div>';
}
function histCard() {
  const opts = HIST_STATUS.map(o => '<option value="' + o[0] + '"' + (H.status === o[0] ? ' selected' : '') + '>' + esc(o[1]) + '</option>').join('');
  return '<section class="card" id="feed"><div class="card-h"><h2>History</h2><button class="btn sm" data-act="hist-close">' + (NARROW.matches ? 'Home' : 'Back to activity') + '</button></div>' +
    '<div class="hist-filters" role="search">' +
    '<div class="field"><label for="hf-q">Reason contains</label><input id="hf-q" type="search" maxlength="100" autocomplete="off" spellcheck="false" placeholder="e.g. backup" value="' + esc(H.q) + '"></div>' +
    '<div class="field"><label for="hf-status">Result</label><select id="hf-status">' + opts + '</select></div>' +
    '<div class="field"><label for="hf-from">From</label><input id="hf-from" type="date" value="' + esc(H.from) + '"></div>' +
    '<div class="field"><label for="hf-to">To</label><input id="hf-to" type="date" value="' + esc(H.to) + '"></div>' +
    '<div class="hist-tools"><button class="btn sm" data-act="hist-clear">Clear filters</button>' +
    '<a class="btn sm" href="/api/history/download" download>Download history</a></div></div>' +
    '<div id="hist-body">' + histBody() + '</div></section>';
}
function drawHistBody() { const el = $('#hist-body'); if (el) el.innerHTML = histBody(); }
function keepFocus(fn) {
  const a = document.activeElement;
  const k = a && a.id && a.id.indexOf('hf-') === 0 ? { id: a.id, s: a.selectionStart, e: a.selectionEnd } : null;
  fn();
  if (k) { const el = document.getElementById(k.id); if (el) { el.focus(); try { el.setSelectionRange(k.s, k.e); } catch (x) { /* date and select inputs have no selection */ } } }
}
function redrawFeed() { keepFocus(() => { const el = $('#feed'); if (el && S) el.outerHTML = feedView(S); }); tick(); }
const openHist = () => nav('history');
const closeHist = () => nav('home');
function histFilterChanged(e) {
  const t = e.target;
  if (!t.id || t.id.indexOf('hf-') !== 0) return;
  H.status = $('#hf-status').value; H.q = $('#hf-q').value; H.from = $('#hf-from').value; H.to = $('#hf-to').value; H.page = 1;
  clearTimeout(H.timer);
  H.timer = setTimeout(histLoad, e.type === 'input' ? 300 : 0);       // typing waits for a pause; selects and dates are immediate
}

const backBtn = () => '<button class="btn sm" data-nav="home">Home</button>';
function policyCard(s, back) {
  const P = s.policy;
  return '<section class="card"><div class="card-h"><h2>Access policy</h2>' + (back ? backBtn() : '') + '</div><div class="card-b"><dl class="kv">' +
    T('<div><dt>Scope</dt><dd>{access} on {target}</dd></div>') +
    '<div><dt>Usable from</dt><dd class="mono">' + esc(P.source) + '</dd></div>' +
    '<div><dt>Longest grant</dt><dd>' + esc(dur(P.max_minutes)) + '</dd></div>' +
    '<div><dt>Request window</dt><dd>' + Math.round(P.request_ttl / 60) + ' min</dd></div>' +
    '<div><dt>Rate limit</dt><dd>' + P.per_hour + ' / hour</dd></div>' +
    '<div><dt>Approval</dt><dd>Security key + PIN</dd></div></dl>' +
    T('<p class="hint">Revoking ends the grant for good: the certificate is blacklisted on {target} and open sessions are closed.</p></div></section>');
}
function keysCard(s, back) {
  const k = s.keys.map(x => '<li class="keyrow">' + icon('key') + '<div><b>' + esc(x.name) + '</b><span>' + (x.added ? 'Added ' + esc(when(x.added)) : 'Registered') + '</span></div></li>').join('');
  return '<section class="card"><div class="card-h"><h2>Security keys</h2>' + (back ? backBtn() : '<span class="subn">' + s.keys.length + ' registered</span>') + '</div><div class="card-b">' +
    (back ? '<p class="subn mb">' + s.keys.length + ' registered</p>' : '') +
    (k ? '<ul class="keys">' + k + '</ul>' : '<p class="muted mb">No key registered yet. Without one, nothing can be approved.</p>') +
    '<button class="btn sm" data-act="enroll">' + icon('plus') + (s.keys.length ? 'Add another key' : 'Register a key') + '</button>' +
    (s.keys.length === 1 ? '<p class="hint">Only one key is registered. Add a backup so a lost key does not lock you out.</p>' : '') + '</div></section>';
}
function sideView(s) { return policyCard(s, false) + keysCard(s, false); }

/* ------------------------------------------------------------ screens and the menu (narrow widths) */
const NARROW = window.matchMedia('(max-width: 55.99rem)');      // below this the sidebar is replaced by the burger menu
const VIEWS = ['history', 'policy', 'keys'];
const curView = () => { const v = location.hash.slice(1); return VIEWS.indexOf(v) >= 0 ? v : 'home'; };
let shown = curView();
function firstKeyCard() {
  return '<section class="card panel"><div class="idle"><div class="idle-ico">' + icon('key') + '</div><div>' +
    '<span class="tag mut">Setup needed</span><h1 class="headline">Register your first security key</h1>' +
    '<p class="lede">Nothing can be approved until a key is registered. Generate a one-time code on the approver host, then enter it here and touch the key.</p>' +
    '<div class="actions"><button class="btn primary" data-act="enroll">' + icon('plus') + 'Register a key</button></div></div></div></section>';
}
function screenHTML(s, main) {
  const v = curView();
  if (NARROW.matches) {
    if (v === 'history') return '<div class="stack">' + histCard() + '</div>';
    if (v === 'policy') return '<div class="stack">' + policyCard(s, true) + '</div>';
    if (v === 'keys') return '<div class="stack">' + keysCard(s, true) + '</div>';
    return '<div class="stack">' + (s.keys.length ? '' : firstKeyCard()) + main + feedView(s) + '</div>';
  }
  return '<div class="grid"><div class="stack">' + main + feedView(s) + '</div><aside class="stack">' + sideView(s) + '</aside></div>';
}
const menuEl = () => document.getElementById('menu');
function menuHTML(s) {
  const v = curView(), n = s ? s.keys.length : 0;
  const it = (id, ic, label, note) => '<li><button class="mi" data-nav="' + id + '"' + (v === id ? ' aria-current="page"' : '') + '>' + icon(ic) + '<span>' + label + '</span>' + (note || '') + '</button></li>';
  return '<div class="menu-in"><div class="menu-h"><strong>' + esc(N.product) + '</strong><button class="iconbtn lg" id="menu-x" type="button" aria-label="Close menu">' + icon('x') + '</button></div>' +
    '<nav aria-label="Pages"><ul>' + it('home', 'home', 'Home') + it('history', 'list', 'History') + it('policy', 'shield', 'Access policy') +
    it('keys', 'key', 'Security keys', n ? '<small>' + n + '</small>' : '<small class="warnb">None</small>') + '</ul></nav>' +
    (s ? '<div class="menu-f"><i class="dot ' + healthDot(s) + '"></i><span>' + healthText(s) + '</span></div>' : '') + '</div>';
}
function menuSync() {
  const m = menuEl(), b = document.getElementById('burger');
  const need = !!(S && S.pending && S.pending.status === 'pending');
  b.toggleAttribute('data-alert', need && curView() !== 'home');
  b.setAttribute('aria-label', need ? 'Menu, a request is waiting for approval' : 'Menu');
  if (S) { const html = menuHTML(S); if (m.dataset.h !== html) { m.innerHTML = html; m.dataset.h = html; } }
}
function openMenu() {
  const m = menuEl();
  if (m.open || !NARROW.matches) return;
  menuSync(); m.showModal();
  document.getElementById('burger').setAttribute('aria-expanded', 'true');
  const cur = m.querySelector('[aria-current]') || m.querySelector('.mi');
  if (cur) cur.focus();
}
function closeMenu() { const m = menuEl(); if (m.open) m.close(); }
function nav(v) {
  closeMenu();
  if (v !== curView()) history.pushState(null, '', v === 'home' ? location.pathname + location.search : '#' + v);
  syncView();
}
function syncView() {
  const v = curView(), wantHist = v === 'history';
  if (wantHist && !H.open) { H.open = true; histLoad(); } else if (!wantHist) H.open = false;
  closeMenu();
  if (v !== shown) { shown = v; if (NARROW.matches) window.scrollTo(0, 0); }
  if (S) { render(); }
}

const healthDot = s => s.relay.online ? 'ok' : s.relay.seen ? 'bad' : 'warn';
const healthText = s => s.relay.online ? 'Relay online' : s.relay.seen ? 'Relay offline' : 'Relay not seen yet';
function healthView(s) {
  $('#health').innerHTML = '<i class="dot ' + healthDot(s) + '"></i><span class="ht">' + healthText(s) + '</span>';    // on phones only the dot shows; the menu spells it out
}

function render() {
  const s = S, p = s.pending, a = s.active;
  let main = '';
  if (p && p.status === 'pending') main += pendingView(p, s);
  else if (p && p.status === 'approved') main += deliveringView(p, s);
  if (a && (a.status === 'active' || a.status === 'revoking')) main += activeView(a, s);
  if (!main) main = idleView(s);
  keepFocus(() => { $('#app').innerHTML = screenHTML(s, main); });
  healthView(s);
  menuSync();
  title();
  tick();
}

function title() {
  const s = S, p = s.pending, a = s.active;
  const tail = ' \u2014 ' + N.product;
  document.title = p && p.status === 'pending' ? '\u25CF Approval requested' + tail
    : p && p.status === 'approved' ? 'Delivering' + tail
    : a && a.status === 'revoking' ? 'Revoking' + tail
    : a ? '\u25CF Access active' + tail : N.product;
}

/* ------------------------------------------------------------ live clocks */
function tick() {
  if (!S) return;
  const t = nowS();
  document.querySelectorAll('[data-count]').forEach(e => { e.textContent = mmss(+e.dataset.count - t); });
  document.querySelectorAll('[data-ago]').forEach(e => { e.textContent = ago(+e.dataset.ago); });
  document.querySelectorAll('[data-since]').forEach(e => { e.textContent = Math.max(0, Math.floor(t - +e.dataset.since)) + ' s'; });
  document.querySelectorAll('[data-endsat]').forEach(e => { e.textContent = clock(t + (+e.dataset.endsat) * 60); });
  document.querySelectorAll('[data-bar-from]').forEach(e => {
    const f = +e.dataset.barFrom, to = +e.dataset.barTo;
    e.style.setProperty('--p', Math.max(0, Math.min(100, (to - t) / (to - f) * 100)).toFixed(2));
  });
  document.querySelectorAll('[data-ring-from]').forEach(e => {
    const f = +e.dataset.ringFrom, to = +e.dataset.ringTo;
    e.style.setProperty('--p', Math.max(0, Math.min(100, (t - f) / (to - f) * 100)).toFixed(2));
  });
}

/* ------------------------------------------------------------ data loop */
async function refresh() {
  try {
    const s = await api('/api/state');
    skew = s.now - Date.now() / 1000;
    if (s.names) N = s.names;
    S = s;
    const p = s.pending;
    // everything that changes what is drawn; clocks are handled by tick() without re-rendering
    const key = JSON.stringify([p, s.active, s.history, s.keys, s.credentials, s.relay.online, !!s.relay.seen, busy,
      p && p.status === 'approved' ? nowS() - p.approved > 30 : null,
      s.active && s.active.revoke ? nowS() - s.active.revoke.at > 30 : null]);
    healthView(s);
    if (key !== sig && !$('#dlg').open) { sig = key; render(); }
  } catch (e) {
    $('#health').innerHTML = '<i class="dot bad"></i><span class="ht">Connection lost</span>';
  }
}
function delay() {
  if (!S) return 1500;
  const hot = (S.pending) || (S.active && S.active.status !== 'active');
  return hot ? 2000 : 6000;
}
async function loop() {
  if (!document.hidden && !$('#dlg').open) await refresh();
  setTimeout(loop, delay());
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
setInterval(tick, 1000);

/* ------------------------------------------------------------ actions */
async function approve(id) {
  busy = 'approve:' + id; sig = ''; render();
  try {
    const o = await api('/api/approve/options', { id });
    o.challenge = unb(o.challenge);
    o.allowCredentials = (o.allowCredentials || []).map(c => ({ ...c, id: unb(c.id) }));
    const c = await navigator.credentials.get({ publicKey: o });
    await api('/api/approve/verify', { id, credential: credJSON(c) });
    toast(TX('Approved. Delivering the certificate to {agent}.'));
  } catch (e) {
    toast(e.name === 'NotAllowedError' ? 'Cancelled on the security key.' : 'Not approved: ' + e.message, true);
  }
  busy = null; sig = ''; await refresh();
}
async function simple(kind, id, path, okMsg) {
  busy = kind + ':' + id; sig = ''; render();
  try { await api(path, { id }); toast(okMsg); } catch (e) { toast(e.message, true); }
  busy = null; sig = ''; await refresh();
}
async function enroll() {
  const p = dialog('<h2>Register a security key</h2><p>Generate a one-time code on the approver host with its <span class="mono">enroll</span> command (valid 10 minutes, single use), enter it here, then touch the key.</p>' +
    '<div class="field"><label for="code">Enrollment code</label><input id="code" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="a1b2-c3d4-e5f6"></div>' +
    '<div class="field"><label for="kname">Key name</label><input id="kname" autocomplete="off" placeholder="e.g. Backup key"></div>' +
    '<div class="actions"><button class="btn" data-act="dlg-no">Cancel</button><button class="btn primary" data-act="dlg-enroll">Register</button></div>');
  if ((await p) !== 'enroll') return;
}
async function doEnroll() {
  const code = $('#code').value.trim(), name = $('#kname').value.trim() || 'key';
  if (!code) { $('#code').focus(); return; }
  const btn = document.querySelector('[data-act="dlg-enroll"]');
  btn.disabled = true; btn.innerHTML = '<i class="spin"></i>Touch your key&hellip;';
  try {
    const o = await api('/api/register/options', { code });
    o.challenge = unb(o.challenge); o.user.id = unb(o.user.id);
    o.excludeCredentials = (o.excludeCredentials || []).map(c => ({ ...c, id: unb(c.id) }));
    const c = await navigator.credentials.create({ publicKey: o });
    await api('/api/register/verify', { code, credential: credJSON(c), name });
    closeDlg('enroll'); toast('Security key registered.');
    sig = ''; await refresh();
  } catch (e) {
    btn.disabled = false; btn.textContent = 'Register';
    toast(e.name === 'NotAllowedError' ? 'Cancelled on the security key.' : 'Registration failed: ' + e.message, true);
  }
}

document.addEventListener('click', async e => {
  const nv = e.target.closest('[data-nav]');
  if (nv) { nav(nv.dataset.nav); return; }
  if (e.target.closest('#burger')) { openMenu(); return; }
  if (e.target.closest('#menu-x') || e.target === menuEl()) { closeMenu(); return; }
  const b = e.target.closest('[data-act]');
  if (!b) return;
  const a = b.dataset.act, id = b.dataset.id;
  if (a === 'approve') approve(id);
  else if (a === 'deny') simple('deny', id, '/api/deny', 'Request denied.');
  else if (a === 'cancel') simple('cancel', id, '/api/cancel', 'Delivery cancelled. The certificate was revoked.');
  else if (a === 'revoke') {
    const g = S && S.active;
    if (await confirmBox(TX('Revoke {access} access now?'), T('{agent} loses {access} on {target} immediately. The certificate is blacklisted, and any command still running in the session is <b>terminated</b>.') +
      (g ? ' It would otherwise run until ' + clock(g.expires) + '.' : ''), 'Revoke now', true)) simple('revoke', id, '/api/revoke', TX('Revoking. Waiting for {target} to confirm.'));
  }
  else if (a === 'copy') { try { await navigator.clipboard.writeText(b.dataset.v); toast('Copied.'); } catch (x) { toast('Copy failed.', true); } }
  else if (a === 'enroll') enroll();
  else if (a === 'hist-open') openHist();
  else if (a === 'hist-close') closeHist();
  else if (a === 'hist-prev') { H.page = Math.max(1, H.page - 1); histLoad(); }
  else if (a === 'hist-next') { H.page += 1; histLoad(); }
  else if (a === 'hist-retry') histLoad();
  else if (a === 'hist-clear') { H.status = ''; H.q = ''; H.from = ''; H.to = ''; H.page = 1; redrawFeed(); histLoad(); }
  else if (a === 'dlg-no') closeDlg('no');
  else if (a === 'dlg-yes') closeDlg('yes');
  else if (a === 'dlg-enroll') doEnroll();
});
document.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.closest('#dlg input')) doEnroll(); });

document.addEventListener('input', histFilterChanged);
document.addEventListener('change', histFilterChanged);
window.addEventListener('popstate', syncView);
window.addEventListener('hashchange', syncView);
menuEl().addEventListener('close', () => { const b = document.getElementById('burger'); b.setAttribute('aria-expanded', 'false'); });
NARROW.addEventListener('change', () => { closeMenu(); shown = curView(); if (S) render(); });
if (curView() === 'history') { H.open = true; histLoad(); }

loop();
