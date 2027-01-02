import { join } from "node:path";
import { chromium } from "@playwright/test";
import { expect, file, test } from "./harness";


test("A: the API going away mid-form loses nothing", async ({ rig }) => {
  await rig.start("a1", "b1");
  await rig.until("a1", "working");
  await rig.tab("acorn");
  await rig.stopApi();
  const acorn = await rig.tab("acorn");
  await acorn.fill("#last", "Offline"); // an edit made while CareerOps is away
  await acorn.waitForTimeout(3000);
  await rig.startApi();
  await rig.until("a1", "needs_you");
  await rig.decide("Last name", "Keep the application answer");
  await rig.until("a1", "ready");
  await expect(acorn.locator("#last")).toHaveValue("Offline");
});

test("A H: Submit clicked while the API is away is reported later, and never repeated", async ({ rig }) => {
  await rig.start("a2", "b1");
  await rig.until("a2", "ready");
  await rig.stopApi();
  await (await rig.tab("acorn")).click("#submit"); // the site answers with an error page
  await rig.web.waitForTimeout(2000);
  await rig.startApi();
  await rig.until("a2", "unknown");
  expect(await rig.sent()).toHaveLength(1);
});

test("A: the service worker stopping, again and again, doesn't lose the attempt", async ({ rig }) => {
  await rig.start("a1", "b1");
  await rig.until("a1", "working");
  for (let i = 0; i < 4; i++) { await rig.stopWorker(); await rig.web.waitForTimeout(700); }
  await rig.until("a1", "ready");
  await rig.stopWorker();
  await (await rig.tab("acorn")).click("#submit");
  await rig.until("a1", "submitted");
  await rig.until("b1", "ready");
  expect(await rig.sent()).toHaveLength(1);
});

test("A C: closing the browser continues the queue without repeating a submission", async ({ rig }) => {
  await rig.start("a1", "b1");
  await rig.until("a1", "ready");
  await (await rig.tab("acorn")).click("#submit");
  await rig.until("b1", "ready");
  await rig.context.close();
  await rig.openBrowser();
  await expect.poll(() => rig.context.pages().filter((p) => p.url().includes("maplefinch")).length, { timeout: 45_000 }).toBe(1);
  await rig.until("b1", "ready");
  expect((await rig.attempt("a1")).state).toBe("submitted");
  expect(rig.context.pages().some((p) => p.url().includes("acorn"))).toBe(false);
  expect(await rig.sent()).toHaveLength(1);
});

test("A: another protocol version fills nothing and says so", async ({ rig }) => {
  await rig.stopApi();
  await rig.startApi({ PROTOCOL: "3" });
  await rig.start("a1");
  await expect(rig.panel.locator("#error")).toContainText("different versions");
  await rig.web.waitForTimeout(2000);
  expect((await rig.attempt("a1")).state).toBe("queued");
});

test("E: an upload the page doesn't take is noticed, and the applicant can attach the file", async ({ rig }) => {
  await rig.start("b2");
  await rig.until("b2", "needs_you");
  await rig.status("b2", "Review required");
  expect((await rig.attempt("b2")).needs).toMatchObject([{ label: "Resume", reason: expect.stringContaining("attach it yourself") }]);
  const page = await rig.tab("birch");
  await expect(page.locator("input[type=email]")).toHaveValue("robin@example.com"); // the rest was filled
  const [chooser] = await Promise.all([page.waitForEvent("filechooser"), page.click("text=Attach")]);
  await chooser.setFiles(file("mine.pdf")); // from disk: the browser itself sends the events, as for a person
  await expect.poll(async () => (await rig.attempt("b2")).needs[0]?.reason, { timeout: 20_000 }).toBe("CareerOps doesn't know this file");
  // the prepared one, attached by hand: recognized by its contents
  await page.locator("#file").setInputFiles(file((await rig.attempt("b2")).documents[0].name, await rig.prepared("b2")));
  await rig.until("b2", "ready");
  expect((await rig.attempt("b2")).checks.clean).toBe(true);
});

