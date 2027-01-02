import { chromium, expect, test as base, type BrowserContext, type Page } from "@playwright/test";
import { mkdtempSync } from "node:fs";
import * as pages from "./pages.mjs";

const HOSTED = "https://job-boards.greenhouse.io/quince/jobs/4501";
const SITE: Record<string, string> = { [HOSTED]: pages.modern, "https://boards.greenhouse.io/tern/jobs/77": pages.legacy, "https://boards.greenhouse.io/hive/jobs/5": pages.unmarked,
  "https://careers.quince.example/jobs": pages.employer, "https://job-boards.greenhouse.io/embed/job_app": pages.modern, "https://job-boards.greenhouse.io/quince": pages.board, "https://jobs.other.example/": pages.modern,
  "https://job-boards.greenhouse.io/plum/jobs/1": pages.varied, "https://job-boards.greenhouse.io/plum/jobs/2": pages.answered(false), "https://job-boards.greenhouse.io/plum/jobs/3": pages.answered(true),
  "https://job-boards.greenhouse.io/plum/jobs/4": pages.autofill(false), "https://job-boards.greenhouse.io/plum/jobs/5": pages.autofill(true) };

const test = base.extend<{ rig: { context: BrowserContext; panel: Page; form: Page; asked: string[] } }>({
  rig: async ({}, use) => {
    // the real extension folder, unchanged; the sites are answered from here, and the container has no network
    const path = `${process.cwd()}/extension`, asked: string[] = [];
    const context = await chromium.launchPersistentContext(mkdtempSync("/tmp/reader-"), { channel: "chromium", headless: true, args: [`--disable-extensions-except=${path}`, `--load-extension=${path}`] });
    await context.route(/^https?:/, (route) => {
      const url = new URL(route.request().url()), body = SITE[url.origin + url.pathname];
      asked.push(url.origin + url.pathname);
      return body ? route.fulfill({ body, contentType: "text/html" }) : route.abort();
    });
    const worker = context.serviceWorkers()[0] ?? await context.waitForEvent("serviceworker");
    const panel = await context.newPage();
    await panel.goto(`chrome-extension://${new URL(worker.url()).host}/panel.html`);
    const form = await context.newPage(); // in front, as beside the side panel
    await use({ context, panel, form, asked });
    await context.close();
  },
});
const item = (panel: Page, label: string) => panel.locator("#report ol > li", { has: panel.locator("b", { hasText: label }) });

/** What the page's own script does when the applicant opens a list. */
const open = (form: Page, id: string, options: string[], more = "") => form.evaluate(([id, options, more]) => { const box = document.getElementById(id as string)!; box.setAttribute("aria-controls", `${id}-list`);
  document.getElementById(`${id}-list`)?.remove();
  box.insertAdjacentHTML("afterend", `<div role="listbox" id="${id}-list">${(options as string[]).map((o) => `<div role="option" ${more}>${o}</div>`).join("")}</div>`); }, [id, options, more] as const);

