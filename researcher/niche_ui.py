"""The research page as plain text: styles, markup and script. niche_page.py fills in the data.

The icons and the font are inside the page, so it needs no other file and no other site to draw itself.
"""
import base64
import json
import os

from .niche_icons import ICONS

_FONT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "figtree-latin.woff2")


def _font_face() -> str:
    """Figtree (SIL Open Font License 1.1) as a data address. Without the file the page uses the system font."""
    try:
        with open(_FONT, "rb") as fh:
            data = base64.b64encode(fh.read()).decode("ascii")
    except OSError:
        return ""
    return "@font-face{font-family:Figtree;font-weight:300 900;font-display:swap;src:url(data:font/woff2;base64," + data + ") format('woff2')}\n"


def _svg(name: str) -> str:
    return '<svg viewBox="0 0 24 24" aria-hidden="true">' + ICONS[name] + "</svg>"


CSS = _font_face() + r"""
:root{
  --btn-radius:0px;
  --chip-radius:0px;
  --bg:#f6f7fb;
  --grid:rgba(21,24,36,0.045);
  --surface:#ffffff;
  --surface-2:#edf0f7;
  --glass:rgba(255,255,255,0.82);
  --ink:#151824;
  --ink-2:#3a4056;
  --mut:#5d647a;
  --line:#dfe3ec;
  --line-strong:#a9b3cb;
  --pri-top:#3a5cf0;
  --pri-bot:#274ae8;
  --pri-border:#1f3fd0;
  --pri-ink:#ffffff;
  --sec-top:#ffffff;
  --sec-bot:#f0f2f8;
  --sec-border:#cfd5e3;
  --edge:#838ca6;
  --on-bg:#151824;
  --on-ink:#ffffff;
  --blue:#315cf5;
  --blue-ink:#2448d8;
  --ok:#15805d;
  --warm:#b4530f;
  --bad:#c53642;
  --off:#cfd5e3;
  --cover:#151824;
  --cover-ink:#ffffff;
  --cover-mut:#dce4ff;
  --cover-chip:rgba(13,15,24,0.66);
  --scrim:rgba(9,11,19,0.86);
  --shine:rgba(220,228,255,0.34);
  --high:inset 0 1px 0 rgba(255,255,255,0.7);
  --gel:0 1px 2px rgba(21,24,36,0.16), inset 0 1px 0 rgba(255,255,255,0.28);
  --focus:#315cf5;
  --sans:Figtree,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
}
:root[data-theme="dark"]{
  --bg:#0a0c13;
  --grid:rgba(169,185,255,0.045);
  --surface:#11141e;
  --surface-2:#1a1e2c;
  --glass:rgba(10,12,19,0.80);
  --ink:#f3f5fc;
  --ink-2:#c3c9dc;
  --mut:#949cb4;
  --line:#222738;
  --line-strong:#4a5472;
  --pri-top:#3a5cf0;
  --pri-bot:#274ae8;
  --pri-border:#6684ff;
  --pri-ink:#ffffff;
  --sec-top:#1f2434;
  --sec-bot:#161a27;
  --sec-border:#2f3650;
  --edge:#667094;
  --on-bg:#dce4ff;
  --on-ink:#10131d;
  --blue:#5c7cff;
  --blue-ink:#a9b9ff;
  --ok:#4fd0a0;
  --warm:#ff9d5c;
  --bad:#ff8791;
  --off:#2c334a;
  --cover:#070910;
  --high:inset 0 1px 0 rgba(220,228,255,0.07);
  --gel:0 1px 2px rgba(0,0,0,0.5), inset 0 1px 0 rgba(255,255,255,0.14);
  --focus:#a9b9ff;
}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background-color:var(--bg);color:var(--ink);font:14px/1.45 var(--sans);-webkit-font-smoothing:antialiased}
[hidden],.btn[hidden]{display:none}
html{height:100%}
body{min-height:100%;background-image:linear-gradient(var(--grid) 1px,transparent 1px),linear-gradient(90deg,var(--grid) 1px,transparent 1px);background-size:32px 32px}
a{color:inherit;text-decoration:none}
button,input,select{font:inherit;color:inherit}
h1,h2,h3,p,ol,dl,dd{margin:0;padding:0}
svg{width:16px;height:16px;flex:none;display:block;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
[hidden]{display:none}
.sr{position:absolute;width:1px;height:1px;margin:-1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}

/* Controls */
.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:36px;padding:0 12px;border:1px solid transparent;border-radius:var(--btn-radius);font-weight:600;line-height:1.2;white-space:nowrap;cursor:pointer;background:none;transition:transform .12s, opacity .15s}
.btn-pri{background:linear-gradient(180deg,var(--pri-top),var(--pri-bot));color:var(--pri-ink);border-color:var(--pri-border);box-shadow:var(--gel)}
.btn-sec{background:linear-gradient(180deg,var(--sec-top),var(--sec-bot));border-color:var(--sec-border);box-shadow:var(--gel)}
.btn-ghost{color:var(--mut)}
.btn-ghost.on{color:var(--ink)}
.icon{width:36px;padding:0}
.btn:hover:not(:disabled),.pick label:hover,.more summary:hover{transform:scale(1.02);outline:1px solid var(--line-strong);outline-offset:0}
.btn:active:not(:disabled){transform:scale(0.99)}
.btn:disabled{opacity:.45;cursor:not-allowed}
.btn:focus-visible,.inp:focus-visible,.more summary:focus-visible,.pick input:focus-visible + label{outline:2px solid var(--focus);outline-offset:2px}
.inp{height:36px;min-width:0;padding:0 10px;border:1px solid var(--edge);border-radius:var(--btn-radius);background:var(--surface);color:var(--ink)}
.inp::placeholder{color:var(--mut)}

/* Top bar */
.top{position:sticky;top:0;z-index:10;display:flex;align-items:center;gap:4px 20px;padding:0 24px;min-height:60px;background:var(--glass);border-bottom:1px solid var(--line);-webkit-backdrop-filter:blur(18px) saturate(1.4);backdrop-filter:blur(18px) saturate(1.4)}
.brand{display:flex;align-items:center;gap:8px;font-size:16px;font-weight:750;letter-spacing:-.02em;white-space:nowrap}
.brand svg{width:22px;height:26px;stroke:none}
.brand i{width:4px;height:4px;background:var(--blue);margin:10px 0 0 -5px}
.jobs{display:flex;align-self:stretch}
.jobs .btn{height:auto;padding:0 14px;box-shadow:none}
.jobs .on{box-shadow:inset 0 -2px 0 var(--blue)}
.jobs .on svg{color:var(--blue)}
.bar{display:flex;align-items:center;gap:8px;margin-left:auto}
.tools{display:flex}
.seg,.pick{display:flex;border:1px solid var(--edge);background:var(--surface)}
.seg .btn{min-height:32px;padding:0 9px;color:var(--mut);font-variant-numeric:tabular-nums}
.seg .btn svg{display:none}
.seg .btn.on,.pick input:checked + label{background:var(--on-bg);color:var(--on-ink)}
.pick{position:relative}
.pick input{position:absolute;opacity:0;width:1px;height:1px}
.pick label{display:grid;place-items:center;width:34px;height:32px;color:var(--mut);cursor:pointer;transition:transform .12s, opacity .15s}
.pick svg{width:15px;height:15px}
.more{position:relative}
.more summary{display:grid;place-items:center;width:36px;height:34px;border:1px solid var(--edge);background:var(--surface);cursor:pointer;list-style:none;transition:transform .12s, opacity .15s}
.more summary::-webkit-details-marker{display:none}
.more .set{box-shadow:inset 0 -2px 0 var(--blue)}
.panel{position:absolute;right:0;top:42px;width:240px;padding:16px;display:grid;gap:12px;background:var(--surface);border:1px solid var(--line-strong);box-shadow:0 16px 40px rgba(9,11,19,0.24)}
.panel label{display:grid;gap:4px;font-size:12px;font-weight:600;color:var(--mut)}
.panel .sel{width:100%;height:36px;padding:0 8px;border:1px solid var(--edge);border-radius:var(--btn-radius);background:var(--surface);color:var(--ink);font:inherit;font-size:13px}
.panel .sel:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.count{color:var(--mut);white-space:nowrap}
.count b{color:var(--ink);font-variant-numeric:tabular-nums}
.note{display:grid;place-items:center;color:var(--warm)}

.wrap{max-width:1680px;margin:0 auto;padding:12px 24px 64px}
.topics{display:flex;flex-wrap:wrap;gap:4px;margin:0 -4px 12px;padding:4px}
.topics .btn{min-height:32px;padding:0 10px;font-size:13px;gap:6px}
.topics .on{background:var(--on-bg);color:var(--on-ink)}
.topics svg{width:15px;height:15px}

/* A video. A click opens it. */
.vid{position:relative;display:block;width:100%;aspect-ratio:9 / 16;padding:0;overflow:hidden;border:0;border-radius:var(--btn-radius);background:var(--cover);color:var(--cover-ink);text-align:left;cursor:pointer;transition:transform .12s, opacity .15s}
.vid:hover{transform:scale(1.02);outline:1px solid var(--line-strong);z-index:3}
.vid:active{transform:scale(0.99)}
.vid:focus-visible{outline:2px solid var(--focus);outline-offset:2px;z-index:3}
.vid img{width:100%;height:100%;object-fit:cover;display:block}
.vid::before{content:"";position:absolute;inset:0;background:linear-gradient(180deg,transparent 58%,var(--scrim) 100%)}
.vid::after{content:"";position:absolute;inset:0;background:linear-gradient(115deg,transparent 40%,var(--shine) 50%,transparent 60%);transform:translateX(-100%)}
.vid:hover::after{transform:translateX(100%);transition:transform .7s}
.vid iframe{position:absolute;inset:0;width:100%;height:100%;border:0;pointer-events:none}
.ph{position:absolute;inset:0;display:none;place-items:center;color:var(--cover-mut);opacity:.5}
.ph svg{width:28px;height:28px;stroke-width:1.5}
.no-img .ph{display:grid}
.no-img img{display:none}
.v-top{position:absolute;z-index:1;top:8px;left:8px;display:flex;align-items:center;gap:5px;padding:3px 6px;background:var(--cover-chip);font-size:12px;font-weight:600;line-height:1.3;white-space:nowrap}
.v-top svg{width:11px;height:11px}
.v-bot{position:absolute;z-index:1;left:10px;right:10px;bottom:9px;display:grid;gap:1px}
.v-bot b{font-size:20px;font-weight:750;line-height:1.1;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.v-bot span{font-size:12px;color:var(--cover-mut);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.boost{position:absolute;z-index:1;top:8px;right:8px;display:flex;align-items:center;gap:3px;padding:3px 6px;background:var(--pri-bot);font-size:12px;font-weight:700;line-height:1.3}
.boost svg{width:12px;height:12px}
.strip{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:2px;background:var(--surface-2)}
/* One or two covers fill the row at the same height as three. */
:not(.hero) > .strip:has(> :nth-child(2):last-child){grid-template-columns:repeat(2,minmax(0,1fr))}
:not(.hero) > .strip:has(> :nth-child(2):last-child) .vid{aspect-ratio:27 / 32}
:not(.hero) > .strip:has(> :only-child){grid-template-columns:minmax(0,1fr)}
:not(.hero) > .strip:has(> :only-child) .vid{aspect-ratio:27 / 16}

/* Film Format */
.group{display:flex;align-items:center;gap:8px;margin:32px 0 12px}
.group:first-child{margin-top:0}
.group h2{font-size:16px;font-weight:700}
.group svg{width:18px;height:18px;color:var(--ok)}
.group.idea svg{color:var(--mut)}
.group p{font-size:13px;color:var(--mut)}
.fgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,320px),1fr));gap:16px}
.fcard{position:relative;display:flex;flex-direction:column;background:var(--surface);border:1px solid var(--line);box-shadow:var(--high)}
.fcard .vid{z-index:2}
.fcard .vid:hover,.fcard .vid:focus-visible{z-index:3}
.f-in{flex:1;display:flex;flex-direction:column;gap:10px;padding:14px 16px 16px}
.f-title{font-size:16px;font-weight:700;letter-spacing:-.01em;line-height:1.3;text-wrap:balance}
.f-hook{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;font-size:13px;color:var(--mut)}
.f-row{display:flex;align-items:center;flex-wrap:wrap;gap:8px 14px;margin-top:auto;padding-top:4px}
/* The button covers the card, so a click anywhere but on a video opens the format. */
.hit{position:absolute;inset:0;z-index:1;width:100%;padding:0;border:0;background:none;cursor:pointer}
.hit svg{position:absolute;right:16px;bottom:18px;color:var(--mut)}
.hit:hover{outline:1px solid var(--line-strong)}
.hit:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.nums{display:flex;gap:8px 28px}
.nums div{display:grid;gap:0}
.nums dt{display:flex;align-items:center;gap:5px;font-size:12px;color:var(--mut)}
.nums dt svg{width:13px;height:13px}
.nums dd{font-size:20px;font-weight:750;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.nums .one{display:flex;flex-direction:row-reverse;align-items:baseline;gap:5px}
.one dd{font-size:16px}
.chip{display:inline-flex;align-items:center;gap:6px;border-radius:var(--chip-radius);font-size:13px;font-weight:600;color:var(--ink-2);white-space:nowrap}
.chip svg{width:14px;height:14px}
.lv-emerging{color:var(--ok)}
.lv-active{color:var(--blue-ink)}
.lv-crowded{color:var(--warm)}
.lv-saturated{color:var(--bad)}
.chip .bars{fill:currentColor;stroke:none}
.bars .off{fill:var(--off)}
.proof{display:grid;gap:6px}
.proof p{font-size:13px;color:var(--ink-2)}
.proof p b{color:var(--ink);font-variant-numeric:tabular-nums}
.dots{width:auto;height:7px;max-width:100%;justify-self:start}
.dots,.meter,.rhythm svg{stroke:none}
.d-on,.m-ok{fill:var(--ok)}
.d-off,.m-track{fill:var(--off)}
.idea .d-on,.m-alt{fill:var(--line-strong)}
.m-ink{fill:var(--ink)}
.m-blue{fill:var(--blue)}
.m-line{stroke:var(--ink);stroke-width:2}
.meter{width:100%;height:8px}
.why{display:flex;align-items:center;gap:6px;font-size:13px;color:var(--mut)}
.why svg{width:14px;height:14px}

/* The best format is open from the start */
.hero{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.1fr);margin-bottom:16px}
.hero .strip{position:relative;z-index:2;align-content:center;pointer-events:none;gap:12px;padding:20px;perspective:1100px;background:radial-gradient(90% 90% at 50% 0,var(--surface-2),transparent)}
.hero .vid{pointer-events:auto;box-shadow:0 14px 30px rgba(9,11,19,0.26)}
.hero .vid:nth-child(1){transform:rotateY(5deg)}
.hero .vid:nth-child(3){transform:rotateY(-5deg)}
.hero .vid:nth-child(n):hover{transform:scale(1.02)}
.hero .v-bot b{font-size:28px}
.hero .f-in{gap:18px;padding:24px 28px;justify-content:center}
.hero .f-title{font-size:28px;font-weight:750;letter-spacing:-.03em;line-height:1.12}
.hero .f-hook{-webkit-line-clamp:3;font-size:16px;color:var(--ink-2)}
.hero .f-row{margin:0;padding:0}
.hero .f-tag{display:flex;align-items:center;justify-content:space-between;gap:12px;font-size:13px;font-weight:700}
.hero .f-tag > span:first-child{display:flex;align-items:center;gap:6px;color:var(--blue-ink)}
.beats{list-style:none;counter-reset:beat;display:grid}
.beats li{counter-increment:beat;position:relative;padding:0 0 12px 36px;font-size:14px;line-height:1.45;color:var(--ink-2)}
.beats li::before{content:counter(beat);position:absolute;left:0;top:-1px;width:22px;height:22px;display:grid;place-items:center;background:var(--surface-2);color:var(--ink);font-size:12px;font-weight:750}
.beats li::after{content:"";position:absolute;left:11px;top:24px;bottom:4px;width:1px;background:var(--line-strong)}
.beats li:last-child{padding-bottom:0}
.beats li:last-child::after{display:none}
.pay{display:flex;gap:14px;font-size:14px;font-weight:600}
.pay svg{width:22px;color:var(--ok);margin-top:2px}

/* Edit Style */
.intake{display:grid;gap:8px;margin-bottom:20px}
.tiles{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px}
.tile{border-color:var(--edge);flex-direction:column;gap:8px;min-height:92px;padding:12px 8px;white-space:normal;text-align:center}
.tile svg{width:26px;height:26px;stroke-width:1.6;color:var(--blue-ink)}
.tile.on{background:var(--on-bg);color:var(--on-ink)}
.tile.on svg{color:inherit}
.ask{display:grid;grid-template-columns:minmax(0,1fr) 128px 148px auto;gap:8px}
.fld{position:relative;display:grid}
.fld > svg{position:absolute;left:11px;top:10px;color:var(--mut);pointer-events:none}
.fld .inp{padding-left:35px;width:100%}
.elist{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,400px),1fr));gap:16px}
.elist > .count{grid-column:1 / -1;white-space:normal}
.ecard{display:flex;flex-direction:column;background:var(--surface);border:1px solid var(--line);box-shadow:var(--high)}
.e-in{display:flex;flex-direction:column;gap:14px;padding:16px;min-width:0}
.e-in h2{font-size:16px;font-weight:700;letter-spacing:-.01em;line-height:1.3}
.e-tag{display:flex;align-items:center;gap:6px;font-size:13px;font-weight:700;color:var(--blue-ink)}
.e-tag svg{width:16px;height:16px}
.e-meta{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:13px;color:var(--mut)}
.e-meta > span{display:flex;align-items:center;gap:5px}
.e-meta svg{width:14px;height:14px}
.rhythm{display:grid;gap:5px}
.rhythm svg{width:100%;height:24px}
.rhythm p{display:flex;justify-content:space-between;font-size:12px;color:var(--mut);font-variant-numeric:tabular-nums}
.recipe{list-style:none;display:grid;gap:10px}
.recipe li{display:grid;grid-template-columns:18px minmax(0,1fr);gap:10px;font-size:13px;line-height:1.4;color:var(--ink-2)}
.recipe svg{margin-top:1px;color:var(--blue-ink)}
.e-in .btn,.d-in .btn-copy{margin-top:auto;justify-self:start;align-self:start}
.ecard{scroll-margin-top:128px}
.ecard.found{outline:2px solid var(--focus);outline-offset:2px}

/* Recent Videos */
.wall{display:grid;grid-template-columns:repeat(auto-fill,minmax(168px,1fr));gap:16px 8px}
.cell{min-width:0;display:grid;gap:6px;align-content:start}
.cell p{font-size:13px;color:var(--ink-2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.empty{display:grid;justify-items:center;gap:4px;padding:64px 24px;border:1px dashed var(--line-strong);background:var(--surface);text-align:center;color:var(--mut)}
.empty svg{width:28px;height:28px;margin-bottom:8px;stroke-width:1.5}
.empty b{font-size:16px;color:var(--ink)}
.empty .btn{margin-top:12px}
.empty .btn svg{width:16px;height:16px;margin:0;stroke-width:2}

/* Side panel */
.backdrop{position:fixed;inset:0;z-index:20;display:none;background:var(--scrim);opacity:.62}
.backdrop.open{display:block}
.drawer{position:fixed;inset:0 0 0 auto;z-index:30;display:none;flex-direction:column;width:640px;max-width:100%;overflow-y:auto;background:var(--surface);border-left:1px solid var(--line-strong)}
.drawer.open{display:flex}
.d-bar{order:-1;position:sticky;top:0;z-index:4;display:flex;justify-content:flex-end;gap:4px;padding:8px 12px;background:var(--glass);border-bottom:1px solid var(--line);-webkit-backdrop-filter:blur(18px);backdrop-filter:blur(18px)}
.d-bar .btn:first-child:not(:last-child){margin-right:auto}
.d-in{display:grid;gap:22px;padding:20px 24px 32px}
.d-title{font-size:20px;font-weight:750;letter-spacing:-.02em;line-height:1.25;overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;overflow:hidden}
.d-in h3{display:flex;align-items:center;gap:7px;margin-bottom:8px;font-size:13px;font-weight:700;color:var(--mut)}
.d-in section p{color:var(--ink-2)}
.d-in section p + p,.d-in section p + ol,.d-in section ol + p{margin-top:12px}
.d-in section b,.d-by b{color:var(--ink)}
.links{display:flex;flex-wrap:wrap;gap:8px}
.clips{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}
.clip{position:relative}
.clip .btn{position:absolute;z-index:4;right:6px;top:6px;width:30px;min-height:30px;padding:0}
.clip .v-bot b{font-size:16px}
.parts{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:8px 14px;align-items:center;margin-top:12px;font-size:13px;color:var(--ink-2)}
.d-vid{display:grid;grid-template-columns:304px minmax(0,1fr);gap:24px;padding:20px 24px 32px;align-items:start}
.d-side{display:grid;gap:18px;min-width:0}
.d-play{order:-1;position:relative;aspect-ratio:9 / 16;overflow:hidden;background:var(--cover);color:var(--cover-ink)}
.d-play img,.d-play iframe{position:absolute;inset:0;width:100%;height:100%;border:0;object-fit:cover}
.d-play.tall{aspect-ratio:304 / 620}
.d-by{display:grid;gap:4px;font-size:14px;color:var(--ink-2)}
.d-by span{display:flex;align-items:center;gap:7px;min-width:0;overflow-wrap:anywhere}
.d-by svg{color:var(--mut)}
.btn-open{width:100%;min-height:48px;font-size:16px;font-weight:700}
.quote{border-left:2px solid var(--blue);padding-left:12px}

/* Search more & refine */
.refine-bar{display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:8px;margin-bottom:14px;padding:10px;background:var(--surface);border:1px solid var(--line)}
.refine-bar .fld .inp{padding-left:34px}
.sm-trigger{height:32px;padding:0 12px;font-size:13px}
.sm-head{display:grid;gap:4px}
.sm-head p{color:var(--mut);font-size:13px}
.sm-ta{min-height:68px;height:auto;padding:10px 12px;resize:vertical;line-height:1.45}
.sm-actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.sm-box{display:grid;gap:10px;padding:14px;background:var(--bg);border:1px solid var(--line)}
.sm-strip{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:10px 12px;background:var(--surface-2);border:1px solid var(--line);font-size:13px;color:var(--ink-2)}
.sm-strip > span{display:flex;align-items:center;gap:8px;min-width:0;flex:1}
.sm-strip.ok > span svg{color:var(--ok)}
.sm-note{font-size:13px;color:var(--mut)}
.sm-msg{padding:10px 12px;border:1px solid var(--line-strong);background:var(--surface-2);font-size:13px;color:var(--ink)}
.sm-msg.bad{border-color:var(--bad);color:var(--bad)}
.sm-msg.ok{border-color:var(--ok);color:var(--ok)}
.sm-list{display:grid;border:1px solid var(--line);background:var(--surface);max-height:280px;overflow:auto}
.sm-row{display:flex;align-items:flex-start;gap:10px;padding:10px 12px;border-top:1px solid var(--line)}
.sm-row:first-child{border-top:0}
.sm-chk{margin-top:8px;width:15px;height:15px;accent-color:var(--blue);cursor:pointer;flex:none}
.app-logo{position:relative;flex:0 0 32px;width:32px;height:32px;border:1px solid var(--line);background:var(--surface-2);display:grid;place-items:center;overflow:hidden;font-size:11px;font-weight:750;color:var(--ink);letter-spacing:.03em;text-transform:uppercase}
.app-logo img{width:100%;height:100%;object-fit:cover;display:block}
.app-logo .app-fb{display:none}
.app-logo.no-img .app-fb{display:grid;place-items:center}
.sm-grow{flex:1;min-width:0;display:grid;gap:3px}
.sm-name{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:14px;font-weight:700;color:var(--ink)}
.sm-desc{font-size:12px;color:var(--mut);overflow-wrap:anywhere}
.sm-row-acts{display:flex;gap:6px;flex:none;align-items:center}
.sm-row-acts .btn{height:30px;padding:0 9px;font-size:12px}
.sm-gh{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px}
.sm-log{background:var(--bg);border:1px solid var(--line);padding:10px 12px;font-size:12px;line-height:1.45;color:var(--ink-2);max-height:180px;overflow:auto;white-space:pre-wrap;word-break:break-word;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.sm-foot{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding-top:12px;border-top:1px solid var(--line)}
.q-chip{display:inline-flex;align-items:center;gap:6px;height:28px;padding:0 8px;border:1px solid var(--blue);background:var(--surface-2);color:var(--blue-ink);font-size:12px;font-weight:650;max-width:220px}
.q-chip span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

@media (max-width:1240px){
  .top{flex-wrap:wrap;padding:0 16px}
  .jobs{min-height:52px}
  .tools{margin-left:auto}
  .bar{order:9;width:100%;margin:0;padding-bottom:10px}
  .bar .count:last-child{margin-left:auto}
  .wrap{padding:12px 16px 48px}
  .hero .strip{padding:16px 0 16px 16px;gap:8px}
  .hero .f-in{padding:20px;gap:14px}
  .hero .f-title{font-size:20px}
  .hero .v-bot b{font-size:20px}
}
@media (max-width:860px){
  .hero{grid-template-columns:minmax(0,1fr)}
  .hero .strip{padding:16px}
  .tiles{grid-template-columns:repeat(3,minmax(0,1fr))}
  .ask{grid-template-columns:1fr 1fr}
  .ask .fld:first-child{grid-column:1 / -1}
  .ask .btn{grid-column:1 / -1}
}
@media (max-width:640px){
  .topics{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;padding-right:40px;-webkit-mask-image:linear-gradient(90deg,black calc(100% - 48px),transparent);mask-image:linear-gradient(90deg,black calc(100% - 48px),transparent)}
  .topics::-webkit-scrollbar{display:none}
  .top{padding:0 12px;gap:0 12px}
  .brand{min-height:48px}
  .jobs{order:5;width:100%;min-height:44px}
  .jobs .btn{flex:1;padding:0 4px;font-size:13px;gap:6px}
  .bar{gap:6px}
  .seg .btn{padding:0 7px}
  .pick label{width:31px}
  .bar .count{display:none}
  .refine-bar{grid-template-columns:1fr 1fr}
  .refine-bar .fld{grid-column:1 / -1}
  .sm-trigger span{display:none}
  .wrap{padding:8px 12px 40px}
  .hero .strip{padding:12px;gap:8px}
  .hero .f-in{padding:16px}
  .hero .f-title{font-size:20px}
  .hero .v-bot b{font-size:20px}
  .nums{gap:8px 20px}
  .wall{grid-template-columns:repeat(2,minmax(0,1fr))}
  .d-in,.d-vid{padding:16px}
  .d-vid{grid-template-columns:minmax(0,1fr)}
  .d-play{width:min(100%,304px);margin:0 auto}
  .clips{grid-template-columns:repeat(3,minmax(0,1fr))}
}
@media (prefers-reduced-motion:reduce){
  .btn,.vid,.pick label,.more summary{transition:none}
  .btn:hover:not(:disabled),.btn:active:not(:disabled),.vid:hover,.vid:active,.hero .vid:nth-child(n):hover,.pick label:hover,.more summary:hover{transform:none}
  .vid::after{display:none}
}
"""

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<link rel="icon" href="data:,">
<style>__CSS__</style>
</head>
<body>
<header class="top">
  <div class="brand"><svg viewBox="0 0 122 140" aria-hidden="true"><path d="M18 4 H66 C98 4 119 26 119 56 C119 86 98 108 66 108 H50 V136 H18 Z" fill="currentColor"/><g transform="translate(69.5 56) rotate(-8)"><path d="M-30 0 Q0 -44.6 30 0 Q0 44.6 -30 0Z" fill="#f6f7fb"/><circle cx="7" cy="-5" r="15" fill="#315cf5"/><circle cx="7" cy="-5" r="7.9" fill="#090a0d"/><circle cx="11.3" cy="-9.5" r="2.8" fill="#fff"/></g></svg><span>Organic Research</span><i></i></div>
  <nav class="jobs" id="jobs" aria-label="What do you need"></nav>
  <div class="bar" id="bar"></div>
  <div class="tools">
    <button type="button" class="btn btn-pri sm-trigger" id="btn-search-more" data-act="search-more">__SEARCH__<span>Search more</span></button>
    <a class="btn btn-ghost icon" id="hot-now" href="/hot-now.html" title="Hot now" aria-label="Hot now" hidden>__HOT__</a>
    <button type="button" class="btn btn-ghost icon" id="btn-theme" data-act="theme"><svg viewBox="0 0 24 24"></svg></button>
  </div>
