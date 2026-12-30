// Runs in the application page's isolated world: reads the form, fills what the plan says, notices what the applicant does.
import type { FillResult, PageMessage, Plan, Tick } from "../protocol";
import { clock, Form } from "../page/fields";
import { PLATFORMS } from "../page/platforms";

const CONFIRM_MS = 15_000; // after this without an answer the submission is uncertain; the page is still watched
const sleep = (ms: number) => new Promise((done) => setTimeout(done, ms));
// A hidden page's timers may run only once a minute; the service worker's don't slow down.
clock.wait = (ms) => document.hidden ? chrome.runtime.sendMessage({ op: "wait", ms }).catch(() => sleep(ms)) : sleep(ms);

const unsent: PageMessage[] = []; // what the applicant did while CareerOps couldn't be reached
const loadedAt = Date.now();
let tick: Tick | null = null;
let fresh = true, sent = "", touchedAt = 0, submitAt = 0, formAt = Date.now();
let before: string[] = []; // messages the page already showed when Submit was clicked
let invalid: string[] = []; // what the browser itself refused to submit

// Listens from the start, so an edit made before CareerOps answers isn't missed. In any tab but the run's own, the service
// worker drops everything this script sends.
const form = new Form(PLATFORMS[location.hostname.split(".")[0]!]!, (key, label, kind, value, sha256) => {
  touchedAt = Date.now();
  sent = ""; // judge the page again, even if it reads the same: another file may have the same name
  report({ op: "edit", key, label, kind, value, sha256 });
});

chrome.runtime.onMessage.addListener((_message, _sender, reply) => { reply(true); }); // "are you there?"

class Refused extends Error {}
async function send<T>(message: PageMessage): Promise<T | null> {
  const reply = await chrome.runtime.sendMessage(message);
  if (!reply.ok) throw reply.refused ? new Refused(reply.error) : new Error(reply.error);
  return reply.data;
}

/** For what must not be lost: kept and sent again, in order. What CareerOps refuses (a finished application) is dropped. */
function report(message: PageMessage) {
  unsent.push(message);
  void flush();
}
let flushing: Promise<void> | null = null;
const flush = () => flushing ??= (async () => {
  while (unsent[0]) {
    await send(unsent[0]).catch((error) => { if (!(error instanceof Refused)) throw error; });
    unsent.shift();
  }
})().catch(() => {}).finally(() => { flushing = null; });

async function look() {
  await flush();
  tick = unsent.length ? null : await send<Tick>({ op: "tick" });
  return tick;
}

/** The applicant isn't in the middle of something: longer while the cursor is still in a field they changed. */
const quiet = () => Date.now() - touchedAt > (touchedAt && document.hasFocus() && document.activeElement?.matches("input, textarea, select") ? 5000 : 2000);
const mayFill = () => tick?.run === "running" && tick.state === "working" && quiet();

document.addEventListener("click", (event) => {
  if (!event.isTrusted || !form.isSubmit(event.target)) return;
  submitAt = Date.now();
  before = form.errors();
  invalid = [];
  report({ op: "submit_clicked" });
}, true);
document.addEventListener("invalid", (event) => {
  const el = event.target as HTMLInputElement;
  if (Date.now() - submitAt < 1000) invalid.push(`${el.labels?.[0]?.textContent?.trim() ?? ""} ${el.validationMessage}`.trim());
}, true);

async function fill(plan: Plan) {
  const results: FillResult[] = [];
  for (const item of plan.items) {
    await look();
    if (!mayFill()) break; // paused, stopped or being edited: at most one field later
    if (!item.document) { results.push(await form.fill(item.key, item.value ?? "", item.own)); continue; }
    const { kind, name, sha256 } = item.document;
    try {
      const data = Uint8Array.from(atob((await send<string>({ op: "document", kind, sha256 }))!), (c) => c.charCodeAt(0));
      results.push(await form.attach(item.key, new File([data], name, { type: "application/pdf" }), item.own));
    } catch {
      results.push({ key: item.key, ok: false, reason: "The document couldn't be loaded" });
    }
    await form.settle();
  }
  if (results.length) await send({ op: "results", results });
}

/** Refused only when the site or the browser says so. Messages that were there before the click count last, as they may be old. */
async function judgeSubmission() {
  submitAt ||= Date.now();
  const waited = Date.now() - submitAt, errors = invalid.length ? invalid : form.errors();
  const isNew = invalid.length > 0 || errors.some((e) => !before.includes(e));
  if (errors.length && form.present() && waited > (isNew ? 1500 : 10_000)) await send({ op: "outcome", outcome: "rejected", errors });
  else if (waited > CONFIRM_MS) await send({ op: "outcome", outcome: "unknown" });
}

async function step() {
  if (form.present()) { form.read(); formAt = Date.now(); } // what the applicant changes is judged against this
  if (!(await look())) return;
  const { state, run } = tick!;
  const evidence = form.confirmation();
  if (evidence) return void await send({ op: "outcome", outcome: "confirmed", evidence });
  if (state === "submit_clicked") return judgeSubmission();
  if (!["working", "needs_you", "ready"].includes(state)) return; // uncertain: only watched for a confirmation
  if (!form.present() || !form.read().fields.length) {
    if (state !== "needs_you" && Date.now() - formAt > 12_000) { formAt = Date.now(); await send({ op: "no_form" }); }
    return;
  }
  if (!quiet() || form.checking) return; // an edit not noted yet would look like the site's own change
  const read = form.read(), now = JSON.stringify(read);
  if (now === sent && !fresh && !(state === "working" && run === "running")) return; // nothing changed since it was judged
  const plan = await send<Plan>({ op: "page", read, fresh });
  fresh = false;
  sent = now;
  if (plan?.next === "fill") await fill(plan);
  if (plan?.next === "advance" && quiet() && form.advance()) await clock.wait(3000);
}

void (async () => {
  for (;;) {
    await step().catch(() => {}); // CareerOps away or the extension reloaded: nothing is filled, try again
    if (!chrome.runtime?.id) return; // this copy belongs to an extension that was reloaded
    const seen = tick as Tick | null;
    const idle = seen ? document.hidden && seen.state !== "working" || seen.state === "unknown" : Date.now() - loadedAt > 10_000;
    await clock.wait(idle ? 3000 : 700);
  }
})();
