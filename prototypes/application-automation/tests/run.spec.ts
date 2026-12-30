import { expect, file, test } from "./harness";

test("C D E H I: one click runs three different forms in order, each with its own data and documents", async ({ rig }) => {
  await rig.start("a1", "b1", "c1");
  // one page, plain controls; the site's résumé reader overwrites two fields late
  await rig.until("a1", "ready");
  expect((await rig.attempt("b1")).state).toBe("queued");
  const acorn = await rig.tab("acorn");
  await expect(acorn.locator("#first")).toHaveValue("Robin");
  await expect(acorn.locator("#phone")).toHaveValue("+1 555 010 0199");
  await expect(acorn.locator("#yp")).toHaveValue("6"); // appeared only after an answer
  expect(await rig.sent()).toEqual([]); // nothing is ever sent by itself
  await acorn.click("#submit");
  await rig.until("a1", "submitted");
  // React, embedded in the employer's page
  await rig.until("b1", "ready");
  const maple = await rig.tab("maplefinch"), frame = maple.frameLocator("iframe"), veteran = frame.locator(".rs__single-value");
  // Playwright sometimes never attaches to a frame of a tab the extension opened; after a reload it does, and the form is filled again
  if (!await veteran.waitFor({ timeout: 5000 }).then(() => true, () => false)) await maple.reload();
  await expect(veteran).toHaveText("I am not a protected veteran", { timeout: 20_000 });
  await rig.until("b1", "ready");
  await expect(frame.getByText(/_Resume\.pdf/)).toBeVisible({ timeout: 20_000 });
  await frame.locator("button[type=submit]").click();
  await rig.until("b1", "submitted");
  // three pages, with things only the applicant can do
  await rig.until("c1", "needs_you");
  const cedar = await rig.tab("cedar");
  await expect(cedar.locator("#school")).toHaveValue("Fictional State University");
  expect((await rig.attempt("c1")).needs.map((n: any) => n.label)).toEqual(["Preferred office", "Rate your SQL"]);
  await cedar.fill("#office", "Springfield");
  await cedar.click("text=Springfield South");
  await cedar.click("#stars");
  await expect(cedar.locator("#cert")).toBeVisible({ timeout: 20_000 }); // continues by itself
  await rig.until("c1", "needs_you");
  await expect(cedar.locator("#cert")).not.toBeChecked();
  await expect(cedar.locator("#upd")).toBeChecked();
  await cedar.check("#cert");
  await rig.until("c1", "ready");
  await rig.status("c1", "Ready to submit");
  expect((await rig.attempt("c1")).checks.clean).toBe(false); // the stars can't be read: never green
  expect((await rig.attempt("c1")).checks.details).toContainEqual(expect.objectContaining({ step: "Background", label: "Rate your SQL", status: "provided" }));
  await cedar.click("button[name=finish]");
  await rig.until("c1", "submitted");
  await rig.runStatus("done");

  const sent = await rig.sent();
  expect(sent.map((s) => s.posting)).toEqual(["1001", "2001", "3001"]);
  expect(sent[0].fields).toMatchObject({ first: "Robin", last: "Example", email: "robin@example.com", phone: "+1 555 010 0199", start: "2027-02-01",
    auth: "0", sponsor: "1", modes: "0,1", gender: "f", vet: "", website: "", why: "I'd like to help Acorn Analytics with its Backend Engineer work." });
  expect(sent[1].fields).toMatchObject({ name: "Robin Example", location: "Springfield", veteran: "I am not a protected veteran" });
  expect(sent[2].fields).toMatchObject({ full: "Robin Example", school: "Fictional State University", office: "Springfield South", sql: "4", upd: "on" });
  expect(sent[0].files.resume).toEqual({ name: "Robin_Example_Acorn_Backend_Resume.pdf", sha256: rig.hash("a1") });
  expect(sent[0].files.letter).toEqual({ name: "Robin_Example_Acorn_Backend_Cover_Letter.pdf", sha256: rig.hash("a1", "cover_letter") });
  expect(sent[1].files.resume.sha256).toBe(rig.hash("b1"));
  expect(sent[2].files.cv.sha256).toBe(rig.hash("c1"));
  expect((await rig.attempt("a1")).evidence).toMatchObject({ reference: "ACORN-1001-1", submitted_by: "applicant" });
  // B: no answers in the log
  expect(rig.log).not.toMatch(/robin|555|Female|Springfield|\d{8}/i);
  // C: a finished application can't be started again
  expect((await rig.call("/api/runs", { applications: ["a1"] })).status).toBe(409);
});