</header>
<main class="wrap">
  <h1 class="sr" id="page-title"></h1>
  <form class="refine-bar" id="refine-form" role="search" aria-label="Refine search or search more">
    <div class="fld">__SEARCH__<label class="sr" for="q-refine">Refine search or enter a topic to search more</label><input class="inp" id="q-refine" name="q" maxlength="240" autocomplete="off" placeholder="Refine search or describe a topic, app, or GitHub repo to search more..."></div>
    <button type="submit" class="btn btn-sec" id="btn-refine">__FILTER__<span>Refine</span></button>
    <button type="button" class="btn btn-pri" id="btn-open-search" data-act="search-more">__PLUS__<span>Search more</span></button>
  </form>
  <div class="topics" id="topics" role="group" aria-label="Topic"></div>
  <div id="intake"></div>
  <section id="results" aria-live="polite"></section>
</main>
<div class="backdrop" id="backdrop" data-act="close"></div>
<aside class="drawer" id="drawer" role="dialog" aria-modal="true" aria-label="Details"></aside>
<script>
const DATA = __DATA__;
__JS__
</script>
</body>
</html>""".replace("__HOT__", _svg("hot")).replace("__SEARCH__", _svg("search")).replace("__FILTER__", _svg("filter")).replace("__PLUS__", _svg("plus"))

JS = r"""
const $ = id => document.getElementById(id);
const E = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const NOW = Date.now() / 1000;
const num = v => v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null;
const big = n => { const v = num(n); if (v == null) return 'N/A'; if (v >= 1e6) return (v / 1e6).toFixed(1).replace(/\.0$/, '') + 'M'; if (v >= 1e3) return Math.round(v / 1e3) + 'K'; return String(Math.round(v)); };
const plural = (n, one, many) => (n ?? 'N/A') + ' ' + (n === 1 ? one : many || one + 's');
const PLAT = { youtube: 'YouTube', instagram: 'Instagram', tiktok: 'TikTok' };
const ICON = Object.fromEntries(Object.entries(__ICONS__).map(([k, p]) => [k, '<svg viewBox="0 0 24 24" aria-hidden="true">' + p + '</svg>']));
const LEVELS = {
  emerging: { label: 'Emerging' },
  active: { label: 'Active' },
  crowded: { label: 'Crowded' },
  saturated: { label: 'Saturated' },
};
const OPENS = { result_first: 'opens on the result', face_plus_headline: 'opens on a face with a headline', action_cold_open: 'opens mid action', split_compare: 'opens with both sides', screen_first: 'opens on the screen', montage_burst: 'opens with a burst of shots' };
const VIEWS = {
  film: { name: 'Film Format', small: 'What to shoot next', title: 'What to film' },
  edit: { name: 'Edit Style', small: 'I already have footage', title: 'How to edit your footage' },
  videos: { name: 'Recent Videos', small: 'Browse everything', title: 'Recent videos' },
};
const DEFAULTS = { days: DATA.default_days, topic: 'all', plat: 'all', crowd: 'all', arch: 'all', mode: 'all', sort: 'best', query: '' };
const state = { view: 'film', ...DEFAULTS, footage: null, about: '', seconds: '', speech: '', match: null, req: 0, lead: null, sent: '' };
let trail = [], opener = null;
/* True while the browser holds an entry for a panel that was closed on the page itself. */
let spare = Boolean(history.state && history.state.panel);
const sm = { data: null, loading: false, busy: '', msg: '', bad: false, ok: false, prompt: '', ghQ: '', ghRes: [], ghBusy: false, ghErr: '', log: [], running: false, done: false, poll: 0 };