test("E: a document that is altered or unavailable is never attached; Resume tries again", async ({ rig }) => {
  const worker = rig.context.serviceWorkers()[0]!;
  await worker.evaluate(() => { const g = globalThis as any, real = g.fetch; g.answer = () => new Response("%PDF-1.4 someone else's");
    g.fetch = (url: string, init: any) => (g.answer && url.endsWith("/document") ? Promise.resolve(g.answer()) : real(url, init)); });
  await rig.start("a1");
  await rig.until("a1", "needs_you");
  const acorn = await rig.tab("acorn"), files = () => acorn.evaluate(() => [...document.querySelectorAll<HTMLInputElement>("[type=file]")].map((i) => i.files!.length));
  expect((await rig.attempt("a1")).needs.map((n: any) => [n.label, n.reason])).toEqual([["Résumé", "The document couldn't be loaded"], ["Cover letter", "The document couldn't be loaded"]]);
  expect(await files()).toEqual([0, 0]);
  await worker.evaluate(() => { (globalThis as any).answer = () => new Response("{}", { status: 404 }); });
  await rig.press("Try the failed fields again");
  await rig.until("a1", "working");
  await rig.until("a1", "needs_you");
  expect(await files()).toEqual([0, 0]);
  await worker.evaluate(() => { (globalThis as any).answer = null; });
  await rig.press("Try the failed fields again");
  await rig.until("a1", "ready");
  expect(await files()).toEqual([1, 1]);
});

test("G: each event is announced once, a failed notification is tried again, and clicking one shows the form", async ({ rig }) => {
  const worker = () => rig.context.serviceWorkers()[0]!;
  await worker().evaluate(() => { const g = globalThis as any; g.shown = []; g.fail = 1; const create = chrome.notifications.create.bind(chrome.notifications);
    (chrome.notifications as any).create = (id: string, o: any) => { if (g.fail-- > 0) return Promise.reject(new Error("no"));
      return create(id, o).then((r: string) => { g.shown.push([id, `${o.title} | ${o.message}`, o.silent]); return r; }); }; }); // only what Chrome accepted
  const shown = () => worker().evaluate(() => (globalThis as any).shown.map((s: any) => s[1]) as string[]);
  await rig.start("a2", "b1");
  await rig.until("a2", "ready");
  await expect.poll(shown).toHaveLength(1);
  await expect.poll(() => worker().evaluate(() => chrome.action.getBadgeText({}))).toBe("!");
  const acorn = await rig.tab("acorn");
  await acorn.fill("#why", "Edited"); // checked again, but it was already announced as ready
  await acorn.waitForTimeout(7000);
  await rig.until("a2", "ready");
  expect(await shown()).toHaveLength(1);
  // the notification leads to the existing tab
  await rig.web.bringToFront();
  await worker().evaluate(() => (chrome.notifications.onClicked as any).dispatch((globalThis as any).shown[0][0]));
  await expect.poll(() => worker().evaluate(async () => (await chrome.tabs.query({ active: true })).some((t) => t.url?.includes("acorn")))).toBe(true);
  await rig.panel.uncheck("#sound");
  await acorn.click("#submit");
  await rig.until("a2", "unknown");
  await rig.until("b1", "ready");
  await rig.press("Skip this application");
  await rig.runStatus("done");
  await expect.poll(shown).toEqual([
    "Ready to submit | Acorn Analytics: Uncertain Outcomes Engineer. 12 verified, 2 optional left out. Review it, then submit it yourself",
    "Submission uncertain | Acorn Analytics: Uncertain Outcomes Engineer. Set aside; it isn't sent again",
    "Ready to submit | Birchwood Labs: Platform Engineer. 7 verified. Review it, then submit it yourself",
    "Application run finished | 1 submission uncertain, 1 skipped",
  ]);
  expect(await worker().evaluate(() => (globalThis as any).shown.map((s: any) => s[2]))).toEqual([false, true, true, true]); // sound switched off
});

