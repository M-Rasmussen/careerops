// The run page: what needs the applicant now, how the run stands, and the test scenarios with their verdicts.
import { application, draw, el, notifications, openPdf, type Need, type Notifications, type Shown } from "./view";

declare const EXTENSION: string;
const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;
const chosen = new Set(["a6", "a8"]);
let latest: any = null;

const post = (path: string, body: object) => fetch(path, { method: "POST", headers: { "X-CareerOps-Request": "1", "Content-Type": "application/json" }, body: JSON.stringify(body) });

/** The extension looks by itself every 30 seconds; this only makes it look now, or brings a tab to the front. */
async function tell(message: string): Promise<{ problem: string; notifications: Notifications } | null> {
  const reply = await (globalThis as any).chrome?.runtime?.sendMessage(EXTENSION, message).catch(() => null) ?? null;
  $("notifications").textContent = notifications(reply?.notifications ?? null);
  return reply;
}

async function call(path: string, body?: object) {
  const r = body ? await post(path, body) : await fetch(path, { headers: { "X-CareerOps-Request": "1" } });
  const data = await r.json();
  if (body || !r.ok) $("error").textContent = r.ok ? "" : data.detail;
  if (r.ok && data.run) show(data);
  if (body && r.ok) void tell("wake");
  return { ok: r.ok, data };
}

async function act(op: string, a: Shown) {
  if (op !== "show") return void call(`/api/run/${op}`, {});
  const reply = await tell(`show:${a.id}`);
  $("error").textContent = reply ? reply.problem : "The extension doesn't answer.";
}
async function preview(kind: string, a: Shown) { openPdf(new Uint8Array(await (await post(`/api/attempts/${a.id}/preview/${kind}`, {})).arrayBuffer())); }
const answer = (answers: Record<string, string | null>, a: Shown) => void call(`/api/attempts/${a.id}/answer`, { answers });
const decide = (n: Need, choice: string, a: Shown) => void call(`/api/attempts/${a.id}/decide`, { key: n.key, mark: n.mark, choice });
const settle = (a: Shown, submitted: boolean) => {
  if (submitted || confirm("Only say this if the site or your email shows that it was NOT submitted. If you are wrong and apply again, the employer gets it twice.")) void call(`/api/attempts/${a.id}/outcome`, { submitted });
};

function verdict(app: any, a: Shown | undefined, automated: any): string {
  const [group, , , , expected] = app.scenario;
  if (a?.reached.includes(expected)) return "Pass";
  if (a && ["Blocked", "Submitted", "Submission uncertain"].includes(a.status)) return "Fail";
  if (["Security", "Error handling", "Recovery"].includes(group) && automated.passed) return "Pass (automated, nothing to do)";
  return "Unverified";
}

function show(d: any) {
  latest = d;
  const now: Shown[] = d.attempts.filter((a: Shown) => ["working", "needs_you", "ready", "submit_clicked"].includes(a.state));
  const aside: Shown[] = d.attempts.filter((a: Shown) => a.state === "unknown");
  $("status").textContent = `Run: ${d.run.status}${d.run.reason ? ` (${d.run.reason})` : ""}`;
  $("summary").textContent = d.summary && (d.run.status === "done" ? `Finished: ${d.summary}` : d.summary);
  for (const [id, statuses] of Object.entries({ pause: ["running"], resume: ["paused"], stop: ["running", "paused"], start: ["idle", "done", "stopped"] })) $(id).hidden = !statuses.includes(d.run.status);
  draw($("now"), now, () => now.map((a) => application(a, { act, preview, answer, decide })));
  draw($("aside"), aside, () => aside.length ? [el("h2", { textContent: "Submission uncertain" }), ...aside.map((a) => el("p", {}, el("b", { textContent: `${a.employer}: ${a.position}. ` }), `${a.needs.map((n) => n.reason).join(" ")}. ${a.todo} `,
    el("button", { textContent: "Go to application", onclick: () => act("show", a) }), el("button", { textContent: "It was submitted", onclick: () => settle(a, true) }), el("button", { textContent: "It was not submitted", onclick: () => settle(a, false) })))] : []);
  $("automated").textContent = d.automated.text;
  const isOpen = (group: string) => document.querySelector<HTMLDetailsElement>(`[data-group="${group}"]`)?.open ?? ["Normal workflow", "Manual intervention"].includes(group);
  draw($("tests"), [d.applications, d.attempts, d.automated], () => ["Normal workflow", "Manual intervention", "Recovery", "Security", "Error handling"].map((group) => {
    const rows = d.applications.filter((x: any) => x.scenario[0] === group).map((x: any) => {
      const a: Shown | undefined = d.attempts.findLast((y: Shown) => y.app === x.id), [, what, expect, todo] = x.scenario;
      const box = el("input", { type: "checkbox", value: x.id, checked: chosen.has(x.id), onchange: () => { box.checked ? chosen.add(x.id) : chosen.delete(x.id); } });
      box.setAttribute("aria-label", `${x.employer}, ${x.position}`);
      const actual = a ? [a.reached.join(" → "), a.needs.map((n) => (n.label ? `${n.label}: ` : "") + n.reason).join("; "), a.evidence?.reference, a.sent?.documents.length && `Sent: ${a.sent.documents.map((d) => d.name).join(", ")}`].filter(Boolean).join(". ") : "Not run";
      return [box, `${x.employer}: ${x.position}`, what, expect, actual, todo, verdict(x, a, d.automated)];
    });
    const details = el("details", { open: isOpen(group) }, el("summary", { textContent: `${group} tests` }), table(["", "Application", "What is tested", "Expected", "Actual", "What you do", "Verdict"], rows));
    details.dataset.group = group;
    return details;
  }));
  draw($("manual"), d.manual, () => [table(["What is tested", "Expected", "What you do", "Actual", "Verdict"], d.manual.map((m: any) => [m.what, m.expect, m.todo,
    el("span", {}, ...["Pass", "Fail"].map((v) => el("button", { textContent: v === "Pass" ? "It did" : "It didn't", onclick: () => call("/api/manual", { id: m.id, verdict: v }) }))), m.verdict ?? "Unverified"]))]);
}

function table(head: string[], rows: (Node | string)[][]) {
  return el("table", {}, el("thead", {}, el("tr", {}, ...head.map((h) => el("th", { textContent: h })))), el("tbody", {}, ...rows.map((r) => el("tr", {}, ...r.map((c) => el("td", {}, c))))));
}

$("pair").onclick = async () => { $("code").textContent = `Enter this code in the extension's panel: ${(await call("/api/pair", {})).data.code}`; };
$("start").onclick = async () => {
  const applications = latest.applications.map((a: any) => a.id).filter((id: string) => chosen.has(id));
  const { ok, data } = await call("/api/runs", { applications });
  if (!ok && data.confirm && confirm(data.detail)) await call("/api/runs", { applications, confirmed: data.confirm });
};
for (const op of ["pause", "resume", "stop"]) $(op).onclick = () => call(`/api/run/${op}`, {});
for (const button of document.querySelectorAll<HTMLElement>("[data-say]")) button.onclick = () => tell(button.dataset.say!);
void call("/api/run");
void tell("status");
setInterval(() => void call("/api/run"), 2000);
