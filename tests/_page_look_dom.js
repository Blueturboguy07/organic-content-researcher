/* The page stand-in of _page_dom.js with what a person also does: move and rest a mouse, tap, press keys, wait.
   It reuses the parser and the elements of _page_dom.js (read from that file, which is not changed) and adds a fake
   clock, matchMedia for touch and reduced motion, and pointer events in the order a browser sends them.
   One process serves many jobs: one JSON job on each input line, one JSON answer on each output line.
   Job: {html, url, now, touch, reducedMotion, hash, server, clipboard, steps}. With server, fetch really asks that server.
   clipboard 'refused' makes every write fail. */
'use strict';
const fs = require('fs');
const path = require('path');
const readline = require('readline');

const source = fs.readFileSync(path.join(__dirname, '_page_dom.js'), 'utf8');
const base = source.slice(0, source.indexOf("let input = ''"));
if (!base.includes('function parse(')) throw new Error('_page_dom.js changed: the parser was not found');
const { Doc, El, Text, parse } = new Function('require', base + '\nreturn { Doc, El, Text, parse };')(require);
const vm = require('vm');

const define = (name, get, set) => Object.defineProperty(El.prototype, name, { get, set, configurable: true });
for (const [name, attr] of [['title', 'title'], ['allow', 'allow'], ['referrerPolicy', 'referrerpolicy'], ['name', 'name'], ['type', 'type']])
  define(name, function () { return this.attrs.get(attr) || ''; }, function (v) { this.attrs.set(attr, String(v)); });
define('className', function () { return this.attrs.get('class') || ''; }, function (v) { this.attrs.set('class', String(v)); });
define('checked', function () { return this.attrs.has('checked'); }, function (on) { on ? this.attrs.set('checked', '') : this.attrs.delete('checked'); });
define('open', function () { return this.attrs.has('open'); }, function (on) { on ? this.attrs.set('open', '') : this.attrs.delete('open'); });
define('parentNode', function () { return this.parent; });
define('isConnected', function () { let e = this; while (e.parent) e = e.parent; return e === this.doc; });
define('children', function () { return this.kids.filter(k => k.attrs); });
define('firstElementChild', function () { return this.children[0] || null; });
define('lastElementChild', function () { return this.children[this.children.length - 1] || null; });
define('nextElementSibling', function () { const s = this.parent ? this.parent.children : []; return s[s.indexOf(this) + 1] || null; });
define('previousElementSibling', function () { const s = this.parent ? this.parent.children : []; return s[s.indexOf(this) - 1] || null; });
define('style', function () { return this._style || (this._style = { setProperty(k, v) { this[k] = v; }, removeProperty(k) { delete this[k]; } }); });
define('contentWindow', function () { const e = this; return this.tag === 'iframe' ? { postMessage: m => { (e._posted = e._posted || []).push(typeof m === 'string' ? m : JSON.stringify(m)); } } : undefined; });

