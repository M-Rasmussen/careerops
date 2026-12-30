import { expect, test as base, chromium, type BrowserContext, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import { join } from "node:path";
// @ts-expect-error a plain module
import * as config from "./ids.mjs";

export const API = `http://127.0.0.1:${config.API_PORT}`, FORMS = `http://127.0.0.1:${config.FORMS_PORT}`;
export const ID: string = config.EXTENSION_ID;

export class Rig {
  dir = mkdtempSync(join(tmpdir(), "rig-"));
  log = "";
  api?: ChildProcess; forms?: ChildProcess; context!: BrowserContext; panel!: Page; web!: Page;

  async startApi(env: Record<string, string> = {}) {
    this.api = spawn("python3", ["-B", "-u", "server/api.py", `${config.API_PORT}`, `${config.FORMS_PORT}`, ID, join(this.dir, "state.json")], { env: { ...process.env, ...env } });
    for (const s of [this.api.stdout!, this.api.stderr!]) s.on("data", (d) => { this.log += d; });
    await expect.poll(() => fetch(API).then((r) => r.status, () => 0)).toBe(200);
  }
  async stopApi() { const gone = new Promise((r) => this.api!.once("exit", r)); this.api!.kill(); await gone; }
  async startForms() {
    this.forms = spawn("python3", ["-B", "forms/forms.py", `${config.FORMS_PORT}`, "dist"]);
    await expect.poll(() => fetch(`${FORMS}/__sent`).then((r) => r.status, () => 0)).toBe(200);
  }
  async openBrowser() {
    this.context = await chromium.launchPersistentContext(join(this.dir, "profile"), { channel: "chromium", headless: true,
      args: [`--disable-extensions-except=${process.cwd()}/dist/extension`, `--load-extension=${process.cwd()}/dist/extension`] });
    if (!this.context.serviceWorkers().length) await this.context.waitForEvent("serviceworker");
    this.panel = await this.context.newPage();
    await this.panel.goto(`chrome-extension://${ID}/panel.html`);
    this.web = await this.context.newPage();
    await this.web.goto(API);
  }
  async pair() {
    const old = await this.web.locator("#code").innerText();
    await this.web.click("#pair");
    await expect(this.web.locator("#code")).toContainText(/\d{8}/);
    await expect(this.web.locator("#code")).not.toHaveText(old || "-");
    await this.panel.fill("#code", /\d{8}/.exec(await this.web.locator("#code").innerText())![0]);
    await this.panel.click("#pair button");
    await expect(this.panel.locator("#state")).toContainText("Run:");
  }
  /** What the web page does (its own header, same origin). */
  async call(path: string, body?: object) {
    const r = await fetch(API + path, { method: body ? "POST" : "GET", headers: { "X-CareerOps-Request": "1" }, body: body && JSON.stringify(body) });
    return { status: r.status, data: await r.json() };
  }
  /** Starts from the page, as the applicant would: the page's message wakes the extension. */
  async start(...ids: string[]) {
    await this.web.evaluate(() => document.querySelectorAll("details").forEach((d) => { d.open = true; }));
    for (const box of await this.web.locator("#tests input").all()) await box.setChecked(ids.includes((await box.inputValue())));
    await this.web.click("#start");
  }
  async attempt(app: string) { return (await this.call("/api/run")).data.attempts.findLast((a: any) => a.app === app); }
  async until(app: string, state: string, timeout = 30_000) {
    await expect.poll(async () => { const a = await this.attempt(app); return a?.state === state ? state : `${a?.state} ${JSON.stringify(a?.needs)}`; }, { timeout, message: app }).toBe(state);
  }
  async status(app: string, status: string) { await expect.poll(async () => (await this.attempt(app)).status, { timeout: 40_000, message: app }).toBe(status); }
  tabs(host: string) { return this.context.pages().filter((p) => p.url().startsWith(`http://${host}.localhost`)); }
  /** Presses a button of the application shown on the run page. */
  async press(name: string) { await this.web.locator("#now").getByRole("button", { name }).click(); }
  /** Settles the open warning about one question. */
  async decide(label: string, name: string) { await this.web.locator("#now .needs li", { hasText: label }).getByRole("button", { name }).click(); }
  /** The bytes of a document prepared for this application. */
  async prepared(app: string, kind = "resume") {
    const r = await fetch(`${API}/api/attempts/${(await this.attempt(app)).id}/preview/${kind}`, { method: "POST", headers: { "X-CareerOps-Request": "1" }, body: "{}" });
    return Buffer.from(await r.arrayBuffer());
  }
  async runStatus(status: string) { await expect.poll(async () => (await this.call("/api/run")).data.run.status, { timeout: 20_000 }).toBe(status); }
  async tab(host: string): Promise<Page> {
    const find = () => this.context.pages().findLast((p) => p.url().startsWith(`http://${host}.localhost`));
    await expect.poll(() => !!find(), { timeout: 20_000 }).toBe(true);
    return find()!;
  }
  async sent(): Promise<any[]> { return (await fetch(`${FORMS}/__sent`)).json(); }
  hash(app: string, kind = "resume"): string { return JSON.parse(readFileSync(join(this.dir, "state.json"), "utf8")).attempts.findLast((a: any) => a.app === app).documents[kind]; }
  async stopWorker() {
    const cdp = await this.context.newCDPSession(this.panel);
    await cdp.send("ServiceWorker.enable");
    await cdp.send("ServiceWorker.stopAllWorkers");
    await cdp.detach();
  }
  async close() { await this.context?.close().catch(() => {}); this.api?.kill(); this.forms?.kill(); }
}
/** A file on disk: only then the browser itself sends the events, as for a person. */
export const file = (name: string, data: string | Buffer = "%PDF-1.4 fictional") => { const path = join(mkdtempSync(join(tmpdir(), "file-")), name); writeFileSync(path, data); return path; };
export const sha = (data: Buffer) => createHash("sha256").update(data).digest("hex");

export const test = base.extend<{ rig: Rig }>({
  rig: async ({}, use, info) => {
    const rig = new Rig();
    await rig.startApi(); await rig.startForms(); await rig.openBrowser(); await rig.pair();
    await use(rig);
    if (info.status !== info.expectedStatus) console.log(rig.log.split("\n").filter((l) => !/api\/run |status/.test(l)).slice(-15).join("\n"), JSON.stringify((await rig.call("/api/run").catch(() => null))?.data?.attempts));
    await rig.close();
  },
});
export { expect };
