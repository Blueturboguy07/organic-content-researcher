"""Stage 8. Build out/hot-now.html from out/report.json. One file, no network needed to open it. No LLM."""
import hashlib, json, os
from . import bugreport
from .report import OUT

CSS = r"""
:root{--bg:#f6f5f1;--card:#fff;--ink:#17181a;--mut:#6a6d73;--line:#e3e1da;--acc:#d9480f;--ok:#2b8a3e;--bad:#c92a2a;--chip:#f0eee7}
@media(prefers-color-scheme:dark){:root{--bg:#121315;--card:#1b1d20;--ink:#eceae4;--mut:#9a9da3;--line:#2c2f33;--acc:#ff922b;--chip:#25282c}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,sans-serif}
a{color:inherit}header{padding:22px 28px 0;max-width:1240px;margin:auto;position:relative}h1{padding-right:44px}#bug{position:absolute;top:16px;right:16px}
h1{font-size:30px;margin:0;letter-spacing:-.02em}h1 span{color:var(--acc)}
.sub{color:var(--mut);margin:6px 0 14px;font-size:13.5px}
nav{display:flex;gap:6px;flex-wrap:wrap;position:sticky;top:0;background:var(--bg);padding:10px 28px;max-width:1240px;margin:auto;z-index:5;border-bottom:1px solid var(--line)}
nav button{font:inherit;border:1px solid var(--line);background:var(--card);color:var(--ink);padding:7px 13px;border-radius:999px;cursor:pointer}
nav button.on{background:var(--ink);color:var(--bg);border-color:var(--ink)}nav button small{opacity:.6;margin-left:4px}
main{max-width:1240px;margin:auto;padding:18px 28px 80px}
h2{font-size:19px;margin:30px 0 4px}h2+.note{color:var(--mut);font-size:13px;margin:0 0 12px}
.app{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px;display:flex;gap:24px;flex-wrap:wrap;align-items:center}
.app b{font-size:18px}.app .k{color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.05em}.app .v{font-size:17px;font-weight:600}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin:12px 0}
.card h3{margin:0 0 4px;font-size:17px}.rank{color:var(--acc);font-weight:700;margin-right:8px}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0}.chip{background:var(--chip);border-radius:8px;padding:3px 8px;font-size:12.5px;white-space:nowrap}
.chip b{font-weight:650}.chip.src{border:1px solid var(--line);background:none}
.lbl{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);margin-top:10px}
.llm{border-left:3px solid var(--acc);padding-left:10px;margin:4px 0}
ol{margin:4px 0 0 18px;padding:0}
.vids{display:grid;grid-template-columns:repeat(auto-fill,minmax(168px,1fr));gap:10px;margin-top:8px}
.vid{border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--bg);display:flex;flex-direction:column}
.th{aspect-ratio:9/12;background:#222 center/cover;position:relative;cursor:pointer;border:0;width:100%;padding:0}
.th:after{content:"▶ Play";position:absolute;left:8px;bottom:8px;background:rgba(0,0,0,.72);color:#fff;border-radius:999px;padding:3px 10px;font-size:12px}
.pf{position:absolute;top:8px;left:8px;background:rgba(0,0,0,.72);color:#fff;border-radius:6px;padding:1px 6px;font-size:11px}
.vb{padding:8px 9px;font-size:12.5px}.vb .a{font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.vb .n{color:var(--mut)}.vb .h{margin-top:4px;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.vb a{color:var(--acc);font-size:12px}
.news a.t{font-weight:600;text-decoration:none}.news a.t:hover{text-decoration:underline}
.srcs{font-size:12.5px;color:var(--mut);margin-top:4px}.srcs a{margin-right:10px}
table{border-collapse:collapse;width:100%;font-size:13.5px}td,th{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
.ok{color:var(--ok);font-weight:600}.bad{color:var(--bad);font-weight:600}
dialog{border:0;border-radius:16px;padding:0;background:var(--card);color:var(--ink);max-width:min(980px,96vw);width:980px}
dialog::backdrop{background:rgba(0,0,0,.6)}.dl{display:flex;gap:0;flex-wrap:wrap}.dl iframe{width:340px;height:640px;border:0;background:#000;flex:none}
.dd{padding:18px;flex:1;min-width:280px;max-height:640px;overflow:auto;font-size:13.5px}.x{float:right;border:0;background:none;color:var(--mut);font-size:22px;cursor:pointer}
.empty{color:var(--mut);padding:14px 0}
#pf{display:flex;gap:6px;align-items:center;flex-wrap:wrap;max-width:1240px;margin:auto;padding:10px 28px 0;font-size:13.5px;color:var(--mut)}
#pf button{font:inherit;font-size:13px;border:1px solid var(--line);background:var(--card);color:var(--ink);padding:5px 12px;border-radius:8px;cursor:pointer}
#pf button.on{background:var(--acc);border-color:var(--acc);color:#fff}#pf button:disabled{opacity:.45;cursor:not-allowed}
.best{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px;margin:14px 0 0}
.best div{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 14px}.best .k{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--mut)}
.best b{display:block;margin-top:2px}.best small{color:var(--mut)}.chip.win{background:var(--acc);color:#fff}
"""