const adopt = (parent, n) => { const node = typeof n === 'string' ? new Text(n) : n; if (node.parent) node.parent.kids = node.parent.kids.filter(k => k !== node); node.parent = parent; return node; };
Object.assign(El.prototype, {
  appendChild(n) { const x = adopt(this, n); this.kids.push(x); return x; },
  append(...n) { n.forEach(x => this.appendChild(x)); },
  prepend(...n) { this.kids.unshift(...n.map(x => adopt(this, x))); },
  insertBefore(n, ref) { const x = adopt(this, n), i = ref ? this.kids.indexOf(ref) : -1; this.kids.splice(i < 0 ? this.kids.length : i, 0, x); return x; },
  removeChild(n) { this.kids = this.kids.filter(k => k !== n); n.parent = null; return n; },
  replaceChildren(...n) { this.replace([]); this.append(...n); },
  replaceWith(...n) { const p = this.parent; if (!p) return; let i = p.kids.indexOf(this); const xs = n.map(x => adopt(p, x)); p.kids.splice(i, 1, ...xs); this.parent = null; },
  after(...n) { const p = this.parent, i = p.kids.indexOf(this); p.kids.splice(i + 1, 0, ...n.map(x => adopt(p, x))); },
  before(...n) { const p = this.parent, i = p.kids.indexOf(this); p.kids.splice(i, 0, ...n.map(x => adopt(p, x))); },
  insertAdjacentHTML(where, html) {
    const nodes = parse(String(html), this.doc, this.tag);
    if (where === 'beforeend') nodes.forEach(n => this.appendChild(n)); else if (where === 'afterbegin') this.prepend(...nodes);
    else if (where === 'beforebegin') this.before(...nodes); else this.after(...nodes);
  },
  hasAttribute(n) { return this.attrs.has(n); },
  toggleAttribute(n, on) { const want = on === undefined ? !this.attrs.has(n) : !!on; want ? this.attrs.set(n, '') : this.attrs.delete(n); return want; },
  getBoundingClientRect() { return { x: 0, y: 0, top: 0, left: 0, right: 200, bottom: 300, width: 200, height: 300 }; },
  addEventListener(type, fn, opts) { const l = (this._on = this._on || {}); (l[type] = l[type] || []).push({ fn, capture: opts === true || !!(opts && opts.capture) }); },
  removeEventListener(type, fn) { if (this._on && this._on[type]) this._on[type] = this._on[type].filter(x => x.fn !== fn); },
});
for (const n of ['offsetWidth', 'clientWidth']) define(n, () => 200, () => {});
for (const n of ['offsetHeight', 'clientHeight']) define(n, () => 300, () => {});
Doc.prototype.addEventListener = El.prototype.addEventListener;
/* The old way to copy: put text in a field, select it, run "copy". */
El.prototype.select = function () { this.doc._selected = this; };
El.prototype.setSelectionRange = function () { this.doc._selected = this; };
Doc.prototype.execCommand = function (c) {
  const s = this._selected;
  if (c !== 'copy' || !this._clips || this._refuse) return false;
  this._clips.push(s ? String(s.value ?? s.textContent) : ''); return true;
};
Doc.prototype.createElement = function (tag) { return new El(String(tag).toLowerCase(), this); };
Doc.prototype.createTextNode = function (s) { return new Text(String(s)); };

function media(q, env) {
  const feature = f => {
    const [k, v] = f.split(':').map(s => s && s.trim());
    if (k === 'prefers-reduced-motion') return v === 'no-preference' ? !env.reducedMotion : !!env.reducedMotion;
    if (k === 'hover' || k === 'any-hover') return v === 'none' ? env.touch : !env.touch;
    if (k === 'pointer' || k === 'any-pointer') return v === 'coarse' ? env.touch : v === 'fine' ? !env.touch : true;
    return false;
  };
  return String(q).split(',').some(one => {
    const neg = /^\s*not\s/.test(one), all = [...one.matchAll(/\(([^)]*)\)/g)].map(m => feature(m[1]));
    return neg !== (all.length > 0 && all.every(Boolean));
  });
}

/* One event, as a browser sends it: capture from the document down, then from the target up. */
function fire(page, type, target, extra = {}, bubbles = true) {
  let prevented = false, stopped = false;
  const ev = { type, target, bubbles, defaultPrevented: false, preventDefault() { prevented = true; this.defaultPrevented = true; }, stopPropagation() { stopped = true; }, stopImmediatePropagation() { stopped = true; }, composedPath: () => chain, ...extra };
  const chain = [];
  for (let e = target; e; e = e.parent) if (e.attrs && e.tag !== '#root') chain.push(e);
  if (chain[chain.length - 1] !== page.doc) chain.push(page.doc);
  chain.push(page.winNode);
  const call = (node, capture) => {
    ev.currentTarget = node === page.winNode ? page.box : node;
    for (const l of ((node._on || {})[type] || []).slice()) if (l.capture === capture) l.fn.call(ev.currentTarget, ev);
    if (!capture && typeof node['on' + type] === 'function') node['on' + type].call(node, ev);
  };
  for (let i = chain.length - 1; i >= 0 && !stopped; i--) call(chain[i], true);
  for (let i = 0; i < chain.length && !stopped; i++) { if (i && !bubbles) break; call(chain[i], false); }
  return prevented;
}