test("the current hosted form, without anything the applicant entered", async ({ rig: { panel, form, asked } }) => {
  await form.goto(HOSTED);
  const changed = await form.evaluateHandle(() => { const seen: string[] = []; new MutationObserver((m) => seen.push(`${m.length} changes`)).observe(document, { subtree: true, childList: true, attributes: true, characterData: true });
    for (const e of ["click", "input", "change", "focusin", "submit", "keydown"]) addEventListener(e, () => seen.push(e), true); return seen; });
  await expect(panel.locator("h1")).toHaveText("Platform Engineer");
  await expect(panel.locator(".big")).toHaveText("Quince Orchard");
  const report = panel.locator("#report");
  await expect(report).toContainText("14: 7 required, 7 optional, 0 uncertain");
  await expect(report).toContainText("4501 on board \"quince\"");
  await expect(report.locator("dd").nth(1)).toHaveText("Required. A file is attached, and this reader can't verify which one. Accepts .pdf,.doc,.docx");
  await expect(report.locator("dd").nth(2)).toHaveText("Optional. No attachment seen. Accepts .pdf,.doc,.docx");
  expect(await report.locator("ol > li b").allTextContents()).toEqual(["First Name", "Email", "Country", "Phone", "Resume/CV", "Cover Letter", "Are you authorized to work in the United States?", "Why do you want to join us?",
    "Which languages do you use?", "Have you worked here before?", "How would you describe your gender identity?", "Veteran Status", "I have read the privacy notice and agree to it", "Rate your SQL"]);
  await expect(item(panel, "First Name")).toContainText("up to 255 characters");
  await expect(item(panel, "Why do you want")).toContainText("Long text · Written answer · up to 1000 characters");
  await expect(item(panel, "Which languages")).toContainText("All choices: Python / Go / Rust");
  await expect(item(panel, "Have you worked here")).toContainText("All choices: Yes / No");
  await expect(item(panel, "gender identity")).toContainText("Voluntary demographics");
  await expect(item(panel, "privacy notice")).toContainText("Consent or declaration");
  await expect(item(panel, "Rate your SQL")).toContainText("Unrecognized control (slider)");
  await expect(panel.locator(".check")).toContainText('1 control not recognized: "Rate your SQL"');
  await expect(panel.locator(".check")).toContainText("Question 3, 7, 11, 12: choices not read yet");
  await panel.waitForTimeout(4000); // several more looks
  expect(await panel.locator("body").innerText()).not.toContain("PRIVATE");
  expect(await panel.locator("body").innerText()).not.toContain("42");
  expect(await changed.evaluate((seen) => seen)).toEqual([]); // the page was not touched
  expect(asked).toEqual([HOSTED]); // and nothing else was asked for
});

test("a question that appears after an answer, a list opened by the applicant, and leaving the page", async ({ rig: { panel, form } }) => {
  await form.goto(HOSTED);
  await expect(panel.locator("h1")).toHaveText("Platform Engineer");
  await panel.waitForTimeout(3500);
  await form.evaluate(() => { document.querySelector("#later")!.innerHTML = '<label for="visa">Which visa do you hold? *</label><input id="visa" value="PRIVATE-visa">'; });
  await expect(item(panel, "Which visa")).toContainText("Appeared only after something changed on the form");
  await expect(panel.locator("#report ol .note", { hasText: "Appeared only" })).toHaveCount(1);
  await open(form, "veteran_status", ["Yes", "No"]);
  await open(form, "question_1", ["PRIVATE-filtered"]); // something is chosen in it
  await expect(item(panel, "Veteran Status")).toContainText("doesn't say whether that is all: Yes / No");
  await form.evaluate(() => { document.querySelectorAll("[role=listbox], #later > *").forEach((e) => e.remove()); });
  await expect(panel.locator("#report")).toContainText("No longer on the form: Which visa do you hold?");
  await expect(item(panel, "Veteran Status")).toContainText("Yes / No");
  await expect(item(panel, "Are you authorized")).toContainText("Choices not read yet");
  expect(await panel.locator("body").innerText()).not.toContain("PRIVATE");
  await item(panel, "Are you authorized").getByRole("checkbox").check();
  await panel.fill("#notes", "one is missing");
  await panel.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await panel.bringToFront();
  await panel.click("#copy");
  const text = await panel.evaluate(() => navigator.clipboard.readText());
  expect(text).toContain("[WRONG] Are you authorized");
  expect(text).toContain("Notes: one is missing");
  expect(text).not.toContain("PRIVATE");
  await expect(panel.locator("h1")).toHaveText("No Greenhouse page in this tab"); // the panel's own tab is in front now
});