JS = r"""
const R=JSON.parse(document.getElementById('data').textContent);
const $=(s,e=document)=>e.querySelector(s), E=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const N=n=>n==null?'–':n>=1e6?(n/1e6).toFixed(1).replace(/\.0$/,'')+'M':n>=1e3?(n/1e3).toFixed(n>=1e4?0:1).replace(/\.0$/,'')+'K':String(Math.round(n));
const ago=t=>{if(!t)return'';const h=(R.run.built_at-t)/3600;return h<1?'under 1 hour':h<48?Math.round(h)+' hours':Math.round(h/24)+' days'};
const T=t=>new Date(t*1000).toLocaleString();
const PF={youtube:'YouTube',tiktok:'TikTok',instagram:'Instagram',hackernews:'Hacker News',googlenews:'Google News',googletrends:'Google Trends',gdelt:'GDELT'};
function vid(id,extra){const v=R.videos[id];if(!v)return'';const n=v.numbers,o=v.parts&&v.parts.outlier;
 return `<div class="vid"><button class="th" style="background-image:url('${E(v.thumb||'')}')" onclick="play('${E(id)}')" title="Play here"><span class="pf">${PF[v.platform]}</span></button>
 <div class="vb"><div class="a">@${E(v.author)}</div><div class="n">${n.views!=null?N(n.views)+' views':N(n.likes)+' likes'} · ${ago(v.published_at)} old${o?` · ${o>=10?Math.round(o):o.toFixed(1)}× usual`:''}</div>
 <div class="h">${E(v.desc&&v.desc.hook_quote?'“'+v.desc.hook_quote+'”':v.title)}</div>${extra||''}<a href="${E(v.url)}" target="_blank" rel="noopener">Open on ${PF[v.platform]} ↗</a></div></div>`}
function play(id){const v=R.videos[id],d=v.desc||{},p=v.parts||{},n=v.numbers;
 const rows=[['Views',N(n.views)],['Likes',N(n.likes)],['Comments',N(n.comments)],['Shares',N(n.shares)],['Saves',N(n.saves)],['Published',v.published_at?T(v.published_at):'–'],['Numbers fetched',T(v.fetched_at)],
  ['Performance score',v.perf==null?'no score (no public view count)':v.perf.toFixed(2)],['Outlier',p.outlier?p.outlier.toFixed(1)+'× · '+p.outlier_basis:'–'],['Views each day',p.pace?N(p.pace):'–'],
  ['Growth',p.velocity!=null?N(p.velocity)+' views each hour, over '+p.velocity_hours+' hours':'needs 2 runs'],['Found by',v.found_by||'–']];
 $('#dlg').innerHTML=`<div class="dl">${v.embed?`<iframe src="${E(v.embed)}" allow="autoplay; encrypted-media; picture-in-picture" allowfullscreen></iframe>`:`<a href="${E(v.url)}" target="_blank" rel="noopener" style="width:340px;height:640px;flex:none;background:#000 url('${E(v.thumb||'')}') center/cover;display:flex;align-items:flex-end;justify-content:center;color:#fff;padding:18px;text-decoration:none"><span style="background:rgba(0,0,0,.75);padding:8px 14px;border-radius:999px">${PF[v.platform]} has no player here. Open the video ↗</span></a>`}<div class="dd"><button class="x" onclick="shut()">×</button>
 <b>@${E(v.author)}</b> · ${PF[v.platform]}<br><a href="${E(v.url)}" target="_blank" rel="noopener">${E(v.url)}</a><p>${E(v.title)}</p>
 <div class="lbl">Numbers from the platform</div><table>${rows.map(r=>`<tr><th>${r[0]}</th><td>${E(r[1])}</td></tr>`).join('')}</table>
 ${v.desc?`<div class="lbl">What the LLM saw in ${d.frames_seen} real frames and the caption</div><div class="llm"><b>Hook:</b> ${E(d.hook_quote||'none')} <span class="chip">${E(d.hook_source==='frame'?'read from a frame':d.hook_source==='caption'?'in the caption':'')}</span><br><b>Hook type:</b> ${E(d.hook_type)} · <b>Visual:</b> ${E(d.visual)}<br>${E(d.what_happens)}<ol>${(d.structure||[]).map(s=>`<li>${E(s)}</li>`).join('')}</ol>${d.cta?'<b>Call to action:</b> '+E(d.cta):''}</div>`:''}
 <p class="sub">If the player stays empty, the platform blocks players on this page. Use the link.</p></div></div>`;$('#dlg').showModal()}
function shut(){$('#dlg').close();$('#dlg').innerHTML=''}
let P='all';
const fperf=f=>P==='all'?f.perf:f.platforms[P].perf;
const fit=x=>x.relevance!=null?x.relevance/5:x.fit;
function ranked(list){return list.map(x=>{const f=R.formats[x.id],p=f?fperf(f):null;return p==null?null:{...x,score:p*fit(x)}}).filter(Boolean).sort((a,b)=>b.score-a.score)}
function bestStrip(list){return `<div class="best">${R.platforms.map(p=>{const top=list.map(x=>({x,f:R.formats[x.id]})).filter(o=>o.f&&o.f.platforms[p].perf!=null).map(o=>({...o,s:o.f.platforms[p].perf*fit(o.x)})).sort((a,b)=>b.s-a.s)[0];
 return `<div><span class="k">Best for ${PF[p]}</span>${top?`<b>${E(top.f.name)}</b><small>score ${top.s.toFixed(2)} · ${top.f.platforms[p].examples} real examples on ${PF[p]}${top.f.platforms[p].median_views!=null?' · median '+N(top.f.platforms[p].median_views)+' views':''}</small>`:`<b>No data</b><small>${R.platform_supply[p]?'No format has 2 examples on '+PF[p]+' in this list.':PF[p]+' gives no public search or view count. This needs the paid scraper.'}</small>`}</div>`}).join('')}</div>`}
function fmt(x,i,by){const f=R.formats[x.id];if(!f)return'';const ex=f.example_ids.filter(id=>P==='all'||R.videos[id].platform===P);
 return `<div class="card"><h3><span class="rank">#${i+1}</span>${E(f.name)}</h3><div class="chips"><span class="chip">Score <b>${x.score.toFixed(2)}</b></span><span class="chip">Performance${P==='all'?'':' on '+PF[P]} <b>${fperf(f).toFixed(2)}</b></span>
 ${x.relevance!=null?`<span class="chip">Relevance <b>${x.relevance}/5</b></span>`:`<span class="chip">Fit over apps <b>${x.fit.toFixed(2)}</b></span>`}<span class="chip">${f.example_ids.length} real examples · ${f.accounts} accounts</span>
 ${by?Object.entries(by).map(([s,r])=>`<span class="chip src">${E(s)} ${r}/5</span>`).join(''):''}</div>
 <div class="chips">${R.platforms.map(p=>{const q=f.platforms[p];return `<span class="chip ${f.best_platform===p?'win':'src'}">${f.best_platform===p?'Best on ':''}${PF[p]} <b>${q.perf!=null?q.perf.toFixed(2):'–'}</b> · ${q.examples} example${q.examples===1?'':'s'}${q.median_views!=null?' · median '+N(q.median_views)+' views':''}</span>`}).join('')}</div>
 <div>${E(f.definition)}</div><div class="lbl">How to make one (LLM summary of the examples)</div><ol>${f.steps.map(s=>`<li>${E(s)}</li>`).join('')}</ol>
 ${x.reason?`<div class="lbl">Why it fits (LLM judgement)</div><div class="llm">${E(x.reason)}</div>`:''}${x.angle?`<div class="lbl">Suggestion (LLM, not a fact)</div><div class="llm">${E(x.angle)}</div>`:''}
 <div class="lbl">Real examples${P==='all'?'':' on '+PF[P]}</div><div class="vids">${ex.map(id=>vid(id)).join('')}</div></div>`}
function story(x,i){const s=R.stories[x.id||x];if(!s)return'';const l=s.links[0];
 return `<div class="card news"><span class="rank">#${i+1}</span><a class="t" href="${E(l.url)}" target="_blank" rel="noopener">${E(s.title)}</a>
 <div class="chips">${x.score!=null?`<span class="chip">Score <b>${x.score.toFixed(2)}</b></span>`:''}<span class="chip">Heat <b>${s.heat.toFixed(2)}</b></span>${x.relevance!=null?`<span class="chip">Relevance <b>${x.relevance}/5</b></span>`:''}
 <span class="chip">${s.parts.source_count} source type${s.parts.source_count>1?'s':''} · ${s.links.length} item${s.links.length>1?'s':''}</span></div>
 <div class="srcs">${s.links.slice(0,5).map(k=>`<a href="${E(k.url)}" target="_blank" rel="noopener">${PF[k.platform]}${k.publisher&&k.platform!=='hackernews'?' · '+E(k.publisher):''} ↗</a>${Object.entries(k.numbers).map(([a,b])=>`${a.replace(/_/g,' ')} ${N(b)}`).join(', ')}${k.search_term?' · search term “'+E(k.search_term)+'”':''} · ${ago(k.published_at)} old &nbsp; `).join('')}</div>
 ${x.reason?`<div class="lbl">Why it fits (LLM judgement)</div><div class="llm">${E(x.reason)}</div>`:''}${x.angle?`<div class="lbl">Suggestion (LLM, not a fact)</div><div class="llm">${E(x.angle)}</div>`:''}</div>`}
function listTab(slug){const L=R.lists[slug],a=R.apps.find(a=>a.slug===slug);let h='';
 if(a)h+=`<div class="app"><div><b>${E(a.name)}</b>${a.focus?' <span class="chip">focus app</span>':''}${a.builder_app?' <span class="chip">builder app</span>':''}<div class="sub" style="margin:2px 0 0;max-width:520px">${E(a.what||a.tagline)}</div></div>
 <div><div class="k">Installs on publik</div><div class="v">${N(a.installs)}</div></div><div><div class="k">Rank score</div><div class="v">${a.rank_score}</div></div><div><div class="k">Weight</div><div class="v">${a.weight.toFixed(2)}</div></div>
 <div class="sub" style="margin:0">Live from <a href="${E(a.source_url)}" target="_blank" rel="noopener">publikhq.com</a>, ${T(a.fetched_at)}</div></div>`;
 else h+=`<div class="app"><div><b>General public</b><div class="sub" style="margin:2px 0 0">${E(R.public.audience)}</div></div></div>`;
 h+=bestStrip(L.formats);
 h+=`<h2>Formats to use${P==='all'?'':' on '+PF[P]}</h2><p class="note">Score = performance of the real examples${P==='all'?'':' on '+PF[P]} × relevance. Relevance 2 or more only.</p>`+(ranked(L.formats).map((x,i)=>fmt(x,i)).join('')||`<div class="empty">No format has 2 real examples${P==='all'?'':' on '+PF[P]} in this list.</div>`);
 h+=`<h2>News to use</h2><p class="note">Score = heat of the story × relevance. Relevance 3 or more. Relevance 2 fills the list only when fewer than 3 stories fit.</p>`+(L.news.map(story).join('')||'<div class="empty">No story has relevance 2 or more in this run.</div>');
 if(a)h+=`<h2>Videos that perform in this niche</h2><p class="note">Real videos, ranked by performance × relevance to the niche.</p><div class="vids">${L.videos.filter(o=>P==='all'||R.videos[o.id].platform===P).map(o=>vid(o.id,`<div class="n">Relevance ${o.relevance}/5</div>`)).join('')||'<div class="empty">None in this run.</div>'}</div>`;
 return h}
const TABS=[...R.apps.map(a=>[a.slug,a.name,()=>listTab(a.slug),R.lists[a.slug].formats.length]),['public','General public',()=>listTab('public'),R.lists.public.formats.length],
 ['all','All formats',()=>bestStrip(R.all_formats)+`<h2>All formats, weighted by live app use</h2><p class="note">${E(R.formula)}</p>`+ranked(R.all_formats).map((x,i)=>fmt(x,i,x.by_app)).join(''),R.all_formats.length],
 ['news','Hot news',()=>`<h2>Hottest stories now</h2><p class="note">Heat comes from rank and volume on each source. No LLM.</p>`+R.hot_news.map((id,i)=>story({id},i)).join('')+(R.seeds.length?`<h2>Seed reels</h2><p class="note">Instagram gives no public view count. These have no performance score.</p><div class="vids">${R.seeds.map(id=>vid(id)).join('')}</div>`:''),R.hot_news.length],
 ['src','Sources and checks',()=>`<h2>Sources in this run</h2><table><tr><th>Source</th><th>State</th><th>Items</th><th>Note</th></tr>${R.sources.map(s=>`<tr><td>${E(s.source)}</td><td class="${s.ok?'ok':'bad'}">${s.ok?'passed':'failed'}</td><td>${s.count}</td><td>${E(s.error)}</td></tr>`).join('')}</table>
 <h2>Counts</h2><table>${Object.entries(R.counts).map(([k,v])=>`<tr><th>${E(k.replace(/_/g,' '))}</th><td>${E(typeof v==='object'?JSON.stringify(v):v)}</td></tr>`).join('')}<tr><th>LLM calls</th><td>${R.llm.calls}</td></tr><tr><th>LLM cost in this run</th><td>$${R.llm.cost_usd}</td></tr></table>
 <h2>Grounding check</h2><p class="note">Each row is something the code removed or left out. No removed item is on this page.</p><table><tr><th>Stage</th><th>What the check did</th><th>Count</th></tr>${R.grounding.map(g=>`<tr><td>${E(g.stage)}</td><td>${E(g.problem)}</td><td>${g.n}</td></tr>`).join('')||'<tr><td colspan=3>Nothing removed.</td></tr>'}</table>
 <h2>Verify result</h2><div id="ver" class="note">Run <code>python3 -m researcher verify</code>. The result is in out/verify.json.</div>`,'']];
let K;function setP(p){P=p;document.querySelectorAll('#pf button').forEach(b=>b.classList.toggle('on',b.dataset.p===p));show(K)}
$('#pf').innerHTML='Platform: '+[['all','All platforms']].concat(R.platforms.map(p=>[p,PF[p]])).map(([p,l])=>`<button data-p="${p}" class="${p==='all'?'on':''}" ${p!=='all'&&!Object.values(R.formats).some(f=>f.platforms[p].perf!=null)?'disabled title="No scored format on this platform in this run"':''} onclick="setP('${p}')">${l}${p==='all'?'':' · '+R.platform_supply[p]+' videos scored'}</button>`).join('')+`<span title="${E(R.platform_note)}" style="cursor:help;text-decoration:underline dotted">How the platform score works</span>`;
function show(k){K=k;bugPage(['public','all','news','src'].includes(k)?k:'app');location.hash=k;document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('on',b.dataset.k===k));$('main').innerHTML=TABS.find(t=>t[0]===k)[2]();window.scrollTo(0,0)}
$('nav').innerHTML=TABS.map(t=>`<button data-k="${t[0]}" onclick="show('${t[0]}')">${E(t[1])}<small>${t[3]}</small></button>`).join('');
$('#sub').textContent=`Run ${R.run.id} · built ${T(R.run.built_at)} · ${R.counts.items_in_store} real items fetched · ${R.counts.videos_scored} videos scored · ${Object.keys(R.formats).length} formats · ${R.sources.filter(s=>s.ok).length} of ${R.sources.length} sources passed`;
show(TABS.some(t=>t[0]===location.hash.slice(1))?location.hash.slice(1):TABS[0][0]);
"""


def build():
    with open(os.path.join(OUT, "report.json"), encoding="utf8") as f:
        raw = f.read()
    data = raw.replace("</", "<\\/")
    digest = hashlib.sha256(raw.encode("utf8")).hexdigest()
    html = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<meta name=\"report-sha256\" content=\"{digest}\"><title>Hot now</title><style>{CSS}</style></head><body>"
            "<header><span id=\"bug\"></span><h1>Hot <span>now</span></h1><div class=\"sub\" id=\"sub\"></div></header><div id=pf></div><nav></nav><main></main>"
            "<dialog id=\"dlg\" onclick=\"if(event.target===this)shut()\"></dialog>"
            f"<script type=\"application/json\" id=\"data\">{data}</script>{bugreport.script()}<script>{JS}</script></body></html>")
    path = os.path.join(OUT, "hot-now.html")
    with open(path, "w", encoding="utf8") as f:
        f.write(html)
    return path