/* The pointer moves to `to` (null: out of the window). */
function move(page, to, pointerType = 'mouse') {
  const from = page.under;
  if (from === to) { if (to) { fire(page, 'pointermove', to, { pointerType }); fire(page, 'mousemove', to); } return; }
  page.under = to;
  const up = e => { const out = []; for (; e && e.attrs && e.tag !== '#root' && e !== page.doc; e = e.parent) out.push(e); return out; };
  const a = up(from), b = up(to);
  if (from) {
    fire(page, 'pointerout', from, { relatedTarget: to, pointerType });
    a.filter(e => !b.includes(e)).forEach(e => fire(page, 'pointerleave', e, { relatedTarget: to, pointerType }, false));
    if (pointerType === 'mouse') { fire(page, 'mouseout', from, { relatedTarget: to }); a.filter(e => !b.includes(e)).forEach(e => fire(page, 'mouseleave', e, { relatedTarget: to }, false)); }
  }
  if (to) {
    fire(page, 'pointerover', to, { relatedTarget: from, pointerType });
    b.filter(e => !a.includes(e)).reverse().forEach(e => fire(page, 'pointerenter', e, { relatedTarget: from, pointerType }, false));
    if (pointerType === 'mouse') { fire(page, 'mouseover', to, { relatedTarget: from }); b.filter(e => !a.includes(e)).reverse().forEach(e => fire(page, 'mouseenter', e, { relatedTarget: from }, false)); }
    fire(page, 'pointermove', to, { pointerType });
    if (pointerType === 'mouse') fire(page, 'mousemove', to);
  }
}

const deepest = e => [...e.walk()].find(x => x.tag === 'img') || e;
function activate(page, e) {
  if (e.disabled) return;
  if (fire(page, 'click', e)) return;
  const b = e.closest('button,input');
  if (b && b.tag === 'button' && b.getAttribute('type') === 'submit' && b.closest('form')) fire(page, 'submit', b.closest('form'));
  if (e.closest('summary')) { const d = e.closest('details'); if (d) d.open = !d.open; }
}
function press(page, e) {
  const t = e.closest('a,button,input,select,summary') || e;
  const touch = page.env.touch, inner = deepest(e);
  if (touch) {
    move(page, inner, 'touch'); fire(page, 'pointerdown', inner, { pointerType: 'touch' }); fire(page, 'touchstart', inner, { touches: [{}] });
    fire(page, 'pointerup', inner, { pointerType: 'touch' }); move(page, null, 'touch'); fire(page, 'touchend', inner, { touches: [] });
    fire(page, 'mouseover', inner, { relatedTarget: null }); fire(page, 'mousedown', inner); t.focus(); fire(page, 'mouseup', inner);
  } else {
    move(page, inner); fire(page, 'pointerdown', inner, { pointerType: 'mouse' }); fire(page, 'mousedown', inner); t.focus();
    fire(page, 'pointerup', inner, { pointerType: 'mouse' }); fire(page, 'mouseup', inner);
  }
  activate(page, t);
}

function choose(page, el, value) {
  el.focus();
  if (el.tag === 'input' ? el.checked : el.value === value) { if (el.tag === 'input') fire(page, 'click', el); return; }  // no change, no event
  if (el.tag === 'input') {
    page.doc.querySelectorAll('[data-key="' + el.dataset.key + '"]').forEach(x => { x.checked = false; });
    el.checked = true;
    fire(page, 'click', el);
  } else {
    el.value = value;
    if (el.value !== value) throw new Error('no such choice: ' + value);
  }
  fire(page, 'input', el); fire(page, 'change', el);
}

const clean = s => s.replace(/\s+/g, ' ').trim();
/* What a person with eyes sees: no script, nothing hidden, nothing for screen readers only, no closed details. */
const seen = n => !n.attrs ? n.data : ['script', 'style'].includes(n.tag) || n.hidden || n.classList.contains('sr') ? ''
  : (n.tag === 'details' && !n.open ? n.children.filter(k => k.tag === 'summary') : n.kids).map(seen).join(' ');