/* Data */
function epoch(v) {
  if (v == null || v === '') return null;
  const n = num(v);
  if (n != null) return n > 1e12 ? n / 1000 : n > 0 ? n : null;
  const p = Date.parse(v);
  return Number.isFinite(p) ? p / 1000 : null;
}
const ageOf = v => v.ts == null ? Infinity : Math.max(0, (NOW - v.ts) / 86400);
function agoText(v) {
  const a = ageOf(v);
  if (!Number.isFinite(a)) return 'no date';
  if (a < 1) { const h = Math.round(a * 24); return h < 1 ? 'just now' : h + 'h ago'; }
  return Math.round(a) + 'd ago';
}
const safeUrl = u => /^https?:\/\//i.test(String(u || '')) ? String(u) : '';
const handle = a => { const s = String(a || 'Unknown creator').trim(); return /\s/.test(s) || s.startsWith('@') ? s : '@' + s; };
const VID = new Map();
function addVideo(r) {
  if (!r || r.id == null) return null;
  const n = r.numbers || {}, id = String(r.id), old = VID.get(id) || {};
  const v = {
    id, platform: String(r.platform || old.platform || '').toLowerCase(), url: safeUrl(r.url) || old.url || '',
    author: r.author || r.creator || old.author || '', title: r.title || old.title || '', thumb: r.thumbnail_url || old.thumb || '',
    ts: epoch(r.published_at || r.upload_date || r.published_date) ?? old.ts ?? null, views: num(r.views ?? n.views) ?? old.views ?? null,
    times: num(r.outlier ?? n.outlier) ?? old.times ?? null, duration: num(r.duration) ?? old.duration ?? null,
    hook: r.hook_quote || old.hook || '', what: r.what_happens || old.what || '', topic: r.vertical || old.topic || 'general',
    type: r.content_type || old.type || '', footage: r.footage || old.footage || null, edit: r.edit || old.edit || null,
  };
  VID.set(id, v);
  return v;
}
/* A results file can hold text where a number belongs, so every number is read as a number before it reaches the page. */
const nums = (o, keys) => Object.assign({}, o, Object.fromEntries(keys.map(k => [k, num(o[k])])));
const cleanSat = s => s && typeof s === 'object' ? Object.assign(nums(s, ['score', 'videos', 'hits', 'creators', 'hit_creators', 'confidence', 'field_median_views']), { parts: nums(s.parts || {}, ['supply', 'entrants', 'decay', 'dilution']) }) : null;
const cleanStyle = s => Object.assign(nums(s, ['creator_count', 'median_views', 'typical_seconds', 'median_shot_seconds']), { mechanics: (s.mechanics || []).map(m => nums(m, ['support', 'of'])) });
const listOf = c => c.examples || c.episodes || c.videos || c.references || [];
/* A format without counted misses is never shown as proven, whatever its other numbers say. */
function cleanProof(e) {
  const p = e && typeof e === 'object' ? nums(e, ['checked', 'hits', 'misses', 'creators', 'hit_creators', 'ordinary_rate']) : {};
  const reasons = Array.isArray(p.reasons) ? p.reasons.map(String).filter(Boolean) : [];
  const proven = p.status === 'proven' && p.hits != null && p.checked != null;
  return Object.assign(p, { proven, reasons: proven || reasons.length ? reasons : ['the misses were not checked'] });
}
function normFormat(c, i) {
  const k = c.consistency || {}, bp = c.blueprint || {}, vids = listOf(c).map(addVideo).filter(Boolean);
  let hit = num(c.hit_rate_50k ?? c.hit_rate ?? k.hit_rate ?? k.hit_rate_pct);
  if (hit != null && hit > 1) hit /= 100;
  const label = String(c.format_label || c.title || c.name || c.format_key || 'Format');
  return {
    id: String(c.format_id || c.id || 'f' + i), label: label.replace(/\s*\([^)]*\)\s*$/, ''), arch: String(c.archetype || c.content_type || ''),
    beats: Array.isArray(bp.beats) ? bp.beats.map(String).filter(Boolean) : [], payoff: String(bp.payoff || ''), ev: cleanProof(c.evidence), place: i,
    mode: String(c.repeatability_mode || c.mode || ''), hook: bp.hook_template || c.hook_template || '', shoot: bp.visual_structure || c.visual_structure || '',
    sat: cleanSat(c.saturation), read: num(c.episode_count) ?? vids.length, score: num(c.opportunity_score) ?? 0,
    median: num(c.median_hit_views ?? c.median_views ?? k.median_views), hit, creators: num((c.saturation || {}).creators) ?? num(c.creator_count),
    topics: (c.verticals || []).map(v => v.key), vids: vids.map(v => v.id), key: c.format_key || '',
  };
}
const WIN = {};
for (const [d, w] of Object.entries(DATA.windows)) {
  const e = w.edit || {};
  (e.references || []).forEach(addVideo);
  WIN[d] = { formats: (w.formats || []).map(normFormat), styles: (e.styles || []).map(cleanStyle), types: e.footage_types || [] };
}
const PACKED = (DATA.videos || []).map(r => (addVideo(r) || {}).id).filter(Boolean);
const win = () => WIN[state.days] || WIN[DATA.default_days] || { formats: [], styles: [], types: [] };
const vid = id => VID.get(String(id));
const fresh = v => v && ageOf(v) <= state.days;
const onPlat = v => state.plat === 'all' || v.platform === state.plat;
const topicName = k => DATA.topics[k] || k;
const isCross = m => m.includes('cross') || m.includes('hybrid') || m === 'both' || m.includes('niche');
const isSeries = m => m.includes('single') || m.includes('hybrid') || m === 'both' || m.includes('series');