test("C: pause, resume, skip and stop; no second run or attempt", async ({ rig }) => {
  await rig.start("a1", "b1", "c1");
  await rig.until("a1", "working");
  await rig.panel.click("[data-op=pause]");
  await rig.runStatus("paused");
  await rig.web.waitForTimeout(1500);
  const acorn = await rig.tab("acorn"), before = await acorn.locator("#why").inputValue();
  await rig.web.waitForTimeout(2500);
  expect(await acorn.locator("#why").inputValue()).toBe(before);
  expect((await rig.attempt("a1")).state).toBe("working");
  expect((await rig.call("/api/runs", { applications: ["a2"] })).status).toBe(409);
  await acorn.fill("#last", "Paused"); // editing doesn't end a pause
  await rig.web.waitForTimeout(7000);
  expect((await rig.call("/api/run")).data.run.status).toBe("paused");
  expect(await acorn.locator("#why").inputValue()).toBe(before);
  await rig.web.click("#resume");
  await rig.until("a1", "needs_you"); // it differs from My Profile
  await rig.decide("Last name", "Keep the application answer");
  await rig.until("a1", "ready");
  await expect(acorn.locator("#last")).toHaveValue("Paused");
  await rig.press("Skip this application");
  await rig.until("b1", "ready");
  await rig.panel.click("[data-op=stop]");
  await rig.runStatus("stopped");
  expect((await rig.call("/api/run")).data.attempts.map((a: any) => a.state)).toEqual(["skipped", "stopped", "stopped"]);
  await rig.web.waitForTimeout(3000);
  expect(rig.context.pages().some((p) => p.url().includes("cedar"))).toBe(false);
  expect(await rig.sent()).toEqual([]);
});

test("C I: no substitute résumé, and an unsupported site is left to the applicant", async ({ rig }) => {
  await rig.start("n1", "d1", "b1");
  await rig.until("b1", "ready");
  expect(await rig.attempt("n1")).toMatchObject({ status: "Blocked", needs: [{ reason: expect.stringContaining("No résumé") }] });
  expect(await rig.attempt("d1")).toMatchObject({ status: "Blocked", needs: [{ reason: expect.stringContaining("isn't supported") }] });
  expect([...rig.tabs("dogwood"), ...rig.tabs("acorn")]).toEqual([]);
});

test("F: the applicant's edits are never replaced and need no Resume; they survive a reload", async ({ rig }) => {
  await rig.start("a1");
  await rig.until("a1", "working");
  const acorn = await rig.tab("acorn");
  await acorn.locator("#last").pressSequentially("Different", { delay: 20 });
  await rig.until("a1", "needs_you");
  await rig.decide("Last name", "Keep the application answer");
  await rig.until("a1", "ready");
  expect((await rig.call("/api/run")).data.run.status).toBe("running");
  await expect(acorn.locator("#last")).toHaveValue("Different");
  await acorn.fill("#phone", "");
  await acorn.waitForTimeout(8000);
  await rig.until("a1", "ready");
  await expect(acorn.locator("#phone")).toHaveValue("");
  await acorn.reload(); // the decision survives it too
  await expect(acorn.locator("#last")).toHaveValue("Different", { timeout: 20_000 });
  await rig.until("a1", "ready");
  await expect(acorn.locator("#first")).toHaveValue("Robin");
  await expect(acorn.locator("#phone")).toHaveValue("");
});

test("F: a closed tab waits, and only the applicant opens it again; coming back continues by itself", async ({ rig }) => {
  await rig.start("a1");
  await rig.until("a1", "ready");
  await (await rig.tab("acorn")).close();
  await rig.status("a1", "Blocked");
  await rig.web.click("#pause");
  await rig.web.click("#resume");
  await rig.web.waitForTimeout(3000);
  expect(rig.tabs("acorn")).toHaveLength(0);
  await rig.press("Open it again");
  await rig.until("a1", "ready");
  const acorn = await rig.tab("acorn");
  await acorn.goto("http://evil.localhost:8412/elsewhere");
  await rig.status("a1", "Blocked");
  expect(await acorn.locator("#first").inputValue()).toBe("");
  await acorn.goBack();
  await rig.until("a1", "ready");
  expect(rig.tabs("acorn")).toHaveLength(1);
});