const text = n => clean(seen(n));

const sig = e => {
  if (!e || !e.dataset) return null;
  const card = e.closest('[data-format]:not([data-act])') || e.closest('[data-style]:not([data-act])');
  return { tag: e.tag, act: e.dataset.act ?? null, id: e.dataset.id ?? null, key: e.dataset.key ?? null, value: e.tag === 'input' ? e.attrs.get('value') ?? null : null,
    source: e.dataset.source ?? null, card: card ? card.getAttribute('data-format') ?? card.getAttribute('data-style') : null, drawer: !!e.closest('#drawer') };
};

const players = page => page.doc.querySelectorAll('iframe,video,embed,object').filter(e => (e.getAttribute('src') || e.getAttribute('data') || '') && !/^about:/.test(e.getAttribute('src') || '') && !e.closest('[hidden]'))
  .map(e => ({ tag: e.tag, src: e.getAttribute('src') || e.getAttribute('data'), drawer: !!e.closest('#drawer'), muted: e.attrs.has('muted') || e.muted === true, posted: e._posted || [] }));

function look(page) {
  const d = page.doc, results = d.getElementById('results'), drawer = d.getElementById('drawer');
  const flow = [...drawer.walk()];
  return {
    players: players(page), focus: sig(d._active && d.contains(d._active) ? d._active : null),
    drawer: { open: drawer.classList.contains('open'), text: clean(drawer.textContent), source: flow.findIndex(e => e.tag === 'a' && e.dataset.source != null), frame: flow.findIndex(e => e.tag === 'iframe'), videos: drawer.querySelectorAll('[data-act="video"]').map(e => e.dataset.id) },
    cards: results.querySelectorAll('[data-format]:not([data-act])').map(e => ({ id: e.getAttribute('data-format'), text: text(e), all: clean(e.textContent), lists: e.querySelectorAll('ol').map(l => l.children.map(text)),
      controls: e.querySelectorAll('[data-act="format"]').map(c => c.dataset.id) })),
    clips: page.clips.slice(), pressed: d.querySelectorAll('[data-act="footage"][aria-pressed="true"]').map(e => e.dataset.id),
    copies: d.querySelectorAll('[data-act="copy"]').map(e => ({ id: e.dataset.id ?? null, label: text(e), name: e.getAttribute('aria-label'), title: e.getAttribute('title'), card: (e.closest('[data-style]:not([data-act])') || e.closest('[data-format]:not([data-act])'))?.getAttribute('data-style') ?? null, drawer: !!e.closest('#drawer') })),
    resets: d.querySelectorAll('[data-act="reset"]').filter(e => !e.closest('[hidden]')).length, empties: results.querySelectorAll('.empty').length,
    cardCount: results.querySelectorAll('article').length, styles: results.querySelectorAll('[data-style]:not([data-act])').map(e => ({ id: e.getAttribute('data-style'), text: text(e), steps: e.querySelectorAll('ol').flatMap(l => l.children.map(text)) })),
    filters: { radios: d.querySelectorAll('input[data-key]').filter(e => e.checked).map(e => [e.dataset.key, e.getAttribute('value')]), selects: Object.fromEntries(d.querySelectorAll('select[data-key]').map(e => [e.dataset.key, e.value])),
      topics: d.querySelectorAll('[data-act="topic"][aria-pressed="true"]').map(e => e.dataset.id), days: d.querySelectorAll('[data-act="days"][aria-pressed="true"]').map(e => e.dataset.id) },
    asked: page.asked.slice(),
    ask: Object.fromEntries(['q-about', 'q-sec', 'q-talk'].map(id => [id, d.getElementById(id)?.value ?? null])),
    styleVideos: Object.fromEntries(results.querySelectorAll('[data-style]:not([data-act])').map(e => [e.getAttribute('data-style'), e.querySelectorAll('[data-act="video"]').map(v => v.dataset.id)])),
    scrolled: d.scrolledTo?.getAttribute?.('data-style') ?? null,
    styleMarks: Object.fromEntries(results.querySelectorAll('[data-style]:not([data-act])').map(e => [e.getAttribute('data-style'), [...e.attrs].filter(([k]) => k !== 'data-style' && k !== 'tabindex').map(([k, v]) => k + '=' + v).sort().join(' ')])), left: !!page.left,
    emptyResets: results.querySelectorAll('.empty [data-act="reset"]').length,
    drawerSource: drawer.querySelectorAll('a[data-source]').map(e => e.getAttribute('href')),
    drawerButtons: drawer.querySelectorAll('[data-act="video"], [data-act="format"]').map(e => [e.dataset.act, e.dataset.id]),
    covers: results.querySelectorAll('[data-act="video"]').map(e => ({ id: e.dataset.id })),
    drawerText: text(drawer), results: text(results), looseControls: results.querySelectorAll('[data-act="format"]').filter(c => !c.closest('[data-format]:not([data-act])')).length,
    videos: results.querySelectorAll('[data-act="video"]').map(e => e.dataset.id),
    radios: d.querySelectorAll('input[data-key="plat"]').map(e => ({ type: e.getAttribute('type'), value: e.getAttribute('value'), on: e.checked, name: e.getAttribute('name') })),
    platControls: d.querySelectorAll('[data-key="plat"]').length,
    topics: d.querySelectorAll('[data-act="topic"]').map(e => e.dataset.id),
    options: Object.fromEntries(d.querySelectorAll('select[data-key]').map(s => [s.dataset.key, s.querySelectorAll('option').map(o => o.value)])),
    hrefs: d.querySelectorAll('a').map(a => a.getAttribute('href')), tags: [...d.walk()].map(e => e.tag), parseErrors: d.parseErrors.slice(), alerts: page.alerts.slice(),
  };
}