function queryTokens() {
  return String(state.query || '').toLowerCase().trim().split(/\s+/).filter(Boolean);
}
function textMatches(parts) {
  const toks = queryTokens();
  if (!toks.length) return true;
  const hay = parts.filter(Boolean).join(' ').toLowerCase();
  return toks.every(t => hay.includes(t));
}
function videoMatches(v) {
  return textMatches([v.title, v.author, v.hook, v.what, topicName(v.topic), v.platform, v.type]);
}
function formatMatches(f) {
  const vs = videosOf(f);
  return textMatches([f.label, f.hook, f.shoot, f.payoff, f.arch, ...f.beats, ...f.topics.map(topicName), ...vs.map(v => v.title + ' ' + v.author)]);
}
function styleMatches(s) {
  const vs = styleVideos(s);
  return textMatches([s.label, s.footage_type, ...(s.steps || []), ...(s.mechanics || []).map(m => m.label), ...vs.map(v => v.title + ' ' + v.author)]);
}

function videosOf(f) {
  const list = f.vids.map(vid).filter(v => fresh(v) && onPlat(v));
  return state.topic === 'all' ? list : list.filter(v => v.topic === state.topic).concat(list.filter(v => v.topic !== state.topic));
}
function formats(topic = state.topic) {
  const out = win().formats.filter(f => videosOf(f).length
    && (topic === 'all' || f.topics.includes(topic)) && (state.crowd === 'all' || (f.ev.proven && (f.sat || {}).level === state.crowd))
    && (state.arch === 'all' || f.arch === state.arch)
    && (state.mode === 'all' || (state.mode === 'cross' ? isCross(f.mode) : isSeries(f.mode)))
    && formatMatches(f));
  const by = { best: f => -f.score, views: f => -(f.median || 0), newest: f => Math.min(...videosOf(f).map(ageOf)), crowd: f => (f.sat || {}).score ?? 100 };
  const key = by[state.sort] || by.best;
  return out.sort((a, b) => b.ev.proven - a.ev.proven || (state.sort === 'best' && !a.ev.proven ? a.place - b.place : key(a) - key(b)));
}
function videos(topic = state.topic) {
  const seen = new Set(PACKED);
  win().formats.forEach(f => f.vids.forEach(i => seen.add(i)));
  const out = [...seen].map(vid).filter(v => fresh(v) && onPlat(v) && (topic === 'all' || v.topic === topic) && (state.arch === 'all' || v.type === state.arch) && videoMatches(v));
  const by = { best: v => -(v.views || 0), views: v => -(v.views || 0), newest: ageOf, times: v => -(v.times || 0) };
  const key = by[state.sort] || by.best;
  return out.sort((a, b) => key(a) - key(b));
}
const styleVideos = s => (s.reference_ids || []).map(vid).filter(v => fresh(v) && onPlat(v));
function styles(topic = state.topic) {
  return win().styles.filter(s => styleVideos(s).some(v => topic === 'all' || v.topic === topic) && styleMatches(s));
}


/* Pieces */
/* Plain text for each copy button that is on the page. */
const COPIES = {};
const copyButton = (id, text) => '<button type="button" class="btn btn-sec btn-copy" data-act="copy" data-id="' + E(id) + '">' + ICON.copy + '<span>' + text + '</span></button>';
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch (e) { /* a page opened as a file may have no clipboard */ }
  const t = document.createElement('textarea'), was = document.activeElement;
  t.value = text; t.className = 'sr'; document.body.appendChild(t); t.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
  t.remove(); if (was) was.focus({ preventScroll: true });
  return ok;
}
const sr = t => '<span class="sr">' + t + '</span>';
function thumbUrl(v) {
  if (v.thumb) return v.thumb;
  return v.platform === 'youtube' && v.id.startsWith('yt:') ? 'https://i.ytimg.com/vi/' + encodeURIComponent(v.id.slice(3)) + '/hqdefault.jpg' : '';
}
function picture(v) {
  const u = thumbUrl(v);
  return (u ? '<img src="' + E(u) + '" alt="" loading="lazy" data-yt="' + E(v.platform === 'youtube' ? v.id.slice(3) : '') + '">' : '') + '<span class="ph">' + ICON.img + '</span>';
}
const boost = v => v.times >= 3 ? '<span class="boost" title="' + Math.round(v.times) + ' times the usual views of this creator">' + ICON.hot + Math.round(v.times) + 'x usual' + sr(' for this creator') + '</span>' : '';
function videoTile(v, extra) {
  const label = 'Open ' + (v.title || 'video').slice(0, 80) + ' by ' + handle(v.author);
  return '<button type="button" class="vid' + (thumbUrl(v) ? '' : ' no-img') + '" data-act="video" data-id="' + E(v.id) + '" aria-label="' + E(label) + '">' + picture(v)
    + '<span class="v-top">' + (ICON[v.platform] || '') + '<span>' + E(agoText(v)) + '</span></span>' + (extra || '')
    + '<span class="v-bot"><b>' + big(v.views) + '</b><span>' + E(handle(v.author)) + '</span></span></button>';
}
function openLink(v, cls, text) {
  if (!v.url) return '<button type="button" class="btn ' + cls + '" disabled>' + ICON.play + '<span>Source link missing</span></button>';
  return '<a class="btn ' + cls + '" href="' + E(v.url) + '" target="_blank" rel="noopener noreferrer" data-source="' + E(v.id) + '">' + ICON.play + '<span>' + text + '</span></a>';
}
/* The address of the player of a platform. Only an id of the exact known form is put in an address, and only when the page has a web address of its own. */
function playerUrl(v, quiet) {
  if (!/^https?:$/.test(location.protocol)) return '';
  const id = v.id.slice(3);
  if (v.platform === 'youtube' && /^yt:[\w-]{11}$/.test(v.id)) return 'https://www.youtube-nocookie.com/embed/' + id + '?autoplay=1&playsinline=1&rel=0&loop=1&playlist=' + id + (quiet ? '&mute=1&controls=0' : '');
  if (v.platform === 'tiktok' && /^tt:\d{15,22}$/.test(v.id)) return 'https://www.tiktok.com/player/v1/' + id + '?autoplay=1&loop=1&rel=0&description=0&music_info=0' + (quiet ? '&muted=1&controls=0' : '');
  if (v.platform === 'instagram' && /^ig:[\w-]{5,20}$/.test(v.id) && !quiet) return 'https://www.instagram.com/p/' + id + '/embed/';
  return '';
}
const frame = (v, url) => '<iframe src="' + E(url) + '" title="' + E('Video by ' + handle(v.author)) + '" allow="autoplay; encrypted-media; fullscreen; picture-in-picture" referrerpolicy="strict-origin-when-cross-origin"></iframe>';
const barSvg = (share, cls, label) => '<svg class="meter" viewBox="0 0 100 8" preserveAspectRatio="none" role="img" aria-label="' + E(label) + '"><rect class="m-track" x="0" y="0" width="100" height="8"/><rect class="' + cls + '" x="0" y="0" width="' + Math.max(1, Math.min(100, share)) + '" height="8"/></svg>';
/* Four bars like a phone signal: more bars, more people already make it. */
function crowdBadge(sat) {
  const at = Object.keys(LEVELS).indexOf(sat && sat.level);
  if (at < 0) return '';
  const bars = [0, 1, 2, 3].map(i => '<rect' + (i > at ? ' class="off"' : '') + ' x="' + i * 6 + '" y="' + (15 - i * 5) + '" width="4" height="' + (7 + i * 5) + '"/>').join('');
  return '<span class="chip lv-' + sat.level + '" title="' + E('Crowding: ' + sat.why) + '"><svg class="bars" viewBox="0 0 24 24">' + bars + '</svg>' + LEVELS[sat.level].label + sr(Math.round(sat.score) + '/100') + '</span>';
}
/* One square for each video checked, filled when it passed 50K. Many videos become one bar. */
function dots(p) {
  if (p.checked > 48 || p.checked % 1 || p.hits % 1) return barSvg(100 * p.hits / p.checked, 'd-on', 'Share that passed 50K');
  let s = '';
  for (let i = 0; i < p.checked; i++) s += '<rect class="' + (i < p.hits ? 'd-on' : 'd-off') + '" x="' + i * 9 + '" y="0" width="7" height="7"/>';
  return '<svg class="dots" width="' + (p.checked * 9 - 2) + '" viewBox="0 0 ' + (p.checked * 9 - 2) + ' 7" preserveAspectRatio="xMinYMid meet" aria-hidden="true">' + s + '</svg>';
}
const counted = p => p.checked != null && p.hits != null && p.checked > 0;
function proofRow(f) {
  const p = f.ev;
  return (counted(p) ? '<div class="proof">' + dots(p) + '<p><b>' + p.hits + ' of ' + p.checked + '</b> videos checked passed 50K</p></div>' : '')
    + (p.proven ? '' : '<p class="why">' + ICON.info + '<span>' + E(p.reasons[0]) + '</span></p>');
}
/* The long form for the panel, with a line at what any video of the same platforms gets. */
function proofBlock(f) {
  const p = f.ev, any = p.ordinary_rate;
  if (!counted(p)) return '<div class="proof"><p>Not proven: ' + E(p.reasons[0] || '') + '.</p></div>';
  const share = 100 * p.hits / p.checked;
  const bar = '<svg class="meter" viewBox="0 0 100 8" preserveAspectRatio="none" role="img" aria-label="' + E(Math.round(share) + '% of the videos checked passed 50K' + (any == null ? '' : ', ' + Math.round(any * 100) + '% is ordinary'))
    + '"><rect class="m-track" x="0" y="0" width="100" height="8"/><rect class="' + (p.proven ? 'm-ok' : 'm-alt') + '" x="0" y="0" width="' + share.toFixed(2) + '" height="8"/>' + (any == null ? '' : '<path class="m-line" vector-effect="non-scaling-stroke" d="M' + (any * 100).toFixed(2) + ' 0V8"/>') + '</svg>';
  return '<div class="proof">' + bar + '<p><b>' + p.hits + ' of ' + p.checked + '</b> videos checked passed 50K' + (any == null ? '.' : '. For ordinary videos it is ' + Math.round(any * 100) + '%, the line on the bar.') + '</p>'
    + (p.proven ? '' : '<p>Not proven: ' + E(p.reasons[0]) + '.</p>') + '</div>';
}
/* The middle of every video of this kind, misses included. Unknown when misses were not checked. */
const typical = f => num((f.sat || {}).field_median_views);
const reachText = f => f.ev.misses > 0 && f.ev.hit_creators != null ? f.ev.hit_creators + ' of ' + (f.ev.creators ?? 'N/A') : 'N/A';
const typeName = f => DATA.archetype_labels[f.arch] || f.arch.replace(/_/g, ' ');
const empty = (head, text) => '<div class="empty">' + ICON.search + '<b>' + E(head) + '</b><span>' + E(text) + '</span>' + (filtered() ? '<button type="button" class="btn btn-sec" data-act="reset">' + ICON.reset + '<span>Clear filters</span></button>' : '') + '</div>';
const filtered = () => Object.keys(DEFAULTS).some(k => state[k] !== DEFAULTS[k]) || (state.view === 'edit' && Boolean(state.match || state.footage));
function staleHint() {
  const old = Math.floor((NOW - DATA.generated_ts) / 86400);
  return old >= 2 ? ' This research is ' + old + ' days old. Run python3 -m researcher refresh.' : ' Try a longer window or fewer filters.';
}