test("the older form: labels around controls, native lists, contradictions and guesses", async ({ rig: { panel, form } }) => {
  await form.goto("https://boards.greenhouse.io/tern/jobs/77?gh_src=PRIVATE");
  await expect(panel.locator(".big")).toHaveText("Tern Island");
  await expect(item(panel, "First Name")).toContainText("Required");
  await expect(item(panel, "Resume/CV")).toContainText("Optional"); // others are marked, this one isn't
  await expect(item(panel, "Highest degree")).toContainText("All choices: Bachelor / PhD");
  await expect(item(panel, "Desired salary")).toContainText("Marked as required and as optional");
  await expect(item(panel, "Shift preference")).toContainText("it is the nearest one");
  const check = panel.locator(".check");
  await expect(check).toContainText('Can\'t tell whether required: "Desired salary"');
  await expect(check).toContainText('without a control: "Portfolio files"');
  await expect(check).toContainText('heading says "Senior Data Engineer", its title says "Data Engineer"');
  await expect(panel.locator("#report")).toContainText("security check (CAPTCHA)");
  expect(await panel.locator("body").innerText()).not.toContain("PRIVATE");
});

test("a form without any marks is uncertain, not optional", async ({ rig: { panel, form } }) => {
  await form.goto("https://boards.greenhouse.io/hive/jobs/5");
  await expect(panel.locator(".check")).toContainText("marks nothing as required");
  await expect(panel.locator("#report")).toContainText("3: 0 required, 0 optional, 3 uncertain");
  await expect(panel.locator(".check")).toContainText("taken from the address");
});

test("inside an employer's page only the Greenhouse part is read; other pages not at all", async ({ rig: { panel, form } }) => {
  await form.goto("https://careers.quince.example/jobs");
  await expect(panel.locator("h1")).toHaveText("Platform Engineer");
  await expect(panel.locator("#report")).toContainText("Greenhouse form inside https://careers.quince.example");
  await expect(panel.locator("#report")).toContainText('4501 on board "quince"');
  expect(await panel.locator("body").innerText()).not.toContain("PRIVATE");
  await form.goto("https://job-boards.greenhouse.io/quince");
  await expect(panel.locator("h1")).toHaveText("No application form here yet");
  await form.goto("https://jobs.other.example/"); // the same form elsewhere
  await expect(panel.locator("h1")).toHaveText("No Greenhouse page in this tab");
  await expect(panel.locator("#review")).toBeHidden();
});

test("answers in any form leave the report as it was", async ({ rig: { panel, form } }) => {
  const report = panel.locator("#report"), fill = (html: string) => form.evaluate((html) => { document.querySelector("form")!.innerHTML = new DOMParser().parseFromString(html, "text/html").querySelector("form")!.innerHTML; }, html);
  await form.goto("https://job-boards.greenhouse.io/plum/jobs/2");
  await expect(report).toContainText("Which colors?");
  await panel.waitForTimeout(3500);
  await open(form, "many", ["Red", "Blue", "Green"]);
  await expect(item(panel, "Which colors")).toContainText("Red / Blue / Green");
  const before = await report.innerText();
  await fill(pages.answered(true));
  await open(form, "many", ["Green"]); // the list without what was chosen
  await open(form, "one", ["PRIVATE-shift"]);
  await open(form, "nameless", ['Create "PRIVATE-new"']);
  await expect(item(panel, "State")).toContainText("it changed after the form changed: North / South"); // the reader has seen the answered form
  await panel.waitForTimeout(2000);
  const after = await report.innerText();
  // the only difference: the list of states depends on another answer. Not which, and not the new list
  // and that files are attached, never which
  const lines = (text: string) => text.split("\n").map((l) => l.replace(/(· |\. )?(No attachment seen|A file is attached, and.* which one|Whether a file is attached.*reader)/, ""))
    .filter((l) => !/North|changed after the form changed|^Check yourself which file/.test(l));
  expect(lines(after)).toEqual(lines(before));
  expect(after).not.toContain("PRIVATE");
  expect(after).not.toContain("identify your race");
  expect(after).toContain("Veteran status"); // it went away with the answer
});

