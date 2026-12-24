/* A small browser stand-in for the research page. It parses the HTML the way a browser does (script and style end at
   their first closing tag, entities are decoded once), runs the page's own script, and performs real user steps on it.
   Input (stdin): {"jobs": [{html, now, url, hash, server, answers, steps}]}. A step with hurry does not wait for the network. Output (stdout): one result for each job. */
'use strict';
const vm = require('vm');

const VOID = new Set('area base br col embed hr img input link meta source track wbr'.split(' '));
const NAMED = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: '\u00a0' };
const decode = s => s.replace(/&(?:#x([0-9a-f]+)|#(\d+)|([a-z]+));/gi, (all, hex, dec, name) => hex ? String.fromCodePoint(parseInt(hex, 16))
  : dec ? String.fromCodePoint(Number(dec)) : name in NAMED ? NAMED[name] : all);
const escText = s => s.replace(/[&<>\u00a0]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '\u00a0': '&nbsp;' }[c]));
const escAttr = s => s.replace(/[&"<>\u00a0]/g, c => ({ '&': '&amp;', '"': '&quot;', '<': '&lt;', '>': '&gt;', '\u00a0': '&nbsp;' }[c]));

class Text { constructor(data) { this.data = data; this.parent = null; } get textContent() { return this.data; } }

/* Selectors: a list of compound selectors with descendant parts. Tag, #id, .class, [a], [a="b"], :disabled, :not(...). */
const cssString = s => s.replace(/\\([0-9a-f]{1,6})\s?|\\(.)/gi, (_, hex, ch) => hex ? String.fromCodePoint(parseInt(hex, 16)) : ch);
function compound(src) {
  const tests = [];
  let i = 0;
  while (i < src.length) {
    const rest = src.slice(i);
    let m;
    if ((m = /^[a-z][a-z0-9]*|^\*/i.exec(rest))) { const t = m[0].toLowerCase(); tests.push(e => t === '*' || e.tag === t); }
    else if ((m = /^#([\w-]+)/.exec(rest))) { const id = m[1]; tests.push(e => e.attrs.get('id') === id); }
    else if ((m = /^\.([\w-]+)/.exec(rest))) { const c = m[1]; tests.push(e => e.classList.contains(c)); }
    else if ((m = /^\[([\w-]+)(?:=(?:"((?:[^"\\]|\\[^])*)"|'((?:[^'\\]|\\[^])*)'|([\w-]+)))?\]/.exec(rest))) {
      const name = m[1], raw = m[2] ?? m[3] ?? m[4];
      const want = raw == null ? null : cssString(raw);
      tests.push(e => e.attrs.has(name) && (want == null || e.attrs.get(name) === want));
    }
    else if ((m = /^:disabled/.exec(rest))) tests.push(e => e.disabled);
    else if ((m = /^:not\(([^()]*(?:\([^()]*\))?[^()]*)\)/.exec(rest))) { const inner = compound(m[1]); tests.push(e => !inner(e)); }
    else throw new Error('selector not supported by the stand-in: ' + src);
    i += m[0].length;
  }
  return e => tests.every(t => t(e));
}
/* Split on a separator outside brackets, quotes and parentheses. */
function split(src, isSep) {
  const out = [''];
  let depth = 0, quote = '';
  for (let i = 0; i < src.length; i++) {
    const c = src[i];
    if (c === '\\') { out[out.length - 1] += c + (src[++i] ?? ''); continue; }
    if (quote) { if (c === quote) quote = ''; } else if (c === '"' || c === "'") quote = c;
    else if (c === '[' || c === '(') depth++; else if (c === ']' || c === ')') depth--;
    else if (!depth && isSep(c)) { out.push(''); continue; }
    out[out.length - 1] += c;
  }
  return out.map(s => s.trim()).filter(Boolean);
}
function matcher(sel) {
  const list = split(sel, c => c === ',').map(one => split(one, c => /\s/.test(c)).map(compound));
  return e => list.some(parts => {
    if (!parts[parts.length - 1](e)) return false;
    let i = parts.length - 2, up = e.parent;
    while (i >= 0 && up) { if (up.attrs && parts[i](up)) i--; up = up.parent; }
    return i < 0;
  });
}

class El {
  constructor(tag, doc) { this.tag = tag; this.doc = doc; this.attrs = new Map(); this.kids = []; this.parent = null; this.scrollTop = 0; this._value = null; }
  get tagName() { return this.tag.toUpperCase(); }
  get id() { return this.attrs.get('id') || ''; }
  get parentElement() { return this.parent && this.parent.attrs ? this.parent : null; }
  get disabled() { return this.attrs.has('disabled'); }
  get hidden() { return this.attrs.has('hidden'); } set hidden(on) { on ? this.attrs.set('hidden', '') : this.attrs.delete('hidden'); }
  get src() { return this.attrs.get('src') || ''; } set src(v) { this.attrs.set('src', String(v)); }
  get href() { return this.attrs.get('href') || ''; }
  get className() { return this.attrs.get('class') || ''; }
  getAttribute(n) { return this.attrs.has(n) ? this.attrs.get(n) : null; }
  setAttribute(n, v) { this.attrs.set(n, String(v)); }
  removeAttribute(n) { this.attrs.delete(n); }
  get classList() {
    const e = this, get = () => new Set((e.attrs.get('class') || '').split(/\s+/).filter(Boolean)), put = s => e.attrs.set('class', [...s].join(' '));
    return { contains: c => get().has(c), add: (...c) => { const s = get(); c.forEach(x => s.add(x)); put(s); }, remove: (...c) => { const s = get(); c.forEach(x => s.delete(x)); put(s); },
      toggle: (c, on) => { const s = get(), want = on === undefined ? !s.has(c) : !!on; want ? s.add(c) : s.delete(c); put(s); return want; } };
  }
  get dataset() {
    const e = this, key = k => 'data-' + String(k).replace(/[A-Z]/g, c => '-' + c.toLowerCase());
    return new Proxy({}, { get: (_, k) => typeof k === 'string' ? e.attrs.get(key(k)) : undefined, set: (_, k, v) => { e.attrs.set(key(k), String(v)); return true; }, has: (_, k) => e.attrs.has(key(k)) });
  }
  get textContent() { return this.kids.map(k => k.textContent).join(''); }
  set textContent(s) { this.replace(s === '' ? [] : [new Text(String(s))]); }
  get innerHTML() { return this.kids.map(serialize).join(''); }
  set innerHTML(s) { this.replace(parse(String(s), this.doc, this.tag)); }
  get outerHTML() { return serialize(this); }
  replace(kids) { this.kids.forEach(k => { k.parent = null; }); this.kids = kids; kids.forEach(k => { k.parent = this; }); }
  remove() { if (this.parent) { this.parent.kids = this.parent.kids.filter(k => k !== this); this.parent = null; } }
  *walk() { for (const k of this.kids) if (k.attrs) { yield k; yield* k.walk(); } }
  querySelectorAll(sel) { const ok = matcher(sel); return [...this.walk()].filter(ok); }
  querySelector(sel) { const ok = matcher(sel); for (const e of this.walk()) if (ok(e)) return e; return null; }
  matches(sel) { return matcher(sel)(this); }
  closest(sel) { const ok = matcher(sel); for (let e = this; e && e.attrs; e = e.parent) if (ok(e)) return e; return null; }
  contains(o) { for (let e = o; e; e = e.parent) if (e === this) return true; return false; }
  get value() {
    if (this.tag === 'select') {
      const opts = this.querySelectorAll('option'), on = this._value != null ? opts.find(o => o.value === this._value) : opts.find(o => o.attrs.has('selected')) || opts[0];
      return on ? on.value : '';
    }
    if (this.tag === 'option') return this.attrs.has('value') ? this.attrs.get('value') : this.textContent;
    return this._value != null ? this._value : this.attrs.get('value') || '';
  }
  set value(v) { this._value = String(v); }
  get focusable() {
    if (this.attrs.has('tabindex')) return true;
    if (this.tag === 'a') return this.attrs.has('href');
    return ['button', 'input', 'select', 'textarea'].includes(this.tag) && !this.disabled;
  }
  focus() { if (this.focusable && this.doc.contains(this)) this.doc._active = this; }
  blur() { if (this.doc._active === this) this.doc._active = null; }
  scrollIntoView() { this.doc.scrolledTo = this; }
  addEventListener() { throw new Error('the stand-in only supports listeners on document and window'); }
}

function serialize(n) {
  if (!n.attrs) return n.parent && ['script', 'style'].includes(n.parent.tag) ? n.data : escText(n.data);
  const open = '<' + n.tag + [...n.attrs].map(([k, v]) => ' ' + k + '="' + escAttr(v) + '"').join('') + '>';
  return VOID.has(n.tag) ? open : open + n.kids.map(serialize).join('') + '</' + n.tag + '>';
}

/* The part of the HTML tokenizer that matters here. Unclosed or stray tags are kept in doc.parseErrors. */
function parse(src, doc, inside) {
  const root = new El('#root', doc), stack = [root];
  const add = n => { const top = stack[stack.length - 1]; n.parent = top; top.kids.push(n); };
  let i = 0;
  while (i < src.length) {
    if (src.startsWith('<!--', i)) { const e = src.indexOf('-->', i + 4); i = e < 0 ? src.length : e + 3; continue; }
    if (/^<![a-z]/i.test(src.slice(i, i + 3))) { const e = src.indexOf('>', i); i = e < 0 ? src.length : e + 1; continue; }
    const close = /^<\/([a-z][^\s/>]*)[^>]*>/i.exec(src.slice(i, i + 400));
    if (close) {
      const tag = close[1].toLowerCase();
      let at = stack.length - 1;
      while (at > 0 && stack[at].tag !== tag) at--;
      if (at > 0) { if (at !== stack.length - 1) doc.parseErrors.push('unclosed before </' + tag + '>'); stack.length = at; } else doc.parseErrors.push('stray </' + tag + '>');
      i += close[0].length; continue;
    }
    if (/^<[a-z]/i.test(src.slice(i, i + 2))) {
      const name = /^[^\s/>]+/.exec(src.slice(i + 1))[0];
      const e = new El(name.toLowerCase(), doc);
      i += 1 + name.length;
      let selfClosed = false;
      for (;;) {
        while (i < src.length && /[\s/]/.test(src[i])) { selfClosed = src[i] === '/'; i++; }
        if (i >= src.length || src[i] === '>') { i++; break; }
        selfClosed = false;
        const start = i;
        i++;
        while (i < src.length && !/[\s/>=]/.test(src[i])) i++;
        const attr = src.slice(start, i).toLowerCase();
        let j = i, val = '';
        while (/\s/.test(src[j] || '')) j++;
        if (src[j] === '=') {
          j++;
          while (/\s/.test(src[j] || '')) j++;
          if (src[j] === '"' || src[j] === "'") { const end = src.indexOf(src[j], j + 1); val = src.slice(j + 1, end < 0 ? src.length : end); i = end < 0 ? src.length : end + 1; }
          else { const s = j; while (j < src.length && !/[\s>]/.test(src[j])) j++; val = src.slice(s, j); i = j; }
        }
        if (!e.attrs.has(attr)) e.attrs.set(attr, decode(val));
      }
      add(e);
      if (['script', 'style', 'title', 'textarea'].includes(e.tag)) {
        const end = new RegExp('</' + e.tag + '(?=[\\s/>])', 'i').exec(src.slice(i));
        const stop = end ? i + end.index : src.length, raw = src.slice(i, stop);
        if (raw) { const t = new Text(['script', 'style'].includes(e.tag) ? raw : decode(raw)); t.parent = e; e.kids.push(t); }
        i = end ? src.indexOf('>', stop) + 1 : src.length;
        continue;
      }
      const foreign = e.tag === 'svg' || stack.some(x => x.tag === 'svg');
      if (!VOID.has(e.tag) && !(foreign && selfClosed)) stack.push(e);
      continue;
    }
    let next = src.indexOf('<', i + 1);
    if (next < 0) next = src.length;
    add(new Text(decode(src.slice(i, next))));
    i = next;
  }
  if (stack.length > 1) doc.parseErrors.push('never closed: ' + stack.slice(1).map(e => e.tag).join(' '));
  return root.kids;
}

class Doc extends El {
  constructor() { super('#document', null); this.doc = this; this.parseErrors = []; this.listeners = {}; this._active = null; this.scrolledTo = null; }
  get documentElement() { return this.kids.find(k => k.tag === 'html'); }
  get body() { return this.querySelector('body'); }
  get activeElement() { return this._active && this.contains(this._active) ? this._active : this.body; }
  getElementById(id) { for (const e of this.walk()) if (e.attrs.get('id') === id) return e; return null; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
}

const clean = s => s.replace(/\s+/g, ' ').trim();
/* Text with a space between elements, so that two neighbours never read as one word. */
const read = n => !n.attrs ? n.data : ['script', 'style'].includes(n.tag) || n.hidden ? '' : n.kids.map(read).join(' ');
const text = n => clean(read(n));
const ids = (n, act) => n.querySelectorAll('[data-act="' + act + '"]').map(e => e.dataset.id);
/* The page as sections: each heading that is not part of a card, with the format cards that follow it. Cards before any heading have heading null. */
function sections(results) {
  const out = [{ heading: null, formats: [] }];
  for (const e of results.walk()) {
    if (e.attrs.has('data-format') && !e.attrs.has('data-act')) out[out.length - 1].formats.push(e.getAttribute('data-format'));
    else if (/^h[1-6]$/.test(e.tag) && !e.closest('[data-format]') && !e.closest('[data-style]')) out.push({ heading: text(e), formats: [] });
  }
  return out.filter(s => s.heading !== null || s.formats.length);
}
const about = e => !e ? null : { tag: e.tag, text: text(e), id: e.id, act: e.dataset.act ?? null, dataId: e.dataset.id ?? null, href: e.getAttribute('href'), source: e.dataset.source ?? null, target: e.getAttribute('target') };

function look(page, full) {
  const d = page.doc, results = d.getElementById('results'), drawer = d.getElementById('drawer'), all = [...d.walk()];
  const card = attr => results.querySelectorAll('[' + attr + ']').map(e => ({ id: e.getAttribute(attr), text: text(e), html: e.innerHTML, videos: ids(e, 'video'), chips: e.querySelectorAll('.chip').map(text),
    terms: Object.fromEntries(e.querySelectorAll('dt').map(t => [text(t), text(t.parent.querySelector('dd'))])) }));
  const count = d.querySelectorAll('.count').map(text);
  const out = {
    title: text(d.getElementById('page-title')), hash: page.location.hash, focus: about(d.activeElement),
    bar: text(d.getElementById('bar')), count, results: text(results), videos: ids(results, 'video'), formats: card('data-format'), styles: card('data-style'), sections: sections(results),
    days: d.querySelectorAll('[data-act="days"]').map(e => ({ days: e.dataset.id, on: e.getAttribute('aria-pressed') === 'true' })),
    footage: d.querySelectorAll('[data-act="footage"]').map(e => ({ id: e.dataset.id, on: e.getAttribute('aria-pressed') === 'true', text: text(e) })),
    topics: ids(d, 'topic'), views: d.querySelectorAll('[data-act="view"]').map(e => ({ id: e.dataset.id, on: e.getAttribute('aria-current') === 'true', text: text(e) })),
    ask: d.getElementById('ask') ? { about: d.getElementById('q-about').value, seconds: d.getElementById('q-sec').value, speech: d.getElementById('q-talk').value } : null,
    drawer: { open: drawer.classList.contains('open'), backdrop: d.getElementById('backdrop').classList.contains('open'), text: text(drawer), html: drawer.innerHTML, first: about([...drawer.walk()].find(e => e.focusable)),
      videos: ids(drawer, 'video'), tags: [...drawer.walk()].map(e => e.tag), classes: [...new Set([...drawer.walk()].flatMap(e => e.className.split(/\s+/)))], links: drawer.querySelectorAll('a').map(about), acts: drawer.querySelectorAll('[data-act]').map(about),
      images: drawer.querySelectorAll('img').map(e => e.src), numbered: drawer.querySelectorAll('ol').map(l => l.kids.filter(k => k.tag === 'li').map(text)), order: [...drawer.walk()].filter(e => e.tag === 'a' || e.classList.contains('d-title')).map(e => e.tag) },
    hrefs: all.filter(e => e.attrs.has('href')).map(e => e.getAttribute('href')), hidden: all.filter(e => e.hidden && e.id).map(e => e.id), theme: d.documentElement.dataset.theme, asked: page.asked.slice(), alerts: page.alerts.slice(), parseErrors: d.parseErrors.slice(),
    scrolledTo: d.scrolledTo && d.contains(d.scrolledTo) ? d.scrolledTo.dataset.style ?? null : null,
  };
  if (full) {
    out.html = d.kids.filter(k => k.attrs).map(k => k.outerHTML).join('');
    out.shape = all.map(e => e.tag + '(' + [...e.attrs.keys()].sort().join(' ') + ')');
    out.handlers = all.flatMap(e => [...e.attrs.keys()].filter(k => k.startsWith('on')));
    out.scripts = d.querySelectorAll('script').length;
  }
  return out;
}

async function open(job) {
  const doc = new Doc();
  doc.replace(parse(job.html, doc));
  const url = new URL(job.url || 'file:///tmp/niche-research.html'), now = job.now * 1000;
  const page = { doc, asked: [], alerts: [], pending: 0, win: {} };
  const location = page.location = { protocol: url.protocol, host: url.host, pathname: url.pathname, href: url.href, hash: job.hash || '' };
  const store = new Map(Object.entries(job.storage || {}));
  const fetch = async u => {
    page.asked.push(String(u)); page.pending++;
    try {
      if (job.server) {
        // the body is read while the request still counts as pending, so settle() does not look before it has arrived
        const r = await globalThis.fetch(job.server + u), body = await r.text();
        return { ok: r.ok, status: r.status, json: async () => JSON.parse(body) };
      }
      const key = Object.keys(job.answers || {}).find(k => String(u).startsWith(k));
      if (!key) throw new TypeError('Failed to fetch');
      const a = Array.isArray(job.answers[key]) ? job.answers[key][page.asked.length - 1] : job.answers[key];
      if (a.wait) await new Promise(r => setTimeout(r, a.wait));
      return { ok: a.status === 200, status: a.status, json: async () => JSON.parse(JSON.stringify(a.body)) };
    } finally { page.pending--; }
  };
  const box = {
    document: doc, location, fetch, console, URLSearchParams, setTimeout, clearTimeout, setInterval: () => 0, clearInterval: () => {},
    history: { replaceState: (_, __, h) => { if (String(h).startsWith('#')) location.hash = h; }, pushState: (_, __, h) => { if (String(h).startsWith('#')) location.hash = h; } },
    localStorage: { getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => { store.set(k, String(v)); } }, matchMedia: () => ({ matches: false, addEventListener() {} }),
    scrollTo: () => {}, alert: x => page.alerts.push(String(x)), CSS: { escape: s => String(s).replace(/[^\w-]|^\d/g, c => '\\' + c.codePointAt(0).toString(16) + ' ') },
    addEventListener: (t, fn) => { (page.win[t] = page.win[t] || []).push(fn); }, __now: now,
  };
  box.window = box.self = box;
  vm.createContext(box);
  vm.runInContext('Date = class extends Date { constructor(...a) { a.length ? super(...a) : super(__now); } static now() { return __now; } };', box);
  page.box = box;
  for (const s of doc.querySelectorAll('script')) if (!s.attrs.has('src')) vm.runInContext(s.textContent, box, { filename: 'page-script.js', timeout: 5000 });
  return page;
}

async function settle(page) { do { await new Promise(r => setImmediate(r)); } while (page.pending); await new Promise(r => setImmediate(r)); }
function fire(page, type, target, extra = {}) {
  let stopped = false;
  const ev = { type, target, preventDefault: () => { stopped = true; }, stopPropagation() {}, ...extra };
  (page.doc.listeners[type] || []).forEach(fn => fn(ev));
  return stopped;
}
function click(page, e) {
  if (e.disabled || e.closest('button') && e.closest('button').disabled) return;
  const b = e.closest('a,button,input,select');
  if (b) b.focus();
  if (fire(page, 'click', e)) return;
  if (b && b.tag === 'button' && b.getAttribute('type') === 'submit' && b.closest('form')) fire(page, 'submit', b.closest('form'));
}
function pick(page, step) {
  const scope = step.in ? page.doc.querySelector(step.in) : page.doc;
  const found = scope ? scope.querySelectorAll(step.sel || '[data-act="' + step.act + '"]').filter(e => step.id === undefined || e.dataset.id === String(step.id)) : [];
  const e = found[step.nth || 0];
  if (!e) throw new Error('nothing to use for step ' + JSON.stringify(step));
  return e;
}

const DO = {
  look: (p, s) => look(p, s.full),
  click: (p, s) => { const e = pick(p, s); click(p, s.inner ? [...e.walk()].pop() || e : e); },
  fill: (p, s) => { p.doc.getElementById(s.field).value = s.value; },
  submit: p => { click(p, p.doc.getElementById('ask').querySelector('button[type="submit"]')); },
  choose: (p, s) => { const e = p.doc.querySelector('[data-key="' + s.key + '"]'); e.value = s.value; if (e.value !== s.value) throw new Error('no such choice: ' + s.key + '=' + s.value); fire(p, 'change', e); },
  key: (p, s) => fire(p, 'keydown', p.doc.activeElement, { key: s.key, shiftKey: !!s.shift }),
  focus: (p, s) => { pick(p, s).focus(); },
  hash: (p, s) => { p.location.hash = s.value; (p.win.hashchange || []).forEach(fn => fn({ type: 'hashchange' })); },
  broken: (p, s) => { fire(p, 'error', pick(p, s)); },
  /* Click every video control in the results, one after the other, and look at the drawer each time. */
  each: async (p, s) => {
    const n = p.doc.getElementById('results').querySelectorAll('[data-act="' + s.act + '"]').length, seen = [];
    for (let i = 0; i < n; i++) {
      const e = p.doc.getElementById('results').querySelectorAll('[data-act="' + s.act + '"]')[i], id = e.dataset.id;
      click(p, e); await settle(p);
      const { drawer, focus } = look(p);
      seen.push({ id, drawer, focus });
      if (s.inner) {
        for (let j = 0; j < drawer.videos.length; j++) {
          click(p, p.doc.getElementById('drawer').querySelectorAll('[data-act="video"]')[j]); await settle(p);
          const again = look(p);
          seen.push({ id: drawer.videos[j], from: id, drawer: again.drawer, focus: again.focus });
          click(p, p.doc.getElementById('drawer').querySelector('[data-act="back"]')); await settle(p);
        }
      }
      click(p, p.doc.getElementById('drawer').querySelector('[data-act="close"]')); await settle(p);
    }
    return seen;
  },
};

async function run(job) {
  try {
    const page = await open(job), out = [];
    await settle(page);
    for (const step of job.steps) { const r = await DO[step.do](page, step); if (!step.hurry) await settle(page); if (step.do === 'look' || step.do === 'each') out.push(r); }
    return { ok: true, out };
  } catch (e) { return { ok: false, error: String(e && e.stack || e) }; }
}

let input = '';
process.stdin.setEncoding('utf8').on('data', c => { input += c; }).on('end', async () => {
  const results = [];
  for (const job of JSON.parse(input).jobs) results.push(await run(job));
  process.stdout.write(JSON.stringify(results), () => process.exit(0));
});