/* Film Format */
const formatBadge = f => f.ev.proven ? crowdBadge(f.sat) : '<span class="chip">Not proven yet</span>';
function filmSections(list) {
  const head = (cls, icon, title, sub) => '<div class="group ' + cls + '">' + ICON[icon] + '<h2>' + title + '</h2>' + (sub ? '<p>' + sub + '</p>' : '') + '</div>';
  const sure = list.filter(f => f.ev.proven), rest = list.filter(f => !f.ev.proven);
  return (sure.length ? head('', 'check', 'Proven', '') + heroCard(sure[0]) + (sure.length > 1 ? '<div class="fgrid">' + sure.slice(1).map(formatCard).join('') + '</div>' : '')
    : head('idea', 'search', 'Nothing proven here', 'Try a longer window or fewer filters.'))
    + (rest.length ? head('idea', 'flask', 'Not proven yet', 'Ideas to test') + '<div class="fgrid idea">' + rest.map(formatCard).join('') + '</div>' : '');
}
const openFormat = f => '<button type="button" class="hit" data-act="format" data-id="' + E(f.id) + '" aria-label="' + E('How to film it: ' + f.label) + '">' + ICON.arrow + '</button>';
const covers = f => '<div class="strip">' + videosOf(f).slice(0, 3).map(v => videoTile(v)).join('') + '</div>';
const quiet = f => sr(E(typeName(f)) + (f.topics.length ? ', ' + E(f.topics.map(topicName).join(', ')) : ''));
const numbers = f => [['play', 'Typical hit', big(f.median)], typical(f) == null ? ['users', 'Creators', f.creators ?? 'N/A'] : ['chart', 'Typical video', big(typical(f))], ['users', 'Creators past 50K', reachText(f)]];
const hookLine = f => f.hook ? '<p class="f-hook">' + sr('Hook: ') + E(f.hook) + '</p>' : '';
function formatCard(f) {
  const [hit, ...more] = numbers(f);
  return '<article class="fcard" data-format="' + E(f.id) + '">' + covers(f) + '<div class="f-in"><h3 class="f-title">' + E(f.label) + '</h3>' + quiet(f) + hookLine(f) + proofRow(f)
    + '<div class="f-row"><dl class="nums"><div class="one"><dt>' + hit[1] + '</dt><dd>' + hit[2] + '</dd></div>'
    + more.map(n => '<div class="sr"><dt>' + n[1] + '</dt><dd>' + n[2] + '</dd></div>').join('') + '</dl>' + (f.ev.proven ? formatBadge(f) : '<span class="chip sr">Not proven yet</span>') + '</div></div>' + openFormat(f) + '</article>';
}
/* The best format needs no click: its videos, its hook and every step are already open. */
function heroCard(f) {
  return '<article class="fcard hero" data-format="' + E(f.id) + '">' + covers(f) + '<div class="f-in"><div class="f-tag"><span>' + ICON.trophy + 'Film this next</span>' + formatBadge(f) + '</div><h3 class="f-title">' + E(f.label) + '</h3>' + quiet(f) + hookLine(f)
    + beatList(f) + '<dl class="nums">' + numbers(f).map(n => '<div><dt>' + ICON[n[0]] + n[1] + '</dt><dd>' + n[2] + '</dd></div>').join('') + '</dl>' + proofRow(f) + '</div>' + openFormat(f) + '</article>';
}
const beatList = f => f.beats.length ? '<ol class="beats">' + f.beats.map(b => '<li>' + E(b) + '</li>').join('') + '</ol>' : '';
function openFormatDrawer(id) {
  const f = win().formats.find(x => x.id === id);
  if (!f) return;
  const vs = videosOf(f), p = (f.sat || {}).parts || {};
  const rows = [['How many make it', p.supply], ['New creators', p.entrants], ['Views falling', p.decay], ['Creators who miss', p.dilution]].filter(r => num(r[1]) != null);
  const kinds = [...new Set(vs.map(v => v.footage).filter(Boolean))];
  const clip = v => '<div class="clip">' + videoTile(v) + (v.url ? '<a class="btn btn-sec" href="' + E(v.url) + '" target="_blank" rel="noopener noreferrer" data-source="' + E(v.id) + '" title="Open the source" aria-label="' + E('Open the source of ' + (v.title || 'this video')) + '">' + ICON.go + '</a>' : '') + '</div>';
  COPIES['format:' + f.id] = [f.label, f.hook && 'Hook: ' + f.hook, f.shoot && 'On screen: ' + f.shoot].concat(f.beats.map((b, i) => (i + 1) + '. ' + b), f.payoff && 'Payoff: ' + f.payoff, vs.slice(0, 3).map(v => v.url)).filter(Boolean).join('\n');
  paint('Film Format', '<div class="d-in"><div><h2 class="d-title">' + E(f.label) + '</h2>' + formatBadge(f) + '</div><div class="clips">' + vs.map(clip).join('') + '</div>'
    + '<section><h3>' + ICON.film + 'Film it</h3>' + (f.hook ? '<p><b>Hook:</b> ' + E(f.hook) + '</p>' : '') + (f.shoot ? '<p><b>On screen:</b> ' + E(f.shoot) + '</p>' : '')
      + beatList(f) + (f.payoff ? '<p><b>Payoff:</b> ' + E(f.payoff) + '</p>' : '') + '</section>' + copyButton('format:' + f.id, 'Copy the plan')
    + '<section><h3>' + ICON.target + 'Does it work</h3>' + proofBlock(f) + '</section>'
    + (f.sat && f.ev.proven ? '<section><h3>' + ICON.users + 'How crowded it is</h3><p>' + E(f.sat.why) + '</p><div class="parts">' + rows.map(r => '<span>' + r[0] + '</span>' + barSvg(r[1] * 100, 'm-blue', r[0] + ', ' + Math.round(r[1] * 100) + ' of 100') + '<b>' + (r[1] < 0.34 ? 'Low' : r[1] < 0.67 ? 'Medium' : 'High') + '</b>').join('') + '</div></section>' : '')
    + (kinds.length ? '<div class="links"><button type="button" class="btn btn-sec" data-act="go-edit" data-id="' + E(kinds[0]) + '">' + ICON.edit + '<span>Filmed it? Match an edit</span></button></div>' : '')
    + '</div>', { kind: 'format', id });
}

/* Edit Style */
/* The length of the cut, as edit_styles.edit_plan has it: all of the footage when it is about as long as the usual edit. */
const lengthOf = (usual, raw) => raw > 0 && (!usual || raw <= usual + 1) ? raw : usual;
const secondsText = (total, raw) => total === raw ? String(raw) : String(Math.round(total));
function rhythm(s, raw) {
  const usual = num(s.typical_seconds), total = lengthOf(usual, raw), shot = num(s.median_shot_seconds);
  if (!total || !shot) return '';
  const cad = (s.mechanics || []).find(m => m.key === 'cadence'), one = cad && cad.value === 'one take';
  const n = one ? 1 : Math.max(1, Math.min(60, Math.round(total / shot))), w = 100 / n, gap = n > 1 ? Math.min(0.6, w * 0.15) : 0;
  let bars = '';
  for (let i = 0; i < n; i++) bars += '<rect class="' + (i % 2 ? 'm-alt' : 'm-ink') + '" x="' + (i * w).toFixed(2) + '" y="0" width="' + (w - gap).toFixed(2) + '" height="17"/>';
  bars += '<rect class="m-blue" x="0" y="20" width="' + Math.min(100, 300 / total).toFixed(2) + '" height="4"/>';
  return '<div class="rhythm"><svg viewBox="0 0 100 24" preserveAspectRatio="none" role="img" aria-label="' + E((one ? 'One shot, no cuts' : 'About ' + n + ' shots in ' + secondsText(total, raw) + ' seconds') + '. The first 3 seconds are marked') + '">' + bars + '</svg><p><span>' + (one ? 'One shot' : plural(n, 'shot')) + '</span><span>' + secondsText(total, raw) + 's</span></p></div>';
}
function styleCard(s, m, tag) {
  const all = m ? m.vids : styleVideos(s), vs = state.topic === 'all' ? all : all.filter(v => v.topic === state.topic);
  const whole = (s.reference_ids || []).map(vid).filter(fresh).length, lead = vs.findIndex(v => v.id === state.lead);
  if (lead > 0) vs.unshift(vs.splice(lead, 1)[0]);
  const support = Object.fromEntries((s.mechanics || []).map(x => [x.key, x]));
  const steps = m ? m.plan.steps : (s.mechanics || []);
  const cap = t => t.charAt(0).toUpperCase() + t.slice(1);
  const proven = m && m.proven != null ? m.proven : s.proven;
  const why = m ? '<span>' + E(m.reasons.map(cap).join('. ')) + '.</span>'
    : '<span>' + (ICON[s.footage] || '') + E(DATA.footage[s.footage] || s.footage) + '</span><span title="Median views">' + ICON.play + big(s.median_views) + sr(' median views') + '</span>';
  const who = proven ? (m ? '' : '<span title="Creators who edit like this">' + ICON.users + plural(s.creator_count, 'creator') + '</span>') : '<span>' + ICON.flask + 'One creator so far</span>';
  const line = x => { const k = support[x.key], n = k && k.of ? k.support + ' of ' + k.of + (k.of === 1 ? ' clip' : ' clips') : ''; return '<li title="' + E(x.label + (n ? ', ' + n : '')) + '">' + (ICON[x.key] || ICON.arrow) + '<span>' + sr(E(x.label) + ': ') + E(x.step) + sr(n) + '</span></li>'; };
  COPIES['style:' + s.style_id] = [s.label].concat(steps.map(x => x.label + ': ' + x.step), vs.slice(0, 3).map(v => v.url).filter(Boolean)).join('\n');
  return '<article class="ecard" data-style="' + E(s.style_id) + '"><div class="strip">' + vs.slice(0, 3).map(v => videoTile(v)).join('') + '</div><div class="e-in">' + (tag ? '<p class="e-tag">' + ICON.trophy + tag + '</p>' : '') + '<h2>' + E(s.label) + '</h2><div class="e-meta">' + why + who + (vs.length < whole ? '<span>Numbers are for all ' + whole + ' clips</span>' : '') + '</div>' + rhythm(s, m ? num(state.seconds) : null)
    + '<ol class="recipe">' + steps.map(line).join('') + '</ol>' + copyButton('style:' + s.style_id, 'Copy the steps') + '</div></article>';
}
function localMatch() {
  const raw = num(state.seconds);
  /* The platform filter is applied later, by matchRows. Here it would make another kind of footage look like the closest one. */
  const recent = s => (s.reference_ids || []).map(vid).filter(fresh);
  const pick = kinds => win().styles.filter(s => kinds.includes(s.footage) && recent(s).length);
  let list = pick([state.footage]), fit = 'exact';
  if (!list.length) { list = pick(DATA.related[state.footage] || []); fit = 'close'; }
  return { status: list.length ? 'ok' : 'no_match', matches: list.slice(0, 6).map(s => {
    const target = lengthOf(s.typical_seconds, raw), shot = s.median_shot_seconds, cuts = target && shot ? Math.round(target / shot) - 1 : null;
    const more = cuts == null || s.pace === 'long_take' ? '' : cuts > 0 ? ' That is about ' + plural(cuts, 'cut') + '.' : ' At this length that is one shot.';
    const steps = (target ? [{ key: 'length', label: 'Length', step: target === raw ? 'Use all ' + raw + ' seconds.' : 'Cut down to about ' + Math.round(target) + ' seconds' + (raw > 0 ? ' from your ' + raw + ' seconds.' : '.') }] : []).concat((s.mechanics || []).map(m => m.key === 'cadence' ? { ...m, step: m.step + more } : m));
    return { fit, style_id: s.style_id, reasons: [plural(s.creator_count, 'creator') + ', ' + big(s.median_views) + ' median views'], plan: { steps }, references: recent(s) };
  }) };
}
/* New words say what the footage is, so they win over the kind that was picked before. When they name no kind, the picked one stays. */
async function runMatch(fromWords) {
  if (!state.footage && !state.about.trim()) { state.match = null; return render(); }
  const mine = ++state.req;
  state.sent = state.about;
  let res = null;
  if (/^https?:$/.test(location.protocol)) {
    try {
      const q = new URLSearchParams({ days: state.days, k: 6 });
      if (state.footage && !fromWords) q.set('footage', state.footage);
      if (state.about.trim()) q.set('about', state.about.trim());
      if (num(state.seconds) > 0) q.set('seconds', state.seconds);
      if (state.speech) q.set('speech', state.speech);
      const r = await fetch('/api/edit-match?' + q);
      if (r.ok) res = await r.json();
      if (res && fromWords && state.footage) {
        if (mine !== state.req) return;
        if (res.status === 'need_footage_type') return runMatch();
        state.footage = null;
      }
    } catch (e) { res = null; }
  }
  if (mine !== state.req) return;
  if (!res) res = state.footage ? localMatch() : { status: 'need_footage_type', matches: [] };
  state.match = res;
  render();
}
function intake() {
  if (state.view !== 'edit') return '';
  const picked = state.footage || (state.match || {}).footage;
  return '<section class="intake"><div class="tiles" role="group" aria-label="What footage do you have?">'
    + Object.entries(DATA.footage).map(([k, label]) => '<button type="button" class="btn btn-sec tile' + (picked === k ? ' on' : '') + '" data-act="footage" data-id="' + k + '" aria-pressed="' + (picked === k) + '" title="' + E(DATA.footage_hints[k] || '') + '">' + (ICON[k] || ICON.videos) + '<span>' + E(label) + '</span></button>').join('') + '</div>'
    + '<form class="ask" id="ask"><div class="fld">' + ICON.search + '<label class="sr" for="q-about">What is it about?</label><input class="inp" id="q-about" maxlength="300" autocomplete="off" placeholder="Or describe it: me at my desk explaining an AI tool" value="' + E(state.about) + '"></div>'
    + '<div class="fld">' + ICON.timer + '<label class="sr" for="q-sec">Raw length, seconds</label><input class="inp" id="q-sec" type="number" min="1" step="1" placeholder="Seconds" value="' + E(state.seconds) + '"></div>'
    + '<div class="fld">' + ICON.mic + '<label class="sr" for="q-talk">Does anyone speak?</label><select class="inp" id="q-talk">' + [['', 'Speech?'], ['1', 'Speech'], ['0', 'No speech']].map(o => option(o[0], o[1], state.speech)).join('') + '</select></div>'
    + '<button type="submit" class="btn btn-pri">' + ICON.edit + '<span>Match</span></button></form></section>';
}
/* The answer with the topic and platform filters applied. The best clips for the words come first, then the rest of the style. */
function matchRows(m, by) {
  return (m.matches || []).filter(x => by[x.style_id]).map(x => {
    const ids = [...new Set(x.references.map(r => String(r.id)).concat(by[x.style_id].reference_ids || []))];
    return { ...x, vids: ids.map(vid).filter(v => fresh(v) && onPlat(v) && (state.topic === 'all' || v.topic === state.topic)) };
  }).filter(x => x.vids.length);
}
function editResults() {
  if (state.match) {
    const m = state.match, by = Object.fromEntries(win().styles.map(s => [s.style_id, s]));
    if (m.status === 'need_footage_type') return empty('Which kind of footage is it?', 'Pick one of the footage types above.');
    const rows = matchRows(m, by);
    if (!rows.length && (m.matches || []).length) return empty('No clip left with these filters', 'Choose another platform or All topics.');
    if (!rows.length) return empty('No recent edit to copy for this footage', 'Nothing of this kind passed 50K views in the last ' + state.days + ' days.' + staleHint());
    const near = rows[0].fit === 'close' ? '<p class="count">No recent hit uses exactly this footage. These come from the closest kind.</p>' : '';
    return '<div class="elist">' + near + rows.map((x, i) => styleCard(by[x.style_id], x, !i && x.fit !== 'close' && rows.length > 1 ? 'Best match' : '')).join('') + '</div>';
  }
  const list = styles();
  return list.length ? '<div class="elist">' + list.map((s, i) => styleCard(s, null, !i && s.proven && list.length > 1 ? 'Start with this one' : '')).join('') + '</div>' : empty('No edit style here', 'Nothing matched in the last ' + state.days + ' days.' + staleHint());
}