test("K: missing answers are given once, here or on the form, and the site's own answer is pointed out", async ({ rig }) => {
  await rig.start("a6");
  await rig.until("a6", "needs_you");
  expect((await rig.attempt("a6")).needs.map((n: any) => n.label)).toEqual(["How did you hear about us?", "Which shift suits you?"]);
  const acorn = await rig.tab("acorn");
  await rig.web.getByLabel("How did you hear about us?").fill("A friend");
  await acorn.fill("#last", "Changed"); // the run page redraws: what is being typed there stays
  await rig.web.waitForTimeout(8000);
  await rig.press("Enter in the form");
  await expect(acorn.locator("#heard")).toHaveValue("A friend", { timeout: 20_000 });
  await acorn.check("#shift1");
  await rig.decide("Last name", "Keep the application answer");
  await rig.until("a6", "ready"); // without Resume
  await expect(acorn.locator("#heard")).toHaveValue("A friend");
  await expect(acorn.locator("#current")).toHaveValue("Fictional Company A"); // the site had taken an old one from the résumé
  const employer = async () => { const a = await rig.attempt("a6"); return [a.status, a.checks.clean, a.checks.details.find((r: any) => r.label === "Current employer")?.status]; };
  expect((await rig.attempt("a6")).checks.details).toContainEqual(expect.objectContaining({ label: "How did you hear about us?", status: "provided" }));
  // against My Profile: a warning, settled once, until the answer changes
  await acorn.fill("#current", "Example Company");
  await rig.until("a6", "needs_you");
  await expect(rig.web.locator("#now .needs")).toContainText("On the form: Example Company. Prepared: Fictional Company A");
  await expect(rig.panel.locator(".needs")).toContainText("Decide on the CareerOps page");
  await rig.decide("Current employer", "Keep the application answer");
  await rig.until("a6", "ready");
  expect(await employer()).toEqual(["Ready to submit", false, "confirmed"]);
  await acorn.waitForTimeout(6000);
  expect(await employer()).toEqual(["Ready to submit", false, "confirmed"]);
  await acorn.fill("#current", "Third Company");
  await rig.until("a6", "needs_you");
  await rig.decide("Current employer", "Use the prepared answer");
  await rig.until("a6", "ready");
  await expect(acorn.locator("#current")).toHaveValue("Fictional Company A");
  expect(await employer()).toEqual(["Ready to submit", false, undefined]); // verified again
  await acorn.click("#submit");
  await rig.until("a6", "submitted");
  expect((await rig.sent())[0].fields).toMatchObject({ heard: "A friend", shift: "1", last: "Changed", current: "Fictional Company A" });
});

test("K: several answers are entered together, also while an earlier one is still being entered", async ({ rig }) => {
  await rig.start("a6");
  await rig.until("a6", "needs_you");
  const { id } = await rig.attempt("a6");
  const answer = (answers: object) => rig.call(`/api/attempts/${id}/answer`, { answers });
  expect((await answer({ "how-did-you-hear-about-us": "A friend", "which-shift-suits-you": "Never" })).status).toBe(422); // all or nothing
  expect((await rig.attempt("a6")).needs).toHaveLength(2);
  expect((await answer({ "how-did-you-hear-about-us": "A friend" })).status).toBe(200);
  expect((await answer({ "which-shift-suits-you": "Late" })).status).toBe(200);
  expect((await answer({ "first-name": "Someone" })).status).toBe(409); // not an open question
  await rig.until("a6", "ready");
  const acorn = await rig.tab("acorn");
  await expect(acorn.locator("#heard")).toHaveValue("A friend");
  await expect(acorn.locator("#shift1")).toBeChecked();
});

