// A form that stays hidden while Chrome slows its timers down. Plain Chromium over raw CDP: Playwright keeps pages visible
// and switches the throttling off. Usage: background.mjs <answer|change|worker> <minutes>, at least 8: the slowdown needs a few minutes to begin
import { spawn } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { chromium } from "@playwright/test";
import { API_PORT, EXTENSION_ID, FORMS_PORT } from "./ids.mjs";

const scenario = process.argv[2], minutes = Number(process.argv[3]);
const API = `http://127.0.0.1:${API_PORT}`, dir = mkdtempSync("/tmp/bg-"), started = Date.now();
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const say = (...text) => console.log(`[${scenario} ${((Date.now() - started) / 1000).toFixed(0)}s]`, ...text);
const children = [
  spawn("python3", ["-B", "server/api.py", API_PORT, FORMS_PORT, EXTENSION_ID, `${dir}/state.json`], { stdio: ["ignore", "ignore", "inherit"] }),
  spawn("python3", ["-B", "forms/forms.py", FORMS_PORT, "dist"], { stdio: "inherit" }),
  spawn(chromium.executablePath(), ["--headless=new", "--no-sandbox", "--no-first-run", "--remote-debugging-port=9333", `--user-data-dir=${dir}/profile`,
    `--disable-extensions-except=${process.cwd()}/dist/extension`, `--load-extension=${process.cwd()}/dist/extension`,
    "about:blank"], { stdio: "ignore" }),
];
const finish = (problem) => { children.forEach((c) => c.kill()); console.log(problem ? `FAILED ${scenario}: ${problem}` : `PASSED ${scenario} (${minutes} min hidden)`); process.exit(problem ? 1 : 0); };
const check = (ok, text) => { if (!ok) finish(text); };

const targets = async () => (await fetch("http://127.0.0.1:9333/json")).json();
async function cdp(match, method, params) {
  const target = (await targets()).find((t) => t.url.includes(match) && t.type !== "iframe");
  if (!target) return finish(`no target ${match}`);
  const socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r) => { socket.onopen = r; });
  const reply = new Promise((r) => { socket.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id === 1) r(d); }; });
  socket.send(JSON.stringify({ id: 1, method, params }));
  const { result } = await reply;
  socket.close();
  return result;
}
const run = async (match, expression) => (await cdp(match, "Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true, userGesture: true })).result.value;
const call = async (path, body) => (await fetch(API + path, { method: body ? "POST" : "GET", headers: { "X-CareerOps-Request": "1" }, body: body && JSON.stringify(body) })).json();
const attempt = async (app) => (await call("/api/run")).attempts.find((a) => a.app === app);
async function until(app, state, seconds) {
  for (const end = Date.now() + seconds * 1000; ; await wait(500)) {
    const a = await attempt(app);
    if (a?.state === state) return a;
    if (Date.now() > end) finish(`${app} is ${a?.state} instead of ${state}: ${JSON.stringify(a?.needs.map((n) => n.reason))}`);
  }
}

for (let i = 0; ; i++) { if (await fetch(API).then(() => targets()).then(() => true, () => false)) break; check(i < 60, "didn't start"); await wait(500); }
await fetch(`http://127.0.0.1:9333/json/new?chrome-extension://${EXTENSION_ID}/panel.html`, { method: "PUT" });
await wait(1500);
await run("panel.html", `chrome.runtime.sendMessage({ panel: "pair", code: "${(await call("/api/pair", {})).code}" }).then((r) => r.ok)`);
const app = scenario === "answer" ? "a6" : "a1";
await call("/api/runs", { applications: [app, "b1"] });
await run("panel.html", `chrome.runtime.sendMessage({ panel: "pair-done" }).then(() => 1)`); // any message makes the worker look
await until(app, scenario === "answer" ? "needs_you" : "ready", 60);

// Another tab in front of the form, as when the applicant does something else; and the page's own clock, to measure the slowdown.
await run("acorn.", `window.beats = []; setInterval(() => beats.push([Date.now(), document.hidden]), 1000); 1`);
await run("panel.html", `chrome.tabs.query({}).then((all) => chrome.tabs.create({ windowId: all.find((t) => t.url?.includes("acorn")).windowId, url: "about:blank", active: true })).then(() => 1)`);
const count = async () => (await targets()).filter((t) => t.type === "page").length;
const pages = await count(), before = await attempt(app);
const middle = Date.now() + minutes * 30_000, end = Date.now() + minutes * 60_000;
let stopped = scenario !== "worker";
while (Date.now() < end) {
  if (!stopped && Date.now() > middle) {
    stopped = true;
    await cdp("panel.html", "ServiceWorker.enable");
    await cdp("panel.html", "ServiceWorker.stopAllWorkers");
    say("service worker stopped");
  }
  await wait(5000);
  const now = await attempt(app);
  check(now.state === before.state && now.events.length === before.events.length, `changed while hidden: ${now.events} ${JSON.stringify(now.needs.map((n) => n.reason))}`);
}
check(await count() === pages, "a tab was opened or closed");
const beats = await run("acorn.", "beats"), last = beats.slice(-4).map(([at], i, all) => i ? at - all[i - 1][0] : 0).slice(1);
say(`hidden: ${beats.at(-1)[1]}; the page's one-second timer now fires every ${last.map((ms) => (ms / 1000).toFixed(0)).join(", ")} s`);
check(beats.at(-1)[1] && Math.min(...last) > 30_000, "the page wasn't throttled, so this proves nothing");

const from = Date.now();
if (scenario === "answer") {
  for (const answers of [{ "how-did-you-hear-about-us": "A friend" }, { "which-shift-suits-you": "Late" }]) await call(`/api/attempts/${before.id}/answer`, { answers }); // one right after the other
  await until(app, "ready", 60);
  check(await run("acorn.", `document.querySelector("#heard").value`) === "A friend", "the answer isn't in the form");
} else {
  await run("acorn.", `document.querySelector("#phone").value = "changed"; 1`);
  for (let i = 0; await run("acorn.", `document.querySelector("#phone").value`) !== "+1 555 010 0199"; i++) { check(i < 60, "the site's change wasn't corrected"); await wait(1000); }
  await until(app, "ready", 30);
}
say(`still hidden: ${await run("acorn.", "document.hidden")}; handled in ${((Date.now() - from) / 1000).toFixed(0)} s`);
check(await count() === pages, "a tab was opened or closed");
check((await (await fetch(`http://127.0.0.1:${FORMS_PORT}/__sent`)).json()).length === 0, "something was submitted");
check((await attempt("b1")).state === "queued", "the queue moved on");
finish("");