/* One video. It plays at once, and its source link is the first control. */
function openVideoDrawer(id) {
  const v = vid(id);
  if (!v) return;
  const f = win().formats.find(x => x.vids.includes(v.id)), s = win().styles.find(x => (x.reference_ids || []).includes(v.id));
  const seen = (v.edit || {}).seen || {}, shot = ((v.edit || {}).measured || {}).avg_shot_seconds, cuts = ((v.edit || {}).measured || {}).cut_count;
  const cut = cuts === 0 ? 'One take' : shot ? Number(shot).toFixed(1) + 's a shot' : '';
  const caps = { word_by_word: 'word by word captions', phrase_blocks: 'phrase captions', full_sentences: 'sentence captions', headline_only: 'one fixed headline', none: 'no captions' }[seen.caption_style];
  const edit = [cut, caps, OPENS[seen.hook_edit] || ''].filter(Boolean).join(', ');
  const url = playerUrl(v);
  const side = '<h2 class="d-title">' + E(v.title || 'Untitled') + '</h2><p class="d-by"><span>' + (ICON[v.platform] || ICON.videos) + '<b>' + E(handle(v.author)) + '</b>' + sr(' on ' + E(PLAT[v.platform] || v.platform)) + '</span><span>' + ICON.play + '<b>' + big(v.views) + '</b> views</span><span>' + ICON.clock + E(agoText(v)) + '</span></p>'
    + openLink(v, 'btn-pri btn-open', 'Open Source Video &#8599;')
    + (v.hook ? '<section><h3>' + ICON.hook + 'First words on screen</h3><p class="quote">' + E(v.hook) + '</p></section>' : '')
    + (v.what ? '<section><h3>' + ICON.eye + 'What happens</h3><p>' + E(v.what) + '</p></section>' : '')
    + (edit ? '<section><h3>' + ICON.edit + 'The edit</h3><p>' + E(edit.charAt(0).toUpperCase() + edit.slice(1)) + '.</p></section>' : '')
    + (f || s ? '<div class="links">' + (f ? '<button type="button" class="btn btn-sec" data-act="format" data-id="' + E(f.id) + '">' + ICON.film + '<span>Film this format</span></button>' : '')
      + (s ? '<button type="button" class="btn btn-sec" data-act="go-style" data-id="' + E(s.style_id) + '">' + ICON.edit + '<span>See this edit</span></button>' : '') + '</div>' : '');
  paint('Video', '<div class="d-in d-vid"><div class="d-side">' + side + '</div><div class="d-play' + (thumbUrl(v) ? '' : ' no-img') + (v.platform === 'instagram' && url ? ' tall' : '') + '">' + picture(v) + (url ? frame(v, url) : '') + '</div></div>', { kind: 'video', id: v.id });
}
/* The bar is last in the document, so the source link is the first control that a keyboard or a screen reader meets. */
function paint(kind, html, spot) {
  const last = trail[trail.length - 1];
  if (!last || last.kind !== spot.kind || last.id !== spot.id) {
    if (last) last.used = spotOf(document.activeElement);
    trail.push(spot);
  }
  const d = $('drawer');
  if (!d.classList.contains('open')) {
    opener = spotOf(document.activeElement);
    try { if (!spare) { history.replaceState({ page: 1 }, ''); history.pushState({ panel: 1 }, ''); } } catch (e) { /* a page opened as a file may refuse this */ }
    spare = false;
  }
  d.setAttribute('aria-label', kind);
  d.innerHTML = html + '<div class="d-bar">' + (trail.length > 1 ? '<button type="button" class="btn btn-ghost icon" data-act="back" title="Back" aria-label="Back">' + ICON.back + '</button>' : '')
    + '<button type="button" class="btn btn-ghost icon" data-act="close" title="Close" aria-label="Close">' + ICON.close + '</button></div>';
  d.classList.add('open'); $('backdrop').classList.add('open'); d.scrollTop = 0;
  const first = d.querySelector('a,button');
  if (first) first.focus({ preventScroll: true });
}
/* A control is found again after the page is drawn again, so a keyboard user keeps their place. */
function spotOf(e) {
  if (!e || !e.dataset) return null;
  if (e.id) return '#' + CSS.escape(e.id);
  if (e.dataset.act) {
    const card = e.closest('article'), me = '[data-act="' + e.dataset.act + '"]' + (e.dataset.id ? '[data-id="' + CSS.escape(e.dataset.id) + '"]' : '');
    if (!card) return me;
    return [(card.dataset.format ? '[data-format="' + CSS.escape(card.dataset.format) : '[data-style="' + CSS.escape(card.dataset.style)) + '"] ' + me, me];
  }
  return e.dataset.key ? '[data-key="' + e.dataset.key + '"]' + (e.getAttribute('type') === 'radio' ? '[value="' + CSS.escape(e.value) + '"]' : '') : null;
}
function refocus(spot, inPanel) {
  const e = [].concat(spot || []).reduce((found, s) => found || (inPanel ? $('drawer') : document).querySelector(s), null);
  if (e) e.focus({ preventScroll: !inPanel });
}
function smStopPoll() {
  if (sm.poll) { clearInterval(sm.poll); sm.poll = 0; }
}
function smInit(s) {
  const w = String(s || '?').replace(/^@|[^a-zA-Z0-9 ]/g, ' ').trim().split(/\s+/).filter(Boolean);
  return (w.length > 1 ? w[0][0] + w[1][0] : (w[0] || 'AP').slice(0, 2)).toUpperCase();
}
function smLogo(icon, label) {
  const u = safeUrl(icon);
  return '<span class="app-logo' + (u ? '' : ' no-img') + '">' + (u ? '<img src="' + E(u) + '" alt="" loading="lazy">' : '') + '<span class="app-fb" aria-hidden="true">' + E(smInit(label)) + '</span></span>';
}
async function smApi(path, body) {
  const r = await fetch(path, body ? { method: 'POST', headers: { 'content-type': 'application/json', 'x-ocr': '1' }, body: JSON.stringify(body) } : {});
  const d = await r.json().catch(() => ({ error: 'Bad response from server' }));
  if (!r.ok) throw new Error(d.error || ('HTTP ' + r.status));
  return d;
}
function smSetMsg(text, kind) {
  sm.msg = text || ''; sm.bad = kind === 'bad'; sm.ok = kind === 'ok';
}
function smSyncInputs() {
  const p = $('sm-prompt'), g = $('sm-gh-q');
  if (p) sm.prompt = p.value;
  if (g) sm.ghQ = g.value;
}
function smInDrawer() {
  const last = trail[trail.length - 1];
  return $('drawer').classList.contains('open') && last && last.kind === 'search';
}
function smAppRow(a) {
  const src = a.source === 'github' ? 'GitHub' : a.source === 'publik' ? 'Publik' : 'Built in';
  const tags = '<span class="chip">' + E(src) + '</span>' + (a.installs != null ? '<span class="chip">' + big(a.installs) + ' installs</span>' : '');
  const rm = a.source !== 'built in' ? '<button type="button" class="btn btn-ghost icon" data-act="sm-remove" data-id="' + E(a.slug) + '" title="Remove ' + E(a.label) + '" aria-label="Remove ' + E(a.label) + '"' + (sm.busy ? ' disabled' : '') + '>' + ICON.trash + '</button>' : '';
  return '<div class="sm-row"><input type="checkbox" class="sm-chk" data-sm-toggle="' + E(a.slug) + '"' + (a.on ? ' checked' : '') + (sm.busy ? ' disabled' : '') + ' aria-label="Include ' + E(a.label) + ' in full research">'
    + smLogo(a.icon, a.label)
    + '<div class="sm-grow"><div class="sm-name"><span>' + E(a.label) + '</span>' + tags + '</div>'
    + (a.what ? '<p class="sm-desc">' + E(a.what) + '</p>' : '') + '</div>'
    + '<div class="sm-row-acts"><button type="button" class="btn btn-sec" data-act="sm-filter-app" data-id="' + E(a.label) + '">' + ICON.search + '<span>Refine</span></button>' + rm + '</div></div>';
}
function smRepoRow(r) {
  const tags = (r.language ? '<span class="chip">' + E(r.language) + '</span>' : '') + '<span class="chip">' + big(r.stars) + ' stars</span>';
  const disabled = sm.busy || r.imported ? ' disabled' : '';
  return '<div class="sm-row">' + smLogo(r.icon, r.full_name)
    + '<div class="sm-grow"><div class="sm-name"><span>' + E(r.full_name) + '</span>' + tags + '</div>'
    + '<p class="sm-desc">' + E(r.description || 'Public GitHub repository') + '</p></div>'
    + '<div class="sm-row-acts"><button type="button" class="btn btn-sec" data-act="sm-import" data-id="' + E(r.full_name) + '"' + disabled + '>' + (r.imported ? ICON.check : ICON.plus) + '<span>' + (r.imported ? 'Added' : 'Add') + '</span></button></div></div>';
}
function smMarkup() {
  const local = /^https?:$/.test(location.protocol), d = sm.data, who = (d && d.who) || {}, run = (d && d.run) || {};
  const running = sm.running || Boolean(run.running);
  let auth = '';
  if (!local) {
    auth = '<div class="sm-strip"><span>' + ICON.info + '<span>Instant refine works offline. Run the local app to fetch new videos, manage apps, and search GitHub repos.</span></span></div>';
  } else if (sm.loading && !d) {
    auth = '<div class="sm-strip"><span>' + ICON.clock + '<span>Loading your apps and account status...</span></span></div>';
  } else if (who.signed_in) {
    auth = '<div class="sm-strip ok"><span>' + ICON.check + '<span>Signed in to publik' + (who.handle ? ' as @' + E(who.handle) : '') + '. YouTube, TikTok and Instagram search enabled.</span></span></div>';
  } else {
    auth = '<div class="sm-strip"><span>' + ICON.user + '<span>Free YouTube search works now. Sign in with publik for TikTok, Instagram and your Publik apps.</span></span>'
      + '<button type="button" class="btn btn-sec" data-act="sm-signin"' + (who.embed_url ? '' : ' disabled') + '>' + ICON.user + '<span>Sign in with publik</span></button></div>';
  }
  const msg = sm.msg ? '<div class="sm-msg' + (sm.bad ? ' bad' : sm.ok ? ' ok' : '') + '" role="status">' + E(sm.msg) + '</div>' : '';
  const promptSec = '<section class="sm-box"><h3>' + ICON.search + 'Search more or refine</h3>'
    + '<form id="sm-prompt-form"><label class="sr" for="sm-prompt">Describe what to search or refine</label>'
    + '<textarea class="inp sm-ta" id="sm-prompt" maxlength="240" placeholder="Describe a niche, topic, audience, or product (e.g. AI coding tools, skincare UGC under 20s)...">' + E(sm.prompt) + '</textarea>'
    + '<div class="sm-actions"><button type="submit" class="btn btn-pri" id="sm-go"' + (!local || running || sm.busy ? ' disabled' : '') + '>' + ICON.search + '<span>' + (running ? 'Searching...' : 'Search & fetch more') + '</span></button>'
    + '<button type="button" class="btn btn-sec" data-act="apply-refine">' + ICON.filter + '<span>Filter current view</span></button>'
    + (sm.done ? '<button type="button" class="btn btn-sec" data-act="sm-reload">' + ICON.refresh + '<span>Reload results</span></button>' : '')
    + '</div></form>' + auth + msg + '</section>';
  let appsSec = '';
  if (local && d && Array.isArray(d.apps)) {
    const onCount = d.apps.filter(a => a.on).length;
    appsSec = '<section><h3>' + ICON.layers + 'Your apps (' + onCount + ' of ' + E(d.max_apps || 6) + ' on)</h3>'
      + '<div class="sm-list">' + (d.apps.length ? d.apps.map(smAppRow).join('') : '<div class="sm-row"><p class="sm-note">No apps configured yet.</p></div>') + '</div>'
      + '<div class="sm-actions"><button type="button" class="btn btn-sec" data-act="sm-run"' + (running || sm.busy || !(who.signed_in || who.own_key) ? ' disabled' : '') + '>' + ICON.refresh + '<span>' + (running ? 'Run in progress...' : 'Run full research') + '</span></button></div></section>';
  }
  let ghSec = '';
  if (local) {
    const gh = (d && d.github) || {}, connected = (gh.repos || []).slice(0, 12);
    const list = sm.ghRes.length ? sm.ghRes : (!sm.ghQ ? connected : []);
    ghSec = '<section><h3>' + ICON.code + 'Search GitHub repos</h3>'
      + '<form class="sm-gh" id="sm-gh-form"><div class="fld">' + ICON.search + '<label class="sr" for="sm-gh-q">Search public GitHub repositories</label>'
      + '<input class="inp" id="sm-gh-q" maxlength="160" autocomplete="off" placeholder="Search GitHub repos or type owner/repo..." value="' + E(sm.ghQ) + '"></div>'
      + '<button type="submit" class="btn btn-sec"' + (sm.ghBusy ? ' disabled' : '') + '>' + ICON.search + '<span>' + (sm.ghBusy ? 'Searching...' : 'Search') + '</span></button></form>'
      + (sm.ghErr ? '<p class="sm-msg bad">' + E(sm.ghErr) + '</p>' : '')
      + (list.length ? '<div class="sm-list">' + list.map(smRepoRow).join('') + '</div>' : (sm.ghQ && !sm.ghBusy && !sm.ghErr ? '<p class="sm-note">No public GitHub repos matched "' + E(sm.ghQ) + '".</p>' : '<p class="sm-note">Search any public GitHub repo to add it to Your apps with its logo and README.</p>'))
      + '</section>';
  }
  const logSec = sm.log.length || running ? '<section><h3>' + ICON.clock + 'Live search log</h3><pre class="sm-log" id="sm-log">' + E(sm.log.join('\n') || 'Starting search...') + '</pre></section>' : '';
  const foot = '<div class="sm-foot"><span class="sm-note">Search more without leaving the page.</span><a class="btn btn-ghost" href="/setup">' + ICON.setup + '<span>Full setup page</span></a></div>';
  return '<div class="d-in"><div class="sm-head"><h2 class="d-title">Search more</h2><p>Refine what is on screen, fetch a new topic, manage your apps, or search GitHub repos.</p></div>' + promptSec + appsSec + ghSec + logSec + foot + '</div>';
}
function drawSearchDrawer(keepFocus) {
  if (!smInDrawer()) return;
  const spot = keepFocus ? spotOf(document.activeElement) : null;
  const d = $('drawer'), top = d.scrollTop;
  d.innerHTML = smMarkup() + '<div class="d-bar"><button type="button" class="btn btn-ghost icon" data-act="close" title="Close" aria-label="Close">' + ICON.close + '</button></div>';
  d.scrollTop = top;
  if (spot) refocus(spot, true);
}
async function smPollLog() {
  if (!/^https?:$/.test(location.protocol) || !smInDrawer()) return smStopPoll();
  try {
    const d = await smApi('/api/log');
    const was = sm.running;
    sm.running = Boolean(d.running);
    sm.log = d.lines || [];
    if (was && !sm.running) {
      sm.done = true;
      smSetMsg('Search finished. Click Reload results to view the new videos.', 'ok');
      smStopPoll();
      smLoadState(true);
    }
    const el = $('sm-log');
    if (el && sm.running) { el.textContent = sm.log.join('\n') || 'Running...'; el.scrollTop = el.scrollHeight; }
    else drawSearchDrawer(true);
  } catch (e) { smStopPoll(); }
}
function smStartPoll() {
  if (sm.poll || !/^https?:$/.test(location.protocol)) return;
  sm.poll = setInterval(smPollLog, 2500);
  smPollLog();
}
async function smLoadState(fresh) {
  if (!/^https?:$/.test(location.protocol)) return;
  sm.loading = true;
  drawSearchDrawer(true);
  try {
    sm.data = await smApi('/api/state' + (fresh ? '?fresh=1' : ''));
    sm.running = Boolean(sm.data && sm.data.run && sm.data.run.running);
    if (sm.data && sm.data.note && !sm.msg) smSetMsg(sm.data.note, 'ok');
    if (sm.running) smStartPoll();
  } catch (e) {
    smSetMsg('Could not load local app state: ' + e.message, 'bad');
  }
  sm.loading = false;
  drawSearchDrawer(true);
}
function openSearchDrawer() {
  const q = $('q-refine');
  if (q && q.value.trim()) sm.prompt = q.value.trim();
  else if (!sm.prompt && state.query) sm.prompt = state.query;
  trail = [];
  paint('Search more', smMarkup(), { kind: 'search', id: 'search-more' });
  const ta = $('sm-prompt');
  if (ta) ta.focus({ preventScroll: true });
  smLoadState(false);
}
async function smRunPrompt() {
  smSyncInputs();
  const prompt = (sm.prompt || '').trim();
  if (!prompt) { smSetMsg('Enter a topic, niche, or app to search.', 'bad'); return drawSearchDrawer(true); }
  sm.busy = 'search'; sm.done = false; smSetMsg('', ''); drawSearchDrawer(true);
  try {
    const res = await smApi('/api/search-more', { prompt, days: state.days });
    sm.running = true;
    smSetMsg('Searching "' + res.prompt + '" (' + (res.mode === 'free' ? 'free YouTube search' : 'full multi-platform search') + ').', 'ok');
    smStartPoll();
  } catch (e) { smSetMsg(e.message, 'bad'); }
  sm.busy = ''; drawSearchDrawer(true);
}
async function smSearchGithub() {
  smSyncInputs();
  const q = (sm.ghQ || '').trim();
  if (!q) { sm.ghRes = []; sm.ghErr = ''; return drawSearchDrawer(true); }
  sm.ghBusy = true; sm.ghErr = ''; drawSearchDrawer(true);
  try {
    const d = await smApi('/api/github-search?q=' + encodeURIComponent(q));
    sm.ghRes = d.repos || [];
  } catch (e) { sm.ghErr = e.message; sm.ghRes = []; }
  sm.ghBusy = false; drawSearchDrawer(true);
}
async function smPost(name, path, body, doneText) {
  smSyncInputs();
  sm.busy = name; drawSearchDrawer(true);
  try {
    await smApi(path, body);
    if (doneText) smSetMsg(doneText, 'ok');
    await smLoadState(true);
    if (sm.ghQ) await smSearchGithub();
  } catch (e) { smSetMsg(e.message, 'bad'); }
  sm.busy = ''; drawSearchDrawer(true);
}
function loadPublikEmbed() {
  if (window.Publik) return Promise.resolve(window.Publik);
  return new Promise((resolve, reject) => {
    const s = document.createElement('script');
    s.async = true;
    s.src = 'https://publikhq.com/embed.js';
    s.onload = () => window.Publik ? resolve(window.Publik) : reject(new Error('Publik sign-in script did not load.'));
    s.onerror = () => reject(new Error('Could not reach publikhq.com for sign-in.'));
    document.head.appendChild(s);
  });
}
async function smSignIn() {
  const w = sm.data && sm.data.who;
  if (!w || !w.embed_url) { smSetMsg((w && w.error) || 'Sign-in link is unavailable right now.', 'bad'); return drawSearchDrawer(true); }
  try {
    const P = await loadPublikEmbed();
    await P.signIn({ embedUrl: w.embed_url });
    smSetMsg('Signed in to publik.', 'ok');
    await smLoadState(true);
  } catch (e) {
    smSetMsg(e && e.message ? e.message : 'Sign-in was cancelled.', 'bad');
    drawSearchDrawer(true);
  }
}