test("K: an unreadable control said to be done, the site disagreeing, and going back a page", async ({ rig }) => {
  await rig.start("c1");
  await rig.until("c1", "needs_you");
  const cedar = await rig.tab("cedar"), reason = async () => (await rig.attempt("c1")).needs[0]?.reason;
  await rig.press("I completed this on the form"); // it isn't true: the site will say so
  await cedar.fill("#office", "Springfield");
  await cedar.click("text=Springfield South");
  await expect.poll(async () => JSON.stringify((await rig.attempt("c1")).needs), { timeout: 30_000 }).toContain("Please rate your SQL");
  await cedar.click("#stars");
  await expect(cedar.locator("#cert")).toBeVisible({ timeout: 30_000 });
  await rig.until("c1", "needs_you");
  await cedar.goto("http://cedar.localhost:8412/apply/3001/1"); // to look at something again
  await expect.poll(reason, { timeout: 20_000 }).toContain("went back");
  await cedar.waitForTimeout(5000);
  expect(cedar.url()).toMatch(/3001\/1$/); // not pushed forward while they look
});

test("K: only what the applicant says is for the whole run is used again, and nothing sensitive", async ({ rig }) => {
  await rig.start("a1", "a2");
  await rig.until("a1", "ready");
  const first = await rig.tab("acorn");
  await first.fill("#yp", "8");
  await first.locator("#start").pressSequentially("03012028");
  await first.fill("#why", "Only for this one");
  await first.selectOption("#vet", "n");
  await rig.until("a1", "needs_you");
  await rig.decide("Years of Python", "Keep mine for this whole run");
  await rig.decide("Earliest start date", "Keep the application answer"); // one application's own: "whole run" isn't offered
  await rig.until("a1", "ready");
  await first.click("#submit");
  await rig.until("a2", "ready");
  const second = await rig.tab("acorn");
  await expect(second.locator("#yp")).toHaveValue("8");
  await expect(second.locator("#start")).toHaveValue("2027-02-01");
  await expect(second.locator("#why")).not.toHaveValue("Only for this one");
  await expect(second.locator("#vet")).toHaveValue("");
  const { checks, status } = await rig.attempt("a2");
  expect(checks.details).toContainEqual(expect.objectContaining({ label: "Years of Python experience", status: "confirmed", detail: "Your answer from Acorn Analytics, for this run" }));
  expect(checks.details).toContainEqual(expect.objectContaining({ label: "Are you a veteran?", status: "skipped" })); // visible, not blocking
  expect(status).toBe("Ready to submit");
});

