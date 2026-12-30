import { application, draw, notifications, openPdf, type Shown } from "../view";

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;
let where: number | undefined; // the window of the application's tab

async function send(message: unknown) {
  const reply = await chrome.runtime.sendMessage(message);
  $("error").textContent = reply.ok ? "" : reply.error;
  return reply;
}

async function ask(panel: string, more: object = {}) {
  const reply = await send({ panel, ...more });
  $("pair").hidden = reply.ok || reply.error !== "Not paired.";
  $("controls").hidden = !reply.ok;
  if (!reply.ok) return;
  const { run, summary, attempt } = reply.data, n = reply.data.notifications;
  where = reply.data.window;
  $("state").textContent = `Run: ${run.status}${run.reason ? ` (${run.reason})` : ""}. ${summary}`;
  for (const [op, statuses] of Object.entries({ pause: ["running"], resume: ["paused"], stop: ["running", "paused"] })) {
    document.querySelector<HTMLElement>(`[data-op=${op}]`)!.hidden = !statuses.includes(run.status);
  }
  draw($("application"), attempt, () => attempt ? [application(attempt, { act, preview })] : []);
  $("notifications").textContent = notifications(n);
  $<HTMLInputElement>("sound").checked = n.sound;
}

async function act(op: string, a: Shown) {
  if (op !== "show") return ask(op);
  if (where !== undefined) void chrome.sidePanel.open({ windowId: where }).catch(() => {}); // this panel belongs to one window
  const reply = await send(`show:${a.id}`);
  if (reply.ok) $("error").textContent = reply.data.problem;
}

async function preview(kind: string) {
  const reply = await send({ panel: "preview", kind });
  if (reply.ok) openPdf(Uint8Array.from(atob(reply.data), (c) => c.charCodeAt(0)));
}

$("pair").addEventListener("submit", (event) => { event.preventDefault(); void ask("pair", { code: $<HTMLInputElement>("code").value }); });
for (const button of document.querySelectorAll<HTMLElement>("[data-op]")) button.onclick = () => ask(button.dataset.op!);
for (const button of document.querySelectorAll<HTMLElement>("[data-say]")) button.onclick = () => send(button.dataset.say!).then(() => ask("status"));
$("sound").onchange = () => ask("sound", { value: $<HTMLInputElement>("sound").checked });
void ask("status");
setInterval(() => { if (!document.hidden && !$("pair").contains(document.activeElement)) void ask("status"); }, 1500);
