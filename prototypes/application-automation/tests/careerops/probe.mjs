// What a real extension, another local site and CareerOps' own page send, and what CareerOps answers.
import { chromium } from "@playwright/test";
import { createServer } from "node:http";
const ext = `${process.cwd()}/dist/extension`, api = "http://127.0.0.1:8000";
createServer((_, r) => r.end("<title>other</title>")).listen(9000, "127.0.0.1");
for (let i = 0; i < 60 && !(await fetch(api).catch(() => 0)); i++) await new Promise((r) => setTimeout(r, 500));
const context = await chromium.launchPersistentContext("", { channel: "chromium", args: [`--disable-extensions-except=${ext}`, `--load-extension=${ext}`] });
const worker = context.serviceWorkers()[0] ?? await context.waitForEvent("serviceworker");
const probe = async (api) => {
  const out = {};
  for (const [name, init] of Object.entries({ "GET": {}, "GET + header": { headers: { "X-CareerOps-Request": "1" } }, "POST": { method: "POST" }, "POST + header": { method: "POST", headers: { "X-CareerOps-Request": "1" } } })) {
    out[name] = await fetch(`${api}/echo`, init).then(async (r) => `${r.status} ${JSON.stringify(await r.json())}`, (e) => `blocked (${e.message})`);
  }
  return out;
};
const show = (who, result) => { console.log(`\n${who}`); for (const [k, v] of Object.entries(result)) console.log(`  ${k}: ${v}`); };
show("extension service worker", await worker.evaluate(probe, api));
const page = await context.newPage();
await page.goto(api); show("CareerOps' own page", await page.evaluate(probe, api));
await page.goto("http://127.0.0.1:9000"); show("another local site", await page.evaluate(probe, api));
await context.close(); process.exit(0);
