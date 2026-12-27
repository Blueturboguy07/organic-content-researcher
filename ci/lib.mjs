import { chromium } from "playwright";
import { writeFileSync } from "node:fs";
export const faults = [];
export const say = (ok, text) => { console.log(`CHECK ${ok ? "ok  " : "FAIL"} ${text}`); if (!ok) faults.push(text); };
export const open = () => chromium.launch({ channel: "chrome" });
export async function boxes(page, label) {
  const r = await page.evaluate(() => {
    const seen = (e) => { const b = e.getBoundingClientRect(), s = getComputedStyle(e); return b.width > 1 && b.height > 1 && s.visibility !== "hidden" && s.opacity !== "0" && e.checkVisibility(); };
    const hosts = [...document.querySelectorAll("publik-report:not([page])")].filter(seen);
    if (!hosts.length) return { n: 0, over: [] };
    const a = hosts[0].getBoundingClientRect(), over = [], off = [];
    const hit = (b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0.5 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 0.5;
    for (const e of document.querySelectorAll("a,button,input,select,textarea,label")) if (seen(e) && hit(e.getBoundingClientRect())) over.push(`${e.tagName} ${(e.textContent || e.ariaLabel || "").trim().slice(0, 30)}`);
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let t; (t = walk.nextNode()); ) { if (!t.data.trim() || !seen(t.parentElement) || /SCRIPT|STYLE/.test(t.parentElement.tagName)) continue; const range = document.createRange(); range.selectNodeContents(t); if ([...range.getClientRects()].some(hit)) over.push(`text ${t.data.trim().slice(0, 30)}`); }
    for (const e of document.querySelectorAll("header a, header button, header h1")) { const b = e.getBoundingClientRect(); if (seen(e) && b.right > innerWidth + 0.5) off.push(e.textContent.trim().slice(0, 30)); }
    return { n: hosts.length, over, off, at: [Math.round(a.left), Math.round(a.top), Math.round(a.width), Math.round(a.height)], right: Math.round(innerWidth - a.right), vw: innerWidth };
  });
  say(r.n === 1 && !r.over.length && !r.off?.length && r.right >= 0, `${label}: buttons=${r.n} box=${r.at} fromRight=${r.right} covers=${JSON.stringify(r.over)} pushedOut=${JSON.stringify(r.off)}`);
}
export const shots = [];
export async function shot(page, name) { const path = `out/${name}.png`; await page.screenshot({ path }); shots.push(name); writeFileSync("out/list.json", JSON.stringify(shots)); }