const pick = (page, s) => {
  const found = page.doc.querySelectorAll(s.sel || '[data-act="' + s.act + '"]').filter(e => s.id === undefined || e.dataset.id === String(s.id));
  const e = found[s.nth || 0];
  if (!e) throw new Error('nothing to use for step ' + JSON.stringify(s));
  return e;
};

let pending = 0;  // requests to the real server that have no answer yet
async function settle() {
  for (let i = 0; i < 3; i++) await new Promise(r => setImmediate(r));
  for (let n = 0; pending && n < 3000; n++) await new Promise(r => setTimeout(r, 5));
  for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
}
async function advance(page, ms) {
  const until = page.clock + ms;
  for (let n = 0; n < 5000; n++) {
    const due = page.timers.filter(t => t.at <= until).sort((a, b) => a.at - b.at || a.n - b.n)[0];
    if (!due) break;
    page.timers = page.timers.filter(t => t !== due);
    page.clock = Math.max(page.clock, due.at); page.box.__now = page.start + page.clock;
    due.fn(...due.args);
    if (due.every) page.timers.push({ ...due, at: page.clock + due.every });
    await settle();
  }
  page.clock = until; page.box.__now = page.start + until;
}

const OPENERS = '#results [data-act="video"], #results [data-act="format"]';
const FILTERS = '[data-act="days"], [data-act="topic"], [data-key]';
function close(page, how) {
  const drawer = page.doc.getElementById('drawer');
  if (how === 'escape') fire(page, 'keydown', page.doc.activeElement, { key: 'Escape' });
  else press(page, how === 'backdrop' ? page.doc.getElementById('backdrop') : drawer.querySelector('[data-act="close"]'));
}
/* Use one control, chosen by a number, and say which one it was and whether it is still there afterwards. */
async function use(page, s) {
  const d = page.doc;
  if (s.kind === 'view') { const all = d.querySelectorAll('[data-act="view"]'); press(page, all[s.n % all.length]); await settle(); return { kind: 'view' }; }
  const all = d.querySelectorAll(s.kind === 'panel' ? OPENERS : FILTERS);
  if (!all.length) return { kind: 'none' };
  const e = all[s.n % all.length], same = x => JSON.stringify(sig(x)) === JSON.stringify(sig(e));
  const used = sig(e), nth = all.filter(same).indexOf(e);
  if (e.tag === 'select') { const values = e.querySelectorAll('option').map(o => o.value); choose(page, e, values[s.m % values.length]); }
  else if (e.tag === 'input') choose(page, e);
  else if (s.keyboard) { e.focus(); if (!fire(page, 'keydown', e, { key: 'Enter' })) activate(page, e); }
  else press(page, e);
  await settle();
  let opened = null;
  if (s.kind === 'panel') {
    opened = d.getElementById('drawer').classList.contains('open');
    await advance(page, 700);
    close(page, s.how);
    await settle();
  }
  await advance(page, 700);
  const still = d.querySelectorAll(s.kind === 'panel' ? OPENERS : FILTERS).filter(same);
  const active = d._active && d.contains(d._active) ? d._active : null;
  return { kind: s.kind, used, opened, exists: still.length > 0, focused: !!active && still.length > 0 && (still[nth] ? active === still[nth] : still.includes(active)), focus: sig(active),
    open: d.getElementById('drawer').classList.contains('open') };
}