function closeDrawer() {
  if (!$('drawer').classList.contains('open')) return;
  smStopPoll();
  $('drawer').classList.remove('open'); $('backdrop').classList.remove('open'); $('drawer').innerHTML = '';
  trail = []; spare = true;
  refocus(opener);
  opener = null;
}

/* A video plays without sound while the pointer rests on its cover. */
let resting = 0;
function stopPeek() {
  clearTimeout(resting);
  document.querySelectorAll('.vid iframe').forEach(e => e.remove());
}
document.addEventListener('pointerover', ev => {
  const tile = ev.target.closest && ev.target.closest('.vid');
  if (!tile || ev.pointerType !== 'mouse' || tile.contains(ev.relatedTarget) || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  stopPeek();
  const v = vid(tile.dataset.id), url = v && playerUrl(v, true);
  if (url) resting = setTimeout(() => tile.insertAdjacentHTML('beforeend', frame(v, url).replace('<iframe', '<iframe tabindex="-1" aria-hidden="true"')), 500);
});
document.addEventListener('pointerout', ev => { const tile = ev.target.closest && ev.target.closest('.vid'); if (tile && !tile.contains(ev.relatedTarget)) stopPeek(); });

/* Page */
const option = (v, text, cur) => '<option value="' + E(v) + '"' + (String(cur) === String(v) ? ' selected' : '') + '>' + E(text) + '</option>';
const select = (key, label, opts) => '<select class="sel" data-key="' + key + '" aria-label="' + label + '">' + opts.map(o => option(o[0], o[1], state[key])).join('') + '</select>';
const field = (key, label, opts) => '<label>' + label + select(key, label, opts) + '</label>';
function toolbar(n) {
  const ages = '<div class="seg" role="group" aria-label="Published in the last">' + DATA.presets.map(d => '<button type="button" class="btn' + (state.days === d ? ' on' : '') + '" data-act="days" data-id="' + d + '" aria-pressed="' + (state.days === d) + '" title="Last ' + d + ' days">' + ICON.clock + '<span>' + d + 'd</span></button>').join('') + '</div>';
  const plats = [...new Set([...VID.values()].map(v => v.platform))].filter(p => PLAT[p]).sort();
  const radio = (p, name) => '<input type="radio" name="plat" id="plat-' + p + '" data-key="plat" value="' + p + '"' + (state.plat === p ? ' checked' : '') + '><label for="plat-' + p + '" title="' + name + '">' + ICON[p] + sr(name) + '</label>';
  let h = ages + '<div class="pick" role="radiogroup" aria-label="Platform">' + radio('all', 'All platforms') + plats.map(p => radio(p, PLAT[p])).join('') + '</div>';
  let more = '';
  if (state.view !== 'edit') more += field('sort', 'Sort', state.view === 'film' ? [['best', 'Best chance first'], ['crowd', 'Least crowded'], ['views', 'Most views'], ['newest', 'Newest']] : [['best', 'Most views'], ['newest', 'Newest'], ['times', 'Biggest breakout']])
    + field('arch', 'Type', [['all', 'All types']].concat(Object.entries(DATA.archetype_labels)));
  if (state.view === 'film') more += field('crowd', 'Crowding', [['all', 'Any crowding']].concat(Object.entries(LEVELS).map(([k, l]) => [k, l.label])))
    + field('mode', 'Who repeats it', [['all', 'Any creator mix'], ['cross', 'Cross-Creator'], ['series', 'Creator Series']]);
  const changed = ['sort', 'arch', 'crowd', 'mode'].some(k => state[k] !== DEFAULTS[k]), was = $('more');
  if (more) h += '<details class="more" id="more"' + (was && was.open ? ' open' : '') + '><summary id="more-open" title="Filters" aria-label="Filters"' + (changed ? ' class="set"' : '') + '>' + ICON.filter + '</summary><div class="panel">' + more + '</div></details>';
  if (state.query) h += '<span class="q-chip" title="' + E('Refined by: ' + state.query) + '">' + ICON.search + '<span>' + E(state.query) + '</span></span>';
  if (n && filtered()) h += '<button type="button" class="btn btn-ghost icon" data-act="reset" title="Reset" aria-label="Reset">' + ICON.reset + '</button>';
  const reach = DATA.observed[state.days], short = 'Most videos here are from the last ' + Math.round(reach) + ' days';
  if (reach && reach < 0.8 * state.days) h += '<span class="note" title="' + short + '">' + ICON.info + sr(short) + '</span>';
  return h + '<span class="count"><b>' + n + '</b> ' + { film: n === 1 ? 'format' : 'formats', edit: n === 1 ? 'edit' : 'edits', videos: n === 1 ? 'video' : 'videos' }[state.view] + '</span>';
}
/* Drawing the page between the press and the release of a button would lose the click, so it waits for the release. */
let held = false, waiting = false;
function release() { held = false; if (waiting) render(); }
document.addEventListener('pointerdown', ev => { held = Boolean(ev.target.closest && ev.target.closest('button,a,summary,label')); });
document.addEventListener('pointerup', () => setTimeout(release, 0));
document.addEventListener('pointercancel', release);
document.addEventListener('click', () => { held = false; }, true);
addEventListener('blur', release);
function render() {
  waiting = held;
  if (held) return;
  const spot = spotOf(document.activeElement);
  $('page-title').textContent = VIEWS[state.view].title;
  const qr = $('q-refine');
  if (qr && document.activeElement !== qr && qr.value !== state.query) qr.value = state.query;
  const size = { film: t => formats(t).length, edit: t => styles(t).length, videos: t => videos(t).length }[state.view];
  $('jobs').innerHTML = Object.entries(VIEWS).map(([k, x]) => '<button type="button" class="btn btn-ghost' + (state.view === k ? ' on' : '') + '" data-act="view" data-id="' + k + '" aria-current="' + (state.view === k) + '" title="' + x.small + '">' + ICON[k] + '<span>' + x.name + '</span>' + sr(x.small) + '</button>').join('');
  $('topics').innerHTML = [['all', 'All topics']].concat(Object.entries(DATA.topics)).map(([k, name]) => [k, name, size(k)]).filter(r => r[2] || r[0] === state.topic || r[0] === 'all')
    .map(r => '<button type="button" class="btn btn-ghost' + (state.topic === r[0] ? ' on' : '') + '" data-act="topic" data-id="' + E(r[0]) + '" aria-pressed="' + (state.topic === r[0]) + '" title="' + r[2] + '">' + (ICON['t_' + r[0]] || ICON.all) + '<span>' + E(r[1]) + '</span></button>').join('');
  $('intake').innerHTML = intake();
  let n, html;
  if (state.view === 'film') {
    const list = formats(); n = list.length;
    html = n ? filmSections(list) : empty('No film format here', 'Nothing passed the checks in the last ' + state.days + ' days with these filters.' + staleHint());
  } else if (state.view === 'edit') {
    html = editResults(); n = state.match ? matchRows(state.match, Object.fromEntries(win().styles.map(s => [s.style_id, s]))).length : styles().length;
  } else {
    const list = videos(); n = list.length;
    html = n ? '<div class="wall">' + list.map(v => '<div class="cell">' + videoTile(v, boost(v)) + '<p title="' + E(v.title) + '">' + E(v.title || 'Untitled') + '</p></div>').join('') + '</div>' : empty('No video here', 'Nothing matched in the last ' + state.days + ' days.' + staleHint());
  }
  $('bar').innerHTML = toolbar(n);
  $('results').innerHTML = html;
  refocus(spot);
}
function setView(v) {
  if (!VIEWS[v]) return;
  state.view = v;
  if (state.sort === 'times' || state.sort === 'crowd') state.sort = 'best';
  if (v === 'edit') state.arch = 'all';
  if (location.hash.slice(1) !== v) history.replaceState(history.state, '', '#' + v);
  render();
}
function applyRefineQuery(raw) {
  state.query = String(raw || '').trim();
  const qr = $('q-refine');
  if (qr) qr.value = state.query;
  render();
}
const ACTS = {
  view: id => { closeDrawer(); setView(id); scrollTo(0, 0); },
  topic: id => { state.topic = id; render(); },
  days: id => { state.days = Number(id); state.match ? runMatch() : render(); },
  /* Filters go first. What the person told about their own footage goes only when nothing else is in force. */
  reset: () => {
    const keep = state.view === 'edit' && Object.keys(DEFAULTS).some(k => state[k] !== DEFAULTS[k]) && Boolean(state.match || state.footage), days = state.days;
    readAsk(); state.req++;
    Object.assign(state, DEFAULTS, keep ? {} : { footage: null, about: '', seconds: '', speech: '', match: null, sent: '' });
    const qr = $('q-refine');
    if (qr) qr.value = '';
    keep && days !== state.days ? runMatch() : render();
  },
  footage: id => { readAsk(); state.footage = state.footage === id ? null : id; state.match = null; state.req++; render(); if (state.footage) runMatch(); },
  format: id => openFormatDrawer(id),
  video: id => openVideoDrawer(id),
  'search-more': () => openSearchDrawer(),
  'apply-refine': () => { smSyncInputs(); applyRefineQuery(sm.prompt); closeDrawer(); },
  'sm-signin': () => smSignIn(),
  'sm-filter-app': id => { sm.prompt = id || ''; applyRefineQuery(id || ''); closeDrawer(); },
  'sm-remove': id => smPost('rm', '/api/remove', { slug: id }, 'Removed from Your apps.'),
  'sm-import': id => smPost('imp', '/api/import', { repo: id }, 'Added ' + id + ' to Your apps.'),
  'sm-run': () => smPost('run', '/api/run', {}, 'Full research run started.'),
  'sm-reload': () => location.reload(),
  back: () => { trail.pop(); const p = trail[trail.length - 1]; if (!p) return closeDrawer(); (p.kind === 'video' ? openVideoDrawer : openFormatDrawer)(p.id); refocus(p.used, true); },
  close: () => closeDrawer(),
  'go-edit': id => { closeDrawer(); state.footage = id; state.match = null; setView('edit'); scrollTo(0, 0); runMatch(); },
  'go-style': id => { state.lead = (trail[trail.length - 1] || {}).id; closeDrawer(); state.footage = null; state.match = null; state.topic = 'all'; state.plat = 'all'; setView('edit'); const c = document.querySelector('[data-style="' + CSS.escape(id) + '"]'); if (c) { c.classList.add('found'); c.scrollIntoView({ block: 'start' }); } },
  copy: async id => {
    const ok = await copyText(COPIES[id] || ''), b = document.querySelector('[data-act="copy"][data-id="' + CSS.escape(id) + '"]');
    if (!b) return;
    const old = b.innerHTML;
    if (b.dataset.busy) return;
    b.dataset.busy = '1';
    b.innerHTML = (ok ? ICON.check : ICON.info) + '<span role="status">' + (ok ? 'Copied' : 'Copy failed') + '</span>';
    setTimeout(() => { b.innerHTML = old; delete b.dataset.busy; }, 1600);
  },
  theme: () => setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark', true),
};
function readAsk() {
  if (!$('q-about')) return;
  state.about = $('q-about').value; state.seconds = $('q-sec').value; state.speech = $('q-talk').value;
}
function setTheme(t, keep) {
  document.documentElement.dataset.theme = t;
  const b = $('btn-theme'), to = t === 'dark' ? 'Light mode' : 'Dark mode';
  b.innerHTML = t === 'dark' ? ICON.sun : ICON.moon;
  b.setAttribute('title', to); b.setAttribute('aria-label', to);
  if (keep) try { localStorage.setItem('ocr-theme', t); } catch (e) { /* private window */ }
}
document.addEventListener('click', ev => {
  const b = ev.target.closest('[data-act]'), m = $('more');
  if (m && m.open && !ev.target.closest('#more')) { m.open = false; if (ev.target.closest('#results')) return; }
  if (b && ACTS[b.dataset.act]) { readAsk(); ACTS[b.dataset.act](b.dataset.id); }
});
document.addEventListener('change', ev => {
  const slug = ev.target.dataset && ev.target.dataset.smToggle;
  if (slug) return smPost('tog', '/api/toggle', { slug, on: Boolean(ev.target.checked) }, '');
  const k = ev.target.dataset && ev.target.dataset.key;
  if (k) { readAsk(); state[k] = ev.target.value; render(); } else if (['q-sec', 'q-talk'].includes(ev.target.id)) ask();
});
document.addEventListener('submit', ev => {
  if (ev.target.id === 'ask') { ev.preventDefault(); ask(); }
  else if (ev.target.id === 'refine-form') { ev.preventDefault(); applyRefineQuery($('q-refine') ? $('q-refine').value : ''); }
  else if (ev.target.id === 'sm-prompt-form') { ev.preventDefault(); smRunPrompt(); }
  else if (ev.target.id === 'sm-gh-form') { ev.preventDefault(); smSearchGithub(); }
});
function ask() { readAsk(); runMatch(state.about.trim() && state.about !== state.sent); }
document.addEventListener('keydown', ev => {
  const d = $('drawer'), m = $('more');
  if (ev.key === 'Escape' && m && m.open) { m.open = false; return $('more-open').focus(); }
  if (!d.classList.contains('open')) return;
  if (ev.key === 'Escape') return trail.length > 1 ? ACTS.back() : closeDrawer();
  if (ev.key !== 'Tab') return;
  const f = d.querySelectorAll('a,button:not(:disabled),input:not(:disabled),textarea:not(:disabled)'), a = f[0], z = f[f.length - 1];
  if (ev.shiftKey && document.activeElement === a) { ev.preventDefault(); z.focus(); }
  else if (!ev.shiftKey && document.activeElement === z) { ev.preventDefault(); a.focus(); }
});
/* A cover that does not load is replaced once, then by a drawn placeholder. It is never a broken picture. */
document.addEventListener('error', ev => {
  const i = ev.target;
  if (!i || i.tagName !== 'IMG') return;
  const next = i.dataset.yt && !i.src.endsWith('/hqdefault.jpg') ? 'https://i.ytimg.com/vi/' + encodeURIComponent(i.dataset.yt) + '/hqdefault.jpg' : '';
  if (next) { i.src = next; return; }
  i.parentElement.classList.add('no-img'); i.remove();
}, true);
/* YouTube answers a missing cover with a small grey picture of its own. */
document.addEventListener('load', ev => {
  const i = ev.target;
  if (i && i.tagName === 'IMG' && i.dataset.yt && i.naturalWidth > 0 && i.naturalWidth <= 120) { i.parentElement.classList.add('no-img'); i.remove(); }
}, true);
/* The Back button of a phone or browser closes a panel instead of leaving the page. */
addEventListener('popstate', ev => {
  if (!ev.state || !ev.state.page) return;
  if ($('drawer').classList.contains('open')) {
    if (trail.length > 1) { ACTS.back(); history.pushState({ panel: 1 }, ''); } else { closeDrawer(); spare = false; }
  } else if (spare) { spare = false; history.back(); }
});
addEventListener('hashchange', () => { const v = location.hash.slice(1); if (VIEWS[v] && v !== state.view) { closeDrawer(); setView(v); } });
$('hot-now').hidden = !DATA.hot_now;
let saved = null;
try { saved = localStorage.getItem('ocr-theme'); } catch (e) { /* private window */ }
setTheme(saved === 'dark' || saved === 'light' ? saved : (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'));
setView(VIEWS[location.hash.slice(1)] ? location.hash.slice(1) : 'film');
""".replace("__ICONS__", json.dumps(ICONS))
