'use strict';
const { invoke, convertFileSrc } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;
const $ = (id) => document.getElementById(id);
const TABS = [['ideas', 'Ideas', 'spark'], ['film', 'Film', 'film'], ['edit', 'Edit', 'edit'], ['videos', 'Videos', 'videos']];
const PLATFORMS = [[null, 'All', 'videos'], ['instagram', 'Reels', 'instagram'], ['tiktok', 'TikTok', 'tiktok'], ['youtube', 'Shorts', 'youtube']];
const TOPICS = { ai_tools: 'AI tools', beauty: 'Beauty', business: 'Business', creator: 'Creators', education: 'Study and career', family: 'Family', fitness: 'Fitness', food: 'Food', general: 'General', home: 'Home', money: 'Money', travel: 'Travel', wellness: 'Health and mind' };
const S = {
  tab: 'ideas', platform: null, topic: null, days: 7, footage: 'talking_head_selfie',
  status: null, brief: '', ideas: null, need: null, busy: false, planBusy: false,
  biz: null, bizLoaded: false, bizEditing: false, bizBusy: false, bizWarnings: [],
  bizForm: { website: '', instagram: '', tiktok: '', youtube: '' },
};
let turn = 0; // a slow answer for a page that was left must not draw over the new page
let bizSeq = 0; // invalidates any in-flight business pull after Clear