/* The history of one tab: entries with a state and a hash. Back and forward arrive later as popstate, as in a browser.
   Going back from the first entry leaves the page. */
function browserHistory(page, location) {
  const entries = [{ state: null, hash: location.hash }];
  let at = 0;
  const hashOf = u => u === undefined || u === null || u === '' ? location.hash : String(u).includes('#') ? String(u).slice(String(u).indexOf('#')) : '';
  const go = n => {
    pending++;
    setImmediate(() => {
      pending--;
      if (!n || page.left) return;
      if (at + n < 0) { page.left = true; return; }
      if (at + n >= entries.length) return;
      at += n;
      const was = location.hash;
      location.hash = entries[at].hash;
      const tell = type => {
        const ev = { type, state: entries[at].state, preventDefault() {}, stopPropagation() {} };
        for (const l of ((page.winNode._on || {})[type] || []).slice()) l.fn.call(page.box, ev);
        if (typeof page.box['on' + type] === 'function') page.box['on' + type](ev);
      };
      tell('popstate');
      if (was !== location.hash) tell('hashchange');
    });
  };
  return {
    get state() { return entries[at].state; }, get length() { return entries.length; },
    pushState(state, _, u) { const hash = hashOf(u); entries.splice(at + 1); entries.push({ state, hash }); at++; location.hash = hash; },
    replaceState(state, _, u) { const hash = hashOf(u); entries[at] = { state, hash }; location.hash = hash; },
    back: () => go(-1), forward: () => go(1), go,
  };
}

/* A press that follows typing, in the order of a browser: the old field loses the focus at mousedown, so its change
   comes then, the button stays down a moment, and a control that was taken away meanwhile gets no click. */
async function tap(page, s) {
  await advance(page, 700);  // a person takes a moment: what the last press left to do is done
  const e = pick(page, s), t = e.closest('a,button,input,select,summary') || e, inner = deepest(e);
  move(page, inner); fire(page, 'pointerdown', inner, { pointerType: 'mouse' }); fire(page, 'mousedown', inner);
  const old = page.dirty;
  if (old && old !== t) { page.dirty = null; fire(page, 'change', old); fire(page, 'blur', old, {}, false); fire(page, 'focusout', old); }
  t.focus();
  await settle(); await advance(page, 150);
  if (!page.doc.contains(t)) return { clicked: false };
  fire(page, 'pointerup', inner, { pointerType: 'mouse' }); fire(page, 'mouseup', inner);
  activate(page, t);
  return { clicked: true };
}