test("a form that was already answered when the reader first sees it", async ({ rig: { panel, form } }) => {
  await form.goto("https://job-boards.greenhouse.io/plum/jobs/3");
  await expect(panel.locator("#report")).toContainText("Which colors?");
  await panel.waitForTimeout(3500);
  const text = await panel.locator("#report").innerText();
  // The documented limit, exactly: an answer written as plain words into a label, and a native list or voluntary question that an
  // answer brought there before the reader was opened. If this list grows, a protection is gone.
  expect([...new Set(text.match(/PRIVATE-\w+/g))].sort()).toEqual(["PRIVATE-floating", "PRIVATE-race", "PRIVATE-state", "PRIVATE-stray"]);
  expect(text).not.toMatch(/PRIVATE [er]/); // file names
});

test("every dropdown says what is known about its choices; stars, categories and explanations", async ({ rig: { panel, form } }) => {
  await form.goto("https://job-boards.greenhouse.io/plum/jobs/1");
  const check = panel.locator(".check"), has = (label: string, ...texts: string[]) => Promise.all(texts.map((t) => expect(item(panel, label)).toContainText(t)));
  await expect(check).toContainText("Question 2, 5: choices depend on a search");
  await expect(check).toContainText("Question 3, 4, 6, 7: choices not read yet");
  await expect(check).not.toContainText("Enter manually");
  await panel.waitForTimeout(3500);
  await open(form, "a1", ["Yes", "No"]);
  await open(form, "a2", ["One", "Two"], 'aria-setsize="2"');
  await open(form, "degree--0", ["Bachelor"], 'aria-setsize="40"');
  await open(form, "a3", []);
  await open(form, "school--0", ["PRIVATE-school"]);
  await has("country where the job", "Required", "doesn't say whether that is all: Yes / No");
  await has("Race/Ethnicity", "All choices: One / Two", "Voluntary demographics");
  await has("Degree", "Only some choices", "Education");
  await has("Which office", "Choices depend on a search");
  await has("School", "Education", "Choices depend on a search");
  await has("Region", "No choices on the page");
  await has("sponsorship*", "Uncertain", "may be a footnote", "explains more");
  await has("permit*", "Required");
  await has("Notice period", "Uncertain");
  await has("Salary", "Uncertain");
  await has("Nickname", "Uncertain", "the control itself says it isn't");
  await has("Acknowledge", "Required", "Consent or declaration", "explains more", "All choices: Yes / No");
  await has("recruiting SMS", "Messages from the employer");
  await has("demographic data", "Consent or declaration");
  await has("Other Links", "Personal information");
  await expect(panel.locator("#report ol > li", { hasText: "No text on the page is clearly" })).toHaveCount(1);
  expect(await panel.locator("body").innerText()).not.toContain("PRIVATE");
});

const fact = (panel: Page, name: string) => panel.locator(`#report dt:text-is("${name}") + dd`);
const labels = (panel: Page) => panel.locator("#report ol > li b").allTextContents();
const ALL = ["First Name", "Email", "Resume/CV", "Cover Letter", "Degree", "Are you willing to relocate?"];

test("a site that fills the form late, after the first field is entered", async ({ rig: { panel, form } }) => {
  await form.goto("https://job-boards.greenhouse.io/plum/jobs/4");
  await expect(fact(panel, "Résumé")).toContainText("Required. No attachment seen");
  await panel.waitForTimeout(3500);
  expect(await labels(panel)).toEqual(ALL);
  const count = await fact(panel, "Questions").innerText();
  await panel.fill("#notes", "kept");
  await item(panel, "Email").getByRole("checkbox").check();
  await form.focus("#first_name"); // only this starts it; the reader never does
  await panel.waitForTimeout(1500);
  await expect(fact(panel, "Résumé")).toContainText("No attachment seen");
  const seen = async () => {
    await expect(fact(panel, "Résumé")).toContainText("Required. A file is attached, and this reader can't verify which one");
    await expect(fact(panel, "Cover letter")).toContainText("Optional. No attachment seen");
    expect(await labels(panel)).toEqual(ALL);
    await expect(fact(panel, "Questions")).toHaveText(count);
    await expect(panel.locator("#report")).not.toContainText("No longer on the form");
    await expect(panel.locator("#report")).not.toContainText("Appeared only after");
    expect(await panel.locator("body").innerText()).not.toMatch(/PRIVATE|other employer/);
  };
  await seen();
  // the site draws the form again: gone for a moment, then back with new controls
  await form.evaluate(() => { const f = document.querySelector("form")!; const html = f.innerHTML; f.innerHTML = ""; setTimeout(() => { f.innerHTML = html; }, 2500); });
  await expect(panel.locator("h1")).toHaveText("No application form here yet");
  await expect(panel.locator("h1")).toHaveText("Tester");
  await seen();
  await expect(panel.locator("#notes")).toHaveValue("kept");
  await expect(item(panel, "Email").getByRole("checkbox")).toBeChecked();
  // the file is taken out again
  await form.evaluate(() => { document.querySelector("[aria-labelledby=upload-label-resume] .file-upload__filename")!.outerHTML = '<input id="resume" type="file">'; });
  await expect(fact(panel, "Résumé")).toContainText("Required. Whether a file is attached can't be seen"); // a plain control shows only the applicant
  await form.evaluate(() => { document.querySelector("#resume")!.className = "vh"; });
  await expect(fact(panel, "Résumé")).toContainText("Required. No attachment seen");
});

