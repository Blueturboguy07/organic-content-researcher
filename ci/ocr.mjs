import { boxes, faults, open, say, shot } from "./lib.mjs";
import { mkdirSync } from "node:fs";
mkdirSync("out", { recursive: true });
const base = "http://127.0.0.1:8819", disk = `file://${process.env.REPO}/out/hot-now.html`;
const browser = await open();
for (const scheme of ["light", "dark"]) for (const [size, width, height] of [["s", 320, 640], ["w", 1280, 800]]) {
  const page = await browser.newPage({ viewport: { width, height }, colorScheme: scheme });
  const errors = []; page.on("pageerror", (e) => errors.push(e.message));
  await page.route("https://publikhq.com/**", (r) => r.abort());
  for (const [name, url] of [["setup", `${base}/`], ["hot", `${base}/hot-now.html`], ["disk", disk]]) {
    await page.goto(url); await page.waitForTimeout(2600);
    await boxes(page, `${name} ${size} ${scheme}`);
    await shot(page, `${size}-${name}-${scheme}`);
  }
  await page.goto(`${base}/`); await page.waitForTimeout(800);
  await page.getByRole("button", { name: "Report a Bug" }).click();
  await page.locator("textarea").fill("I pressed Run now and nothing happened.");
  await page.waitForTimeout(400);
  await shot(page, `${size}-report-${scheme}`);
  say(!errors.length, `no script errors ${size} ${scheme} ${errors.join(" | ")}`);
  await page.close();
}
// Send through the real server to the local publik, and from the file on disk.
for (const [name, url] of [["server", `${base}/`], ["disk", disk]]) {
  const page = await browser.newPage();
  let direct = null;
  await page.route("https://publikhq.com/**", (r) => { if (!r.request().url().endsWith("/api/report")) return r.abort(); direct = { body: r.request().postDataBuffer().toString(), auth: r.request().headers().authorization }; return r.fulfill({ json: { ok: true }, headers: { "access-control-allow-origin": "*" } }); });
  await page.goto(url); await page.waitForTimeout(800);
  await page.getByRole("button", { name: "Report a Bug" }).click();
  await page.locator("textarea").fill(`Test report from ${name} page.`);
  await page.getByRole("button", { name: "Send Report" }).click();
  await page.getByText("Report sent").waitFor({ timeout: 10000 });
  const got = direct ?? (await (await fetch("http://127.0.0.1:8820/got")).json()).at(-1);
  say(got.body.includes("organic-content-researcher") && got.body.includes("0.2.1") && got.body.includes(`Test report from ${name}`) && got.body.includes("Also") === false, `${name} send: slug, version, text; ${direct ? "direct" : "through the server"}; auth=${got.auth ?? "none"}`);
  say((name === "server") === !direct, `${name} send took the right way`);
  console.log(got.body.replace(/\r/g, "").split("\n").filter((l) => / on |^Pages|^Messages|^macos|^linux/.test(l)).join(" / "));
  await page.close();
}
await browser.close();
console.log(`FAULTS ${faults.length}`); process.exit(faults.length ? 1 : 0);