async function open(job) {
  const doc = new Doc();
  doc.replace(parse(job.html, doc));
  const url = new URL(job.url || 'file:///tmp/niche-research.html');
  const clips = [], asked = [], refuse = job.clipboard === 'refused';
  doc._clips = clips; doc._refuse = refuse;
  const write = async t => { if (refuse) throw new Error('NotAllowedError'); clips.push(String(await t)); };
  const ask = async u => {
    if (!job.server) throw new TypeError('Failed to fetch');
    const to = new URL(String(u), url);
    asked.push(to.pathname + to.search);
    pending++;
    try {
      const r = await fetch(job.server + to.pathname + to.search), body = await r.text();
      return { ok: r.ok, status: r.status, headers: r.headers, text: async () => body, json: async () => JSON.parse(body) };
    } finally { pending--; }
  };
  const page = { doc, clips, asked, alerts: [], timers: [], clock: 0, n: 0, start: job.now * 1000, under: null, env: { touch: !!job.touch, reducedMotion: !!job.reducedMotion }, winNode: { _on: {} } };
  const location = { protocol: url.protocol, host: url.host, hostname: url.hostname, origin: url.origin, port: url.port, pathname: url.pathname, search: url.search, href: url.href, hash: job.hash || '' };
  const later = (every) => (fn, ms, ...args) => { const n = ++page.n; if (typeof fn === 'function') page.timers.push({ n, fn, args, at: page.clock + Math.max(0, Number(ms) || 0), every: every ? Math.max(1, Number(ms) || 1) : 0 }); return n; };
  const drop = n => { page.timers = page.timers.filter(t => t.n !== n); };
  const store = new Map();
  const box = {
    document: doc, location, console, URL, URLSearchParams,
    setTimeout: later(false), clearTimeout: drop, setInterval: later(true), clearInterval: drop,
    requestAnimationFrame: fn => later(false)(() => fn(page.clock), 16), cancelAnimationFrame: drop, requestIdleCallback: fn => later(false)(fn, 1), queueMicrotask,
    fetch: ask, AbortController, AbortSignal,
    ClipboardItem: class { constructor(parts) { this.parts = parts; } },
    history: browserHistory(page, location),
    localStorage: { getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => { store.set(k, String(v)); }, removeItem: k => { store.delete(k); } },
    matchMedia: q => ({ media: q, matches: media(q, page.env), addEventListener() {}, removeEventListener() {}, addListener() {} }),
    navigator: { maxTouchPoints: page.env.touch ? 5 : 0, userAgent: 'stand-in', clipboard: { writeText: write,
      write: async items => { for (const it of items) for (const [type, v] of Object.entries(it.parts)) { const x = await v; await write(typeof x === 'string' ? x : await x.text()); if (type !== 'text/plain') clips.push('[type ' + type + ']'); } } } },
    innerWidth: page.env.touch ? 390 : 1280, innerHeight: page.env.touch ? 844 : 800, scrollY: 0,
    scrollTo: () => {}, alert: x => page.alerts.push(String(x)), CSS: { escape: s => String(s).replace(/[^\w-]|^\d/g, c => '\\' + c.codePointAt(0).toString(16) + ' ') },
    addEventListener: (t, fn, o) => El.prototype.addEventListener.call(page.winNode, t, fn, o), removeEventListener: () => {}, __now: page.start,
  };
  if (page.env.touch) box.ontouchstart = null;
  box.window = box.self = box;
  vm.createContext(box);
  vm.runInContext('Date = class extends Date { constructor(...a) { a.length ? super(...a) : super(__now); } static now() { return __now; } }; var performance = { now: () => __now };', box);
  page.box = box;
  for (const s of doc.querySelectorAll('script')) if (!s.attrs.has('src') && (s.getAttribute('type') || 'text/javascript').includes('javascript')) vm.runInContext(s.textContent, box, { filename: 'page-script.js', timeout: 5000 });
  return page;
}