test("G: the test notification, and what is known about it", async ({ rig }) => {
  await expect(rig.web.locator("#notifications")).toContainText("Not confirmed yet that Windows shows them");
  await rig.web.click("[data-say=test]");
  await expect.poll(() => rig.context.serviceWorkers()[0]!.evaluate(async () => Object.keys(await chrome.notifications.getAll() as any))).toContain("test");
  await expect(rig.web.locator("#notifications")).toContainText("Not confirmed yet"); // requested isn't displayed
  await rig.web.click("[data-say=unseen]");
  await expect(rig.web.locator("#notifications")).toContainText("Windows Settings");
  await rig.web.click("[data-say=seen]");
  await expect(rig.panel.locator("#notifications")).toContainText("You confirmed");
  await rig.context.serviceWorkers()[0]!.evaluate(() => { (chrome.notifications as any).getPermissionLevel = async () => "denied"; });
  await expect(rig.panel.locator("#notifications")).toContainText("BLOCKED");
});

test("H: a confirmation that comes late still counts, and the run went on meanwhile", async ({ rig }) => {
  await rig.start("a7", "b1");
  await rig.until("a7", "ready");
  await (await rig.tab("acorn")).click("#submit");
  await rig.until("a7", "unknown");
  expect((await rig.call("/api/run")).data.run.status).toBe("running");
  await rig.until("b1", "ready");
  await rig.until("a7", "submitted");
  expect((await rig.attempt("a7")).evidence.reference).toBe("ACORN-1006-1");
  expect(await rig.sent()).toHaveLength(1);
});

test("I J: the same page code fills the forms without the extension, driven by Playwright", async ({ rig }) => {
  const browser = await chromium.launch({ channel: "chromium" });
  const page = await browser.newPage();
  await page.addInitScript({ path: join(process.cwd(), "dist/page.js") });
  const drive = async (url: string, platform: string, values: Record<string, string>) => {
    await page.goto(url);
    await page.waitForSelector("#first, #school, input[type=email]");
    return page.evaluate(async ([p, v]) => {
      const f = (globalThis as any).form(p), out: any[] = [];
      for (const [key, value] of Object.entries(v)) out.push(await f.fill(key, value));
      return { results: out.map((r) => r.ok), fields: f.read().fields.map((x: any) => [x.key, x.value]) };
    }, [platform, values] as const);
  };
  const acorn = await drive("http://acorn.localhost:8412/jobs/1001", "acorn", { "first-name": "Robin", "what-is-your-gender": "Female", "how-would-you-like-to-work": "Remote|Hybrid" });
  expect(acorn.results).toEqual([true, true, true]);
  const birch = await drive("http://birch.localhost:8412/embed/2001", "birch", { "full-name": "Robin Example", "veteran-status": "I am not a protected veteran" });
  expect(Object.fromEntries(birch.fields)).toMatchObject({ "full-name": "Robin Example", "veteran-status": "I am not a protected veteran" });
  const cedar = await drive("http://cedar.localhost:8412/apply/9/2", "cedar", { school: "Fictional State University", "preferred-office": "Springfield North" });
  expect(cedar.results).toEqual([true, false]);

  // Playwright's own input, on the control that ignores script-made events: its events are the browser's
  await page.goto("http://birch.localhost:8412/embed/2002");
  await page.locator("#file").setInputFiles(file("r.pdf"));
  const strict = await page.getByText("r.pdf").waitFor({ timeout: 4000 }).then(() => "accepted", () => "ignored");
  await page.goto("http://cedar.localhost:8412/apply/9/2");
  await page.click("#stars");
  console.log("Playwright native: strict upload", strict, "| star rating", await page.locator("#sql").inputValue(), "| navigator.webdriver", await page.evaluate(() => navigator.webdriver));
  console.log("Extension tab: navigator.webdriver", await rig.web.evaluate(() => navigator.webdriver), "(started by Playwright here; unverified for a normal Chrome)");
  await browser.close();
});