/* Every text goes in as text, never as markup: titles and hooks were written by strangers. */
function el(tag, props = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') n.className = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else if (k === 'value') n.value = v;
    else n.setAttribute(k, v === true ? '' : v);
  }
  n.append(...kids.flat().filter((x) => x !== null && x !== undefined && x !== false));
  return n;
}
function icon(name) {
  const NS = 'http://www.w3.org/2000/svg', s = document.createElementNS(NS, 'svg'), u = document.createElementNS(NS, 'use');
  s.setAttribute('aria-hidden', 'true'); u.setAttribute('href', 'icons.svg#' + name); s.append(u); return s;
}
const btn = (kind, ic, text, onclick, more = {}) => el('button', { class: 'btn ' + kind, type: 'button', onclick, ...more }, icon(ic), text);
const short = (n) => typeof n !== 'number' || !Number.isFinite(n) ? '' : n >= 999500 ? (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + 'M' : n >= 1e3 ? Math.round(n / 1e3) + 'K' : String(n);
const daysOld = (t) => Math.floor((Date.now() / 1000 - t) / 86400);
const ago = (t) => { const d = daysOld(t); return d < 1 ? 'today' : d + 'd'; };
let toastTimer;
function say(text) { $('toast').textContent = text; clearTimeout(toastTimer); toastTimer = setTimeout(() => { $('toast').textContent = ''; }, 5000); }
const run = (f) => async (...a) => { try { return await f(...a); } catch (e) { say(String(e && e.message || e)); } };
const openLink = run((url) => invoke('open_link', { url }));

/* ---------- the gate ---------- */
function drawGate(s) {
  $('gate').hidden = !s; $('app').hidden = !!s || !S.open;
  if (!s) return;
  $('gate-title').textContent = s.title; $('gate-body').textContent = s.body;
  $('gate-note').textContent = s.note || ''; $('gate-note').hidden = !s.note;
  const icons = { 'Retry': 'reset', 'Use my own key': 'key', 'Get a plan': 'card' };
  $('gate-buttons').replaceChildren(...s.buttons.map((label, i) => btn(i ? 'sec' : 'pri', icons[label] || 'person', label, (e) => {
    for (const b of $('gate-buttons').children) b.disabled = true;
    invoke('gate_press', { button: i });
  })));
  $('gate-buttons').firstElementChild?.focus();
}
function enter() { if (S.open) return; S.open = true; drawGate(null); $('app').hidden = false; go(S.tab); }

/* ---------- parts ---------- */
function vid(v) {
  const img = v.thumb && el('img', { src: convertFileSrc(v.thumb, 'thumb'), alt: '', loading: 'lazy' });
  img && img.addEventListener('error', () => img.remove());
  return el('button', { class: 'vid', type: 'button', 'aria-label': `${v.title || 'Video'} by ${v.author}, ${short(v.views)} views`, onclick: () => showVideo(v) },
    img, el('span', { class: 'age' }, icon(v.platform), ago(v.published_at)), el('span', { class: 'by' }, el('b', {}, short(v.views)), el('span', {}, v.author)));
}
const strip = (list) => el('div', { class: 'strip' }, list.slice(0, 3).map(vid));
function proof(f) {
  const e = f.evidence;
  return [el('div', { class: 'meter', title: `${e.hits} of ${e.checked} passed 50K views` }, bar(e.hits / Math.max(e.checked, 1))),
    el('div', { class: 'facts' }, el('span', { class: f.proven ? 'ok' : 'early' }, icon(f.proven ? 'check' : 'flask'), f.proven ? 'Proven' : 'Early sign'),
      el('span', {}, icon('target'), `${e.hits} of ${e.checked} passed 50K`), el('span', {}, icon('users'), `${e.creators} creators`))];
}
function bar(share) { const i = el('i'); i.style.width = Math.round(share * 100) + '%'; return i; }
function copy(text) { return run(async () => { await navigator.clipboard.writeText(text); say('Copied.'); }); }
const formatText = (f) => [f.format_label, 'Hook: ' + f.blueprint.hook_template, 'On screen: ' + f.blueprint.visual_structure, ...f.blueprint.beats.map((b, i) => `${i + 1}. ${b}`), 'Payoff: ' + f.blueprint.payoff, ...f.examples.slice(0, 3).map((v) => v.url)].join('\n');
const editText = (e) => [e.label, ...e.mechanics.map((m) => `${m.label}: ${m.step}`), ...e.examples.slice(0, 3).map((v) => v.url)].join('\n');
const ideaText = (i) => [i.title, 'Hook: ' + i.hook, ...i.shots.map((s, n) => `${n + 1}. ${s}`)].join('\n');

function panel(title, ...kids) {
  $('panel').replaceChildren(el('div', { class: 'p-in' }, el('div', { class: 'p-top' }, el('h2', { id: 'panel-title' }, title),
    btn('icon', 'close', null, () => $('panel').close(), { 'aria-label': 'Close', title: 'Close' })), ...kids));
  if (!$('panel').open) $('panel').showModal();
}
function showVideo(v) {
  panel(v.title || 'Video', el('div', { class: 'p-vid' }, el('div', { class: 'vid' }, v.thumb && el('img', { src: convertFileSrc(v.thumb, 'thumb'), alt: '' })),
    el('div', { class: 'card-in' }, el('div', { class: 'facts' }, el('span', {}, icon('eye'), short(v.views) + ' views'), el('span', {}, icon('clock'), ago(v.published_at)), el('span', {}, icon(v.platform), v.author)),
      v.hook && el('p', { class: 'hook' }, v.hook), v.what && el('p', {}, v.what), el('div', { class: 'row' }, btn('pri', 'play', 'Watch', () => openLink(v.url))))));
}
function showFormat(f) {
  panel(f.format_label, ...proof(f), el('p', { class: 'hook' }, f.blueprint.hook_template), el('p', {}, f.blueprint.visual_structure),
    el('ol', {}, f.blueprint.beats.map((b) => el('li', {}, b))), el('p', {}, f.blueprint.payoff), el('div', { class: 'strip' }, f.examples.map(vid)),
    el('div', { class: 'row' }, btn('sec', 'copy', 'Copy', copy(formatText(f)))));
}
const empty = (text, act) => el('div', { class: 'empty' }, el('p', {}, text), act);
const pick = (items, now, set) => el('div', { class: 'group' }, items.map(([k, label, ic]) => btn(k === now ? 'on' : '', ic, label, () => { set(k); draw(); }, { 'aria-pressed': String(k === now) })));

function hasBizContext(b) {
  if (!b) return false;
  const s = b.site;
  const siteOk = !!(s && (s.title || s.description || (s.headings && s.headings.length) || s.excerpt));
  const socOk = Array.isArray(b.socials) && b.socials.some((x) => x.display_name || x.stats || x.bio || (x.recent_posts && x.recent_posts.length));
  return siteOk || socOk;
}
function syncBizForm(b) {
  S.bizForm = {
    website: (b && b.website) || '',
    instagram: (b && b.instagram) ? '@' + b.instagram : '',
    tiktok: (b && b.tiktok) ? '@' + b.tiktok : '',
    youtube: (b && b.youtube) ? '@' + b.youtube : '',
  };
}
async function ensureBiz() {
  if (S.bizLoaded) return;
  try {
    S.biz = await invoke('get_business');
    syncBizForm(S.biz);
  } catch (_) {}
  S.bizLoaded = true;
}
function bizFormDirty() {
  const b = S.biz || {};
  const norm = (v) => (v || '').trim().replace(/^@+/, '');
  return (S.bizForm.website || '').trim() !== (b.website || '')
    || norm(S.bizForm.instagram) !== (b.instagram || '')
    || norm(S.bizForm.tiktok) !== (b.tiktok || '')
    || norm(S.bizForm.youtube) !== (b.youtube || '');
}
const pullBiz = run(async () => {
  if (S.bizBusy) return;
  const mine = ++bizSeq;
  S.bizBusy = true; S.bizWarnings = []; draw();
  try {
    const r = await invoke('pull_business', S.bizForm);
    if (mine !== bizSeq) return;
    S.biz = r.profile;
    S.bizWarnings = r.warnings || [];
    syncBizForm(S.biz);
    S.bizEditing = !hasBizContext(S.biz);
    say(hasBizContext(S.biz) ? 'Business context pulled.' : 'Saved handles, but no public details were found.');
  } finally {
    if (mine === bizSeq) S.bizBusy = false;
    if (S.tab === 'ideas') draw();
  }
});
const clearBiz = run(async () => {
  bizSeq++;
  await invoke('clear_business');
  S.biz = null; S.bizBusy = false; S.bizWarnings = []; S.bizEditing = true;
  S.bizForm = { website: '', instagram: '', tiktok: '', youtube: '' };
  say('Business context cleared.');
  draw();
});

function bizCard() {
  const ready = hasBizContext(S.biz);
  const editing = S.bizEditing || !ready;
  const head = el('div', { class: 'box-head' },
    el('h2', {}, 'Your business'),
    ready
      ? el('span', { class: 'pill ok' }, icon('check'), 'Context ready')
      : el('span', { class: 'pill' }, 'Website + socials'),
  );

  if (!editing) {
    const items = [];
    if (S.biz.site && (S.biz.site.title || S.biz.site.description || S.biz.site.excerpt)) {
      const host = S.biz.site.url.replace(/^https?:\/\//i, '').replace(/\/.*$/, '');
      items.push(el('div', { class: 'ctx-item' },
        el('b', {}, icon('globe'), S.biz.site.title || host),
        el('p', {}, S.biz.site.description || S.biz.site.excerpt),
        el('span', { class: 'mut' }, host),
      ));
    }
    for (const sc of (S.biz.socials || [])) {
      if (!(sc.display_name || sc.stats || sc.bio || (sc.recent_posts && sc.recent_posts.length))) continue;
      const postNote = sc.recent_posts && sc.recent_posts.length ? `${sc.recent_posts.length} recent posts read` : '';
      const sub = [sc.stats, postNote].filter(Boolean).join(' · ');
      items.push(el('div', { class: 'ctx-item' },
        el('b', {}, icon(sc.platform), `${sc.display_name || '@' + sc.handle}`),
        sc.bio && el('p', {}, sc.bio),
        sub && el('span', { class: 'mut' }, sub),
      ));
    }
    return el('section', { class: 'panel-box' },
      head,
      el('div', { class: 'ctx-list' }, items),
      S.bizWarnings.length > 0 && el('p', { class: 'warn-note' }, S.bizWarnings.join(' · ')),
      el('div', { class: 'row' },
        btn('sec', 'setup', 'Edit sources', () => { S.bizEditing = true; draw(); }),
        btn('', 'reset', 'Refresh', pullBiz, { disabled: S.bizBusy }),
        btn('', 'close', 'Clear', clearBiz),
      ),
    );
  }

  const field = (id, label, key, placeholder, full = false) => {
    const inp = el('input', { id, value: S.bizForm[key], placeholder, autocomplete: 'off' });
    inp.addEventListener('input', () => { S.bizForm[key] = inp.value; });
    return el('label', { class: full ? 'full' : null }, label, inp);
  };
  const submit = el('button', { class: 'btn ' + (ready ? 'sec' : 'pri') + (S.bizBusy ? ' busy' : ''), type: 'submit', disabled: S.bizBusy },
    icon(S.bizBusy ? 'reset' : 'globe'), S.bizBusy ? 'Pulling context' : 'Pull context');

  return el('form', { class: 'panel-box', onsubmit: (e) => { e.preventDefault(); pullBiz(); } },
    head,
    el('div', { class: 'biz-grid' },
      field('biz-web', 'Website', 'website', 'https://yourbrand.com', true),
      field('biz-ig', 'Instagram', 'instagram', '@yourbrand', true),
      field('biz-tt', 'TikTok (optional)', 'tiktok', '@yourbrand'),
      field('biz-yt', 'YouTube (optional)', 'youtube', '@yourbrand'),
    ),
    S.bizWarnings.length > 0 && el('p', { class: 'warn-note' }, S.bizWarnings.join(' · ')),
    el('div', { class: 'row' },
      submit,
      ready && btn('', 'close', 'Done', () => { S.bizEditing = false; draw(); }),
      !ready && el('span', { class: 'mut' }, 'Reads site + existing posts'),
    ),
  );
}

/* ---------- pages ---------- */
const PAGES = {
  async ideas() {
    await ensureBiz();
    const ready = hasBizContext(S.biz);
    const text = el('textarea', {
      id: 'brief', maxlength: 2000,
      placeholder: ready
        ? 'Optional angle, launch, or offer (e.g. launching our summer menu), or leave blank for top picks'
        : 'Or describe what you sell and who it is for (e.g. a mobile dog grooming van in Austin for owners of big dogs)',
    });
    text.value = S.brief; text.addEventListener('input', () => { S.brief = text.value; });
    const press = btn('pri' + (S.busy ? ' busy' : ''), S.busy ? 'reset' : 'spark', S.busy ? 'Writing' : 'Get 3 ideas', makeIdeas, { disabled: S.busy });
    const briefBox = el('form', { class: 'panel-box brief', onsubmit: (e) => e.preventDefault() },
      el('div', { class: 'box-head' }, el('h2', {}, ready ? 'Angle or request' : 'Brief or chat'), el('span', { class: 'mut' }, '1 AI call')),
      el('label', {}, ready ? 'Anything specific to focus on? (optional)' : 'What do you sell, and who is it for?', text),
      el('div', { class: 'row' }, press),
    );
    const side = el('div', { class: 'studio-side' }, bizCard(), briefBox, S.need && needBox(S.need));

    let mainKids;
    if (S.ideas) {
      mainKids = [
        el('div', { class: 'sec-head' },
          el('h2', {}, '3 ideas for your business'),
          el('div', { class: 'row' },
            ready && el('span', { class: 'pill ok' }, icon('check'), 'Uses your context'),
            btn('sec', 'film', 'Browse formats', () => { S.ideas = null; draw(); }),
          ),
        ),
        el('div', { class: 'cards two' }, S.ideas.map((i) => el('article', { class: 'card' }, i.format && strip(i.format.examples), el('div', { class: 'card-in' },
          el('h3', {}, i.title), el('p', { class: 'hook' }, i.hook), el('ol', {}, i.shots.map((s) => el('li', {}, s))),
          el('div', { class: 'row foot' }, btn('sec', 'copy', 'Copy', copy(ideaText(i))), i.format && btn('', 'film', 'Format', () => showFormat(i.format))))))),
      ];
    } else {
      const top = (await invoke('formats', { platform: null })).slice(0, 4);
      mainKids = [
        el('div', { class: 'sec-head' },
          el('h2', {}, 'Top formats this week'),
          btn('sec', 'go', 'All formats', () => go('film')),
        ),
        !top.length ? empty('No format has a fresh example yet.') :
          el('div', { class: 'cards two' }, top.map((f) => el('article', { class: 'card' }, strip(f.examples), el('div', { class: 'card-in' },
            el('h3', {}, f.format_label), ...proof(f), el('p', {}, f.blueprint.hook_template),
            el('div', { class: 'row foot' }, btn('sec', 'go', 'How to film it', () => showFormat(f))))))),
      ];
    }
    return [el('div', { class: 'studio' }, side, el('div', { class: 'studio-main' }, ...mainKids))];
  },
  async film() {
    const list = await invoke('formats', { platform: S.platform });
    return [el('div', { class: 'bar' }, pick(PLATFORMS, S.platform, (k) => { S.platform = k; })), !list.length ? empty('No format has a fresh example here.') :
      el('div', { class: 'cards' }, list.map((f) => el('article', { class: 'card' }, strip(f.examples), el('div', { class: 'card-in' }, el('h3', {}, f.format_label), ...proof(f), el('p', {}, f.blueprint.hook_template),
        el('div', { class: 'row foot' }, btn('sec', 'go', 'How to film it', () => showFormat(f)))))))];
  },
  async edit() {
    const list = await invoke('edits', { footage: S.footage });
    return [el('p', { class: 'lead' }, 'What did you film?'), pick(S.status.footage.map((t) => [t.key, t.label, t.key]), S.footage, (k) => { S.footage = k; }), !list.length ? empty('No edit has a fresh example here.') :
      el('div', { class: 'cards' }, list.map((e) => el('article', { class: 'card' }, strip(e.examples), el('div', { class: 'card-in' }, el('h3', {}, e.label),
        el('div', { class: 'facts' },
          el('span', { class: e.proven ? 'ok' : 'early' }, icon(e.proven ? 'check' : 'flask'), e.proven ? 'Proven' : 'Early sign'),
          typeof e.median_views === 'number' && el('span', {}, icon('eye'), short(e.median_views) + ' median'),
          typeof e.creators === 'number' && el('span', {}, icon('users'), e.creators + ' creators'),
          typeof e.typical_seconds === 'number' && el('span', {}, icon('clock'), Math.round(e.typical_seconds) + ' s')),
        el('ol', {}, e.mechanics.map((m) => el('li', {}, m.step))), el('div', { class: 'row foot' }, btn('sec', 'copy', 'Copy', copy(editText(e))))))))];
  },
  async videos() {
    const list = await invoke('videos', { days: S.days, platform: S.platform, topic: S.topic });
    const topic = el('select', { 'aria-label': 'Topic', onchange: (e) => { S.topic = e.target.value || null; draw(); } }, el('option', { value: '' }, 'All topics'), Object.entries(TOPICS).map(([k, t]) => el('option', { value: k }, t)));
    topic.value = S.topic || '';
    return [el('div', { class: 'bar' }, pick(PLATFORMS, S.platform, (k) => { S.platform = k; }), pick([[3, '3 days', 'clock'], [7, '7 days', 'clock'], [14, '14 days', 'clock'], [21, '21 days', 'clock']], S.days, (k) => { S.days = k; }), topic),
      !list.length ? empty('No video fits.', btn('sec', 'reset', 'Show all', () => { Object.assign(S, { platform: null, topic: null, days: 21 }); draw(); })) : el('div', { class: 'tiles' }, list.map(vid))];
  },
};

function needBox(n) {
  const own = btn(n.need === 'plan' ? 'sec' : 'pri', 'key', 'Use my own key', settings);
  return el('div', { class: 'need' }, n.why && el('p', { class: 'hook' }, n.why), Array.isArray(n.features) && el('ul', {}, n.features.map((f) => el('li', {}, String(f)))), el('p', {}, n.message),
    el('div', { class: 'row' }, n.need === 'plan' && btn('pri', 'card', 'Get a plan', run(async () => {
      if (S.planBusy) return;
      S.planBusy = true; draw();
      try {
        const r = await invoke('get_plan');
        S.need = null;
        if (r.choice === 'own_key') settings();
      } finally { S.planBusy = false; draw(); }
    }), { disabled: S.planBusy }), own));
}
const makeIdeas = run(async () => {
  if (S.busy) return;
  Object.assign(S, { busy: true, need: null });
  const filled = Object.values(S.bizForm).some((v) => v && v.trim());
  const shouldPull = filled && (!hasBizContext(S.biz) || bizFormDirty());
  if (shouldPull) S.bizBusy = true;
  draw();
  try {
    if (shouldPull) {
      const mine = ++bizSeq;
      const pulled = await invoke('pull_business', S.bizForm);
      if (mine === bizSeq) {
        S.biz = pulled.profile; S.bizWarnings = pulled.warnings || []; syncBizForm(S.biz);
        S.bizEditing = !hasBizContext(S.biz);
      }
      S.bizBusy = false;
      if (S.tab === 'ideas') draw();
    }
    const r = await invoke('ideas', { brief: S.brief });
    if (r.ideas) S.ideas = r.ideas; else S.need = r;
  } finally {
    S.bizBusy = false;
    S.busy = false;
    if (S.tab === 'ideas') draw();
  }
});
const settings = run(async () => {
  const a = await invoke('ai_settings'), publik = a.choice !== 'own_key';
  const url = el('input', { type: 'url', value: a.base_url || '', placeholder: 'https://api.example.com/v1', autocomplete: 'off' }), model = el('input', { value: a.model || '', autocomplete: 'off' }), key = el('input', { type: 'password', autocomplete: 'off', placeholder: a.has_key ? 'Saved. Leave empty to keep it.' : '' });
  panel('Who pays for AI', el('div', { class: 'row' }, btn(publik ? 'on' : 'sec', 'person', 'My publik account', run(async () => { await invoke('use_publik'); $('panel').close(); S.need = null; draw(); say('AI uses your publik account.'); }), { 'aria-pressed': String(publik) }), !publik && el('span', { class: 'mut' }, 'Now: your own key')),
    el('form', { class: 'card-in', onsubmit: run(async (e) => { e.preventDefault(); await invoke('use_own_key', { baseUrl: url.value, model: model.value, key: key.value }); $('panel').close(); S.need = null; draw(); say('AI uses your own key.'); }) },
      el('label', {}, 'Address (OpenAI compatible)', url), el('label', {}, 'Model', model), el('label', {}, 'Key', key), el('div', { class: 'row' }, el('button', { class: 'btn sec', type: 'submit' }, icon('key'), 'Use my own key'))));
});

async function draw() {
  const mine = ++turn;
  for (const b of $('tabs').children) b.setAttribute('aria-selected', String(b.dataset.tab === S.tab));
  let kids;
  try {
    S.status = await invoke('status');
    $('stale').hidden = !S.status.old; $('stale').textContent = S.status.old ? `This research is ${daysOld(S.status.made_at)} days old.` : '';
    kids = await PAGES[S.tab]();
  } catch (e) { kids = [empty(S.feedError || (S.loading ? 'Getting the newest research.' : String(e)), !S.loading && btn('pri', 'reset', 'Try again', refresh))]; }
  if (mine === turn) $('page').replaceChildren(...kids.filter(Boolean));
}
function go(tab) { S.tab = tab; draw(); window.scrollTo(0, 0); }
const refresh = run(async () => {
  $('refresh').classList.add('busy'); $('refresh').disabled = true;
  try { S.feedError = null; const changed = await invoke('refresh'); say(changed ? 'You have the newest research.' : 'You already have the newest research.'); await draw(); }
  finally { $('refresh').classList.remove('busy'); $('refresh').disabled = false; }
});

/* ---------- start ---------- */
function theme(name) { document.documentElement.dataset.theme = name; $('theme').replaceChildren(icon(name === 'dark' ? 'sun' : 'moon')); }
theme(localStorage.theme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'));
$('theme').addEventListener('click', () => { localStorage.theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'; theme(localStorage.theme); });
$('refresh').addEventListener('click', refresh);
$('settings').addEventListener('click', settings);
$('panel').addEventListener('click', (e) => { if (e.target === $('panel')) $('panel').close(); });
$('tabs').append(...TABS.map(([k, label, ic]) => btn('', ic, label, () => go(k), { role: 'tab', 'data-tab': k })));
S.loading = true;
(async () => {
  await listen('gate', (e) => drawGate(e.payload));
  await listen('ready', enter);
  await listen('feed', (e) => { S.loading = false; S.feedError = e.payload.error; if (e.payload.changed || !S.status) draw(); });
  const s = await invoke('gate_screen');
  if (s.open) enter(); else if (s.screen) drawGate(s.screen);
})();