const DO = {
  look: p => look(p),
  use: (p, s) => use(p, s),
  click: (p, s) => { press(p, pick(p, s)); },
  /* One more panel from inside the panel: the nth video or format control in it, if there is one. */
  deeper: (p, s) => {
    const all = p.doc.getElementById('drawer').querySelectorAll('[data-act="video"], [data-act="format"]');
    if (!all.length) return { clicked: false };
    press(p, all[s.n % all.length]); return { clicked: true };
  },
  choose: (p, s) => {
    const all = p.doc.querySelectorAll('[data-key="' + s.key + '"]');
    if (s.optional && (!all.length || (all[0].tag === 'input' ? !all.some(x => x.getAttribute('value') === s.value) : !all[0].querySelectorAll('option').some(o => o.value === s.value)))) return;
    const e = all.length && all[0].tag === 'input' ? all.find(x => x.getAttribute('value') === s.value) : all[0];
    if (!e) throw new Error('no such choice: ' + s.key + '=' + s.value);
    choose(p, e, s.value);
  },
  close: (p, s) => close(p, s.how || 'button'),
  key: (p, s) => {
    const e = p.doc.activeElement;
    if (!fire(p, 'keydown', e, { key: s.key, shiftKey: !!s.shift }) && (s.key === 'Enter' || s.key === ' ') && ['button', 'a'].includes(e.tag)) activate(p, e);
  },
  /* The mouse goes onto a cover (onto an inner part of it: part counts through its descendants). */
  hover: (p, s) => {
    const all = p.doc.querySelectorAll(s.sel || '[data-act="video"]').filter(e => s.id === undefined || e.dataset.id === String(s.id));
    const e = all[(s.nth || 0) % Math.max(1, all.length)];
    if (!e) throw new Error('no cover for ' + JSON.stringify(s));
    const parts = [e, ...e.walk()];
    move(p, s.part === undefined ? deepest(e) : parts[s.part % parts.length]);
  },
  leave: (p, s) => move(p, s.to === 'window' ? null : s.to === 'backdrop' ? p.doc.getElementById('backdrop') : p.doc.getElementById('page-title')),
  /* A finger stays on a cover: a long press, with no click. */
  hold: (p, s) => {
    const e = deepest(pick(p, s));
    move(p, e, 'touch'); fire(p, 'pointerdown', e, { pointerType: 'touch' }); fire(p, 'touchstart', e, { touches: [{}] });
  },
  wait: (p, s) => advance(p, s.ms),
  /* Type into a field: it gets the focus, the new value, then the events a browser sends. */
  fill: (p, s) => { const e = p.doc.getElementById(s.field); if (!e) throw new Error('no field ' + s.field); e.focus(); e.value = s.value; fire(p, 'input', e); fire(p, 'change', e); },
  submit: p => press(p, p.doc.getElementById('ask').querySelector('button[type="submit"]')),
  enter: (p, s) => { const e = p.doc.getElementById(s.field); e.focus(); if (!fire(p, 'keydown', e, { key: 'Enter' })) fire(p, 'submit', e.closest('form')); },
  hash: (p, s) => { p.box.location.hash = s.value; fire(p, 'hashchange', p.doc); },
  /* Type into a field and stay in it: no change event until the field is left. */
  type: (p, s) => { const e = p.doc.getElementById(s.field); if (!e) throw new Error('no field ' + s.field); e.focus(); e.value = s.value; p.dirty = e; fire(p, 'input', e); },
  tap: (p, s) => tap(p, s),
  /* The Back button of the browser. */
  browserBack: async p => { p.box.history.back(); await settle(); await advance(p, 700); },
};

async function run(job) {
  try {
    const page = await open(job), out = [];
    await settle();
    for (const step of job.steps) {
      if (step.optional && step.do === 'click' && !page.doc.querySelectorAll(step.sel || '[data-act="' + step.act + '"]').some(e => step.id === undefined || e.dataset.id === String(step.id))) continue;
      const r = await DO[step.do](page, step);
      await settle();
      if (step.do === 'look' || step.do === 'use' || step.do === 'deeper' || step.do === 'tap') out.push(r);
    }
    return { ok: true, out };
  } catch (e) { return { ok: false, error: String(e && e.stack || e) }; }
}

let chain = Promise.resolve();
readline.createInterface({ input: process.stdin, crlfDelay: Infinity }).on('line', line => {
  chain = chain.then(async () => { process.stdout.write(JSON.stringify(await run(JSON.parse(line))) + '\n'); });
});