test("a file that was attached before the reader looked", async ({ rig: { panel, form } }) => {
  await form.goto("https://job-boards.greenhouse.io/plum/jobs/5");
  await expect(fact(panel, "Résumé")).toContainText("Required. A file is attached");
  await expect(panel.locator(".check")).toContainText("Check yourself which file is attached: Resume/CV");
  expect(await labels(panel)).toEqual(ALL);
  expect(await panel.locator("body").innerText()).not.toMatch(/PRIVATE|other employer/);
});

test("an upload control that goes away without any sign why", async ({ rig: { panel, form } }) => {
  await form.goto("https://job-boards.greenhouse.io/plum/jobs/4");
  // here only the control says "required", and it goes with the file
  await form.evaluate(() => { document.querySelector("#upload-label-resume .required")!.remove(); document.querySelector("#resume")!.setAttribute("aria-required", "true"); });
  await expect(item(panel, "Resume/CV")).toContainText("Marked in the page's code only");
  await panel.waitForTimeout(3500);
  await form.evaluate(() => { document.querySelector("#resume")!.outerHTML = '<p class="file-upload__filename">PRIVATE.pdf</p>'; });
  await expect(fact(panel, "Résumé")).toContainText("Required. A file is attached");
  await form.evaluate(() => { document.querySelector("[aria-labelledby=upload-label-resume]")!.remove(); });
  await expect(fact(panel, "Résumé")).toContainText("Required. The upload control is gone, so whether a file is attached is unknown");
  expect(await labels(panel)).toEqual(ALL);
});

test("a list opened only for a moment is read, one with an answer in it is not", async ({ rig: { panel, form } }) => {
  await form.goto("https://job-boards.greenhouse.io/plum/jobs/5");
  await expect(item(panel, "relocate")).toBeVisible();
  await panel.waitForTimeout(3500);
  const briefly = (id: string, options: string[]) => form.evaluate(async ([id, options]) => {
    const box = document.getElementById(id as string)!, list = document.createElement("div");
    list.id = `${id}-list`; list.setAttribute("role", "listbox"); list.innerHTML = (options as string[]).map((o) => `<div role="option">${o}</div>`).join("");
    box.setAttribute("aria-controls", list.id); box.setAttribute("aria-expanded", "true"); box.after(list);
    await new Promise((r) => setTimeout(r, 150)); list.remove(); box.removeAttribute("aria-controls"); box.setAttribute("aria-expanded", "false");
  }, [id, options] as const);
  await briefly("q1", ["Yes", "No"]);
  await briefly("degree--0", ["PRIVATE-filtered"]);
  await expect(item(panel, "relocate")).toContainText("Yes / No");
  await panel.waitForTimeout(2000);
  await expect(item(panel, "Degree")).toContainText("Choices not read yet");
  expect(await panel.locator("body").innerText()).not.toContain("PRIVATE");
});
