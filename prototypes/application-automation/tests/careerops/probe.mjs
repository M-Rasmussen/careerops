// What a real extension, another local site and CareerOps' own page can reach, directly and through the frontend's proxy.
// Fails when it isn't what is expected.
import { chromium } from "@playwright/test";
import { createServer } from "node:http";
const ext = `${process.cwd()}/dist/extension`, API = "http://127.0.0.1:8000", WEB = "http://127.0.0.1:5173";
createServer((_, r) => r.end("<title>other</title>")).listen(9000, "127.0.0.1");
for (const url of [`${API}/health`, WEB]) for (let i = 0; i < 60 && !(await fetch(url).catch(() => 0)); i++) await new Promise((r) => setTimeout(r, 500));
const context = await chromium.launchPersistentContext("", { channel: "chromium", args: [`--disable-extensions-except=${ext}`, `--load-extension=${ext}`] });
const worker = context.serviceWorkers()[0] ?? await context.waitForEvent("serviceworker");
const probe = async (base) => {
  const out = {}, header = { "X-CareerOps-Request": "1" };
  for (const [name, init] of Object.entries({ "GET": {}, "GET + header": { headers: header }, "POST": { method: "POST" }, "POST + header": { method: "POST", headers: header } })) {
    out[name] = await fetch(`${base}/api/echo`, init).then(async (r) => `${r.status} ${JSON.stringify(await r.json())}`, () => "blocked by the browser");
  }
  return out;
};
let wrong = 0;
const check = (who, result, expected) => {
  console.log(`\n${who}`);
  for (const [name, got] of Object.entries(result)) {
    const ok = got.startsWith(expected[name]) && (got.startsWith("200") || !got.includes("sec-fetch")); // a refusal repeats nothing
    if (!ok) wrong++;
    console.log(`  ${ok ? "ok   " : "WRONG"} ${name}: ${got}`);
  }
};
const all = (text) => ({ "GET": text, "GET + header": text, "POST": text, "POST + header": text });
const own = { "GET": "403", "GET + header": "200", "POST": "403", "POST + header": "200" };
const page = await context.newPage();
for (const [name, base, home] of [["the API's port", API, `${API}/health`], ["the frontend's proxy", WEB, WEB]]) {
  check(`extension in the background, ${name}`, await worker.evaluate(probe, base), all("403"));
  await page.goto(home); check(`CareerOps' own page, ${name}`, await page.evaluate(probe, base), own);
  await page.goto("http://127.0.0.1:9000"); check(`another local site, ${name}`, await page.evaluate(probe, base), all("blocked"));
  const opened = await page.goto(`${base}/api/echo`); check(`address opened in a tab, ${name}`, { GET: `${opened.status()} ${await opened.text()}` }, all("403"));
}
await context.close(); process.exit(wrong ? 1 : 0);