test("K: the checklist follows the page: late changes by the site, its messages, and values it won't keep", async ({ rig }) => {
  await rig.start("a1");
  await rig.status("a1", "Ready to submit");
  const acorn = await rig.tab("acorn");
  const site = (value: string) => acorn.evaluate((v) => { const e = document.querySelector<HTMLInputElement>("#phone")!; e.value = v; e.dispatchEvent(new Event("input", { bubbles: true })); }, value);
  await site("changed by the site");
  await expect(acorn.locator("#phone")).toHaveValue("+1 555 010 0199", { timeout: 10_000 });
  await rig.status("a1", "Ready to submit");
  await acorn.evaluate(() => { document.querySelector(".error")!.textContent = "Enter a valid date"; });
  await rig.status("a1", "Review required");
  expect((await rig.attempt("a1")).needs[0].reason).toContain("Enter a valid date");
  await acorn.evaluate(() => { document.querySelector(".error")!.textContent = ""; });
  await rig.status("a1", "Ready to submit");
  await acorn.evaluate(() => { const e = document.querySelector<HTMLInputElement>("#phone")!; setInterval(() => { e.value = "no"; }, 1000); e.value = "no"; });
  await expect.poll(async () => (await rig.attempt("a1")).needs[0]?.reason, { timeout: 40_000 }).toMatch(/keeps changing|didn't keep/);
  expect((await rig.attempt("a1")).checks.lines).toContainEqual(expect.objectContaining({ name: "Personal information", status: "failed" }));
});

test("K: Go to application shows the existing tab, unchanged; Preview marks the résumé as opened", async ({ rig }) => {
  await rig.start("a1");
  await rig.until("a1", "ready");
  const acorn = await rig.tab("acorn"), pages = rig.context.pages().length;
  await acorn.fill("#why", "Mine"); // wording of one's own isn't a discrepancy
  await acorn.evaluate(() => { (globalThis as any).same = true; });
  const front = () => rig.context.serviceWorkers()[0]!.evaluate(async () => { const w = await chrome.windows.getLastFocused({ populate: true }); return w.tabs!.find((t) => t.active)?.url ?? ""; });
  for (const page of [rig.web, rig.panel]) {
    await page.bringToFront();
    await page.getByRole("button", { name: "Go to application" }).click();
    await expect.poll(front).toContain("acorn");
  }
  expect([await acorn.evaluate(() => (globalThis as any).same), await acorn.inputValue("#why"), rig.context.pages().length]).toEqual([true, "Mine", pages]);
  await expect(rig.panel.locator(".documents")).toContainText("Not opened by you yet");
  for (const page of [rig.web, rig.panel]) {
    const [pdf] = await Promise.all([rig.context.waitForEvent("page"), page.locator(".documents button").first().click()]);
    expect(pdf.url()).toContain("blob:");
    await pdf.close();
  }
  await expect(rig.panel.locator(".documents li").first()).not.toContainText("Not opened");
  await rig.status("a1", "Ready to submit"); // a hint, never a condition
  await acorn.close();
  await expect(rig.web.getByRole("button", { name: "Open it again" })).toBeVisible({ timeout: 10_000 });
});

test("L: a required cover letter that isn't there, a wrong one, and optional extras", async ({ rig }) => {
  await rig.start("a8");
  await rig.until("a8", "needs_you");
  const reasons = async () => (await rig.attempt("a8")).needs.map((n: any) => [n.label, n.reason]);
  expect(await reasons()).toEqual([["Cover letter", "Required here, and none is prepared for this application"], ["Notice period", expect.stringContaining("Filled in by the site")]]);
  const acorn = await rig.tab("acorn");
  await expect(acorn.locator("#talent")).not.toBeChecked(); // the site had ticked it
  await expect(acorn.locator("#salary")).toHaveValue("");
  await rig.decide("Notice period", "Keep the application answer");
  await acorn.setInputFiles("#letter", file("Cover_Letter.pdf", await rig.prepared("a8")));
  await expect.poll(async () => JSON.stringify(await reasons()), { timeout: 20_000 }).toContain("This is the résumé prepared for Acorn Analytics");
  await acorn.setInputFiles("#letter", file("Cover_Letter.pdf")); // another file, the same name
  await expect.poll(async () => JSON.stringify(await reasons()), { timeout: 20_000 }).toContain("doesn't know this file");
  await rig.decide("Cover letter", "Keep this file");
  await rig.until("a8", "ready");
  const { checks, status } = await rig.attempt("a8");
  expect([status, checks.clean]).toEqual(["Ready to submit", false]);
  expect(Object.fromEntries(checks.details.map((r: any) => [r.label, r.status]))).toMatchObject({ "Cover letter": "confirmed", "Notice period": "confirmed", "Desired salary": "skipped", "Join our talent community": "skipped" });
  await acorn.click("#submit");
  await rig.until("a8", "submitted");
  const sent = (await rig.sent())[0];
  expect(sent.fields).toMatchObject({ salary: "", notice: "Two weeks" });
  expect(sent.fields.talent).toBeUndefined();
  expect((await rig.attempt("a8")).sent).toMatchObject({ documents: [sent.files.resume, sent.files.letter], confirmed: ["Cover letter", "Notice period"], open: [] }); // the exact files
});

test("L: an own file can be replaced by the prepared one", async ({ rig }) => {
  await rig.start("a1");
  await rig.status("a1", "Ready to submit");
  const acorn = await rig.tab("acorn");
  await acorn.setInputFiles("#letter", file("random.pdf"));
  await rig.until("a1", "needs_you");
  await rig.decide("Cover letter", "Use the prepared document");
  await rig.until("a1", "ready");
  expect((await rig.attempt("a1")).checks.clean).toBe(true);
  await acorn.click("#submit");
  await rig.until("a1", "submitted");
  expect((await rig.sent())[0].files.letter.sha256).toBe(rig.hash("a1", "cover_letter"));
});
