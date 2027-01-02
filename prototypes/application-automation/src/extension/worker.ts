// The only part that talks to CareerOps. It holds the token, opens approved sites and passes messages on; what to fill is
// decided by the API, and there is no submit command. Chrome stops this worker when idle, so all state is in storage.
import { PROTOCOL, type AttemptState, type Notice, type PageMessage, type Tick } from "../protocol";

declare const API: string;
const SITES = ["acorn", "birch", "cedar", "maplefinch"].map((name) => `${name}.localhost`);
const FINISHED: AttemptState[] = ["submitted", "unknown", "not_submitted", "skipped", "blocked", "stopped"];
const PAGE_SILENT_MS = 30_000;

interface Held { attempt: string; claim: string; tab: number; heard: number; submitted?: boolean; reported?: boolean }

class ApiError extends Error { constructor(public status: number, message: string) { super(message); } }

// Content scripts may read extension storage by default; the token must not be reachable from a page's process.
const locked = Promise.all([chrome.storage.local, chrome.storage.session].map((s) => s.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" })));
chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });
chrome.alarms.create("look", { periodInMinutes: 0.5 }); // the shortest Chrome allows

const held = async () => (await chrome.storage.session.get("held")).held as Held | undefined;
const hold = (value: Held | undefined) => value ? chrome.storage.session.set({ held: value }) : chrome.storage.session.remove("held");

// Tabs of uncertain submissions: only watched, for a confirmation that comes late.
const watched = async () => ((await chrome.storage.session.get("watched")).watched ?? []) as Held[];
// Which tab belongs to which application, for "Go to application".
const tabs = async () => ((await chrome.storage.session.get("tabs")).tabs ?? {}) as Record<string, number>;

async function request(op: string, body: object, token?: string): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(`${API}/ext/${op}`, {
      method: "POST", body: JSON.stringify(body), credentials: "omit", redirect: "error",
      headers: { "Content-Type": "application/json", "X-Protocol": String(PROTOCOL), ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    });
  } catch {
    throw new ApiError(0, "CareerOps can't be reached. It continues by itself when CareerOps is back.");
  }
  if (!response.ok) throw new ApiError(response.status, (await response.json().catch(() => ({}))).detail ?? "Request failed.");
  return response;
}

async function call(op: string, body: object = {}): Promise<any> {
  await locked;
  const { token } = await chrome.storage.local.get("token");
  if (!token) throw new ApiError(401, "Not paired.");
  const response = await request(op, body, token as string);
  return op === "document" ? response.arrayBuffer() : response.json();
}

/** A call about the attempt we hold. A click on Submit is always reported before anything else can happen to the attempt. */
async function about(h: Held, op: string, body: object = {}) {
  const ids = { attempt: h.attempt, claim: h.claim };
  if (h.submitted && !h.reported) {
    await call("submit_clicked", ids);
    await hold({ ...h, reported: true });
    if (op === "submit_clicked") return { ok: true };
  }
  return call(op, { ...ids, ...body });
}

let queue: Promise<unknown> = Promise.resolve();
/** One at a time, so two wake-ups never claim or open twice. */
function inTurn<T>(work: () => Promise<T>): Promise<T> {
  const result = queue.then(work, work);
  queue = result.catch(() => {});
  return result;
}

const look = () => inTurn(async () => {
  try {
    const h = await held();
    if (h) {
      try {
        const tick: Tick = await about(h, "tick");
        await announce(tick.notice, tick.state);
        if (!FINISHED.includes(tick.state)) {
          // A hidden page may just be slow, so it is asked before it counts as gone.
          const answers = await chrome.tabs.sendMessage(h.tab, "there").then(() => true, () => false);
          if (!answers && tick.state === "working" && tick.run === "running" && Date.now() - h.heard > PAGE_SILENT_MS) {
            await about(h, "lost", { reason: "The application page didn't load" });
          }
          return;
        }
        if (tick.state === "unknown") await chrome.storage.session.set({ watched: [...(await watched()), h] });
      } catch (error) {
        if (!(error instanceof ApiError && error.status === 410)) throw error; // 410: not ours any more, look again
      }
      await hold(undefined);
    }
    const { attempt, notice } = await call("claim");
    if (attempt) {
      if (!SITES.includes(new URL(attempt.url).hostname)) throw new ApiError(0, "Refused to open a site that isn't approved.");
      const tab = await open(attempt.url);
      await hold({ attempt: attempt.id, claim: attempt.claim, tab, heard: Date.now() });
      await chrome.storage.session.set({ tabs: { ...(await tabs()), [attempt.id]: tab } });
    }
    await announce(notice ?? null, "working");
  } catch (error) {
    if (error instanceof ApiError && error.status !== 401) await chrome.action.setBadgeText({ text: "?" });
  }
});

/** The posting's own tab if it is still open (a restored session), else a new one in a window of its own, so the applicant's
 * other tabs are left alone. Earlier tabs stay open. */
async function open(url: string): Promise<number> {
  const taken = (await watched()).map((w) => w.tab);
  for (const tab of await chrome.tabs.query({})) {
    if (tab.url === url && !taken.includes(tab.id!) && await chrome.tabs.sendMessage(tab.id!, "there").then(() => true, () => false)) return tab.id!;
  }
  const keep = { autoDiscardable: false }; // Chrome may otherwise drop a hidden form and what was entered
  const { window: id } = await chrome.storage.session.get("window");
  if (id !== undefined) {
    const tab = await chrome.tabs.create({ windowId: id as number, url }).catch(() => null);
    if (tab?.id !== undefined) { await chrome.tabs.update(tab.id, keep); return tab.id; }
  }
  const created = await chrome.windows.create({ url, focused: true });
  await chrome.storage.session.set({ window: created!.id });
  const tab = created!.tabs![0]!.id!;
  await chrome.tabs.update(tab, keep);
  return tab;
}

/** Brings the existing tab and its window to the front. Never opens or reloads anything. */
async function show(attempt: string): Promise<string> {
  const tab = await chrome.tabs.get((await tabs())[attempt] ?? -1).catch(() => null);
  if (!tab?.id) return "Its tab is closed.";
  await chrome.tabs.update(tab.id, { active: true });
  const { state } = await chrome.windows.get(tab.windowId);
  await chrome.windows.update(tab.windowId, { focused: true, ...(state === "minimized" ? { state: "normal" as const } : {}) });
  return "";
}

interface NotificationSettings { sound: boolean; seen: string; allowed: boolean; refused: string }
async function settings(): Promise<NotificationSettings> {
  const { sound = true, seen = "", refused = "" } = await chrome.storage.local.get(["sound", "seen", "refused"]);
  return { sound: sound as boolean, seen: seen as string, refused: refused as string, allowed: await chrome.notifications.getPermissionLevel() === "granted" };
}

/** Asks Chrome to show it. Neither Chrome nor this extension can tell whether Windows then displayed it. */
async function notify(id: string, title: string, message: string, stay: boolean): Promise<boolean> {
  const { sound } = await settings();
  const refused = await chrome.notifications.create(id, { type: "basic", iconUrl: chrome.runtime.getURL("icon.png"), title, message, requireInteraction: stay, silent: !sound })
    .then(() => "", (error) => String(error.message)); // never in the way of the application itself
  await chrome.storage.local.set({ refused });
  return !refused;
}

/** Once per event, also after a restart; an event counts as announced only when Chrome accepted the notification. */
async function announce(notice: Notice | null, state: AttemptState) {
  await chrome.action.setBadgeText({ text: ["needs_you", "ready"].includes(state) ? "!" : "" });
  if (!notice) return;
  const announced = ((await chrome.storage.local.get("announced")).announced ?? []) as string[];
  if (announced.includes(notice.id) || !(await settings()).allowed) return;
  if (await notify(notice.id, notice.title, notice.message, !notice.id.startsWith("run:"))) await chrome.storage.local.set({ announced: [...announced.slice(-49), notice.id] });
}

chrome.notifications.onClicked.addListener(async (id) => {
  void chrome.notifications.clear(id);
  if (id === "test") return void chrome.storage.local.set({ seen: "yes" }); // clicked, so it was displayed
  if (!id.startsWith("run:")) return void show(id.split(":")[0]!);
  const page = (await chrome.tabs.query({})).find((tab) => tab.url?.startsWith(`${API}/`));
  if (page) { await chrome.tabs.update(page.id!, { active: true }); await chrome.windows.update(page.windowId, { focused: true }); }
});

const approved = (url: string | undefined) => !!url && SITES.includes(new URL(url).hostname);

async function fromPage(message: PageMessage, sender: chrome.runtime.MessageSender): Promise<unknown> {
  // Only the tabs we opened, while on an approved site (Chrome hides the address of any other site from us).
  if (sender.tab?.id === undefined || !approved(sender.tab.url) || !approved(sender.url)) return null;
  const h = await held();
  if (h?.tab !== sender.tab.id) {
    const others = await watched(), w = others.find((x) => x.tab === sender.tab!.id);
    if (!w || message.op !== "tick" && message.op !== "outcome") return null;
    const result = await call(message.op, { attempt: w.attempt, claim: w.claim, ...(message.op === "outcome" ? { ...message, address: sender.url } : {}) });
    if (message.op === "tick") {
      await announce(result.notice, "working");
      if (result.state === "submitted") await chrome.storage.session.set({ watched: others.filter((x) => x !== w) });
    }
    return result;
  }
  const address = sender.url;
  switch (message.op) {
    case "tick": {
      await hold({ ...h, heard: Date.now() });
      const tick: Tick = await about(h, "tick");
      if (FINISHED.includes(tick.state)) void look();
      else await announce(tick.notice, tick.state);
      return tick;
    }
    case "page": return about(h, "page", { read: message.read, fresh: message.fresh, address });
    case "results": return about(h, "results", { results: message.results });
    case "document": {
      const data: ArrayBuffer = await about(h, "document", { kind: message.kind });
      const hash = [...new Uint8Array(await crypto.subtle.digest("SHA-256", data))].map((b) => b.toString(16).padStart(2, "0")).join("");
      if (hash !== message.sha256) throw new ApiError(409, "The document isn't the one that was planned.");
      return base64(data);
    }
    case "edit": return about(h, "edit", { key: message.key, label: message.label, kind: message.kind, value: message.value, sha256: message.sha256 });
    case "no_form": return about(h, "lost", { reason: "There is no application form on this page" });
    case "submit_clicked": {
      const clicked = { ...h, submitted: true, reported: false }; // kept first: the report may fail, the click must not be forgotten
      await hold(clicked);
      return about(clicked, "submit_clicked");
    }
    case "outcome": return about(h, "outcome", { outcome: message.outcome, evidence: message.evidence, errors: message.errors, address });
  }
}

async function fromPanel(message: { panel: string; code?: string; kind?: string; attempt?: string; value?: boolean }) {
  const op = message.panel;
  if (op === "pair") {
    await locked;
    const instance = crypto.randomUUID();
    const { token } = await (await request("pair", { code: message.code, instance })).json();
    await chrome.storage.local.set({ token });
  } else if (op === "preview") {
    return base64(await (await request("preview", { kind: message.kind }, (await chrome.storage.local.get("token")).token as string)).arrayBuffer());
  } else if (op === "sound") {
    await chrome.storage.local.set({ sound: message.value });
  } else if (op === "seen") {
    await chrome.storage.local.set({ seen: message.value ? "yes" : "no" });
  } else if (["pause", "resume", "skip", "stop", "retry", "reopen"].includes(op)) {
    await call(`run/${op}`);
  }
  if (op !== "status") void look();
  const h = await held(), tab = h && await chrome.tabs.get(h.tab).catch(() => null);
  return { ...(await call("status")), window: tab?.windowId, notifications: await settings() };
}

const base64 = (data: ArrayBuffer) => btoa(Array.from(new Uint8Array(data), (b) => String.fromCharCode(b)).join("")); // messages are JSON

/** What the run page may ask besides "wake". */
async function fromRunPage(message: string) {
  if (message === "test") {
    await chrome.storage.local.set({ seen: "" });
    await notify("test", "CareerOps test notification", "Click this, or say on the page that you saw it.", false);
  } else if (message === "seen" || message === "unseen") {
    await chrome.storage.local.set({ seen: message === "seen" ? "yes" : "no" });
  }
  return { problem: message.startsWith("show:") ? await show(message.slice(5)) : "", notifications: await settings() };
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  const own = sender.id === chrome.runtime.id;
  const panel = own && !!sender.url?.startsWith(chrome.runtime.getURL("panel.html"));
  if (!own) return false;
  if (message.op === "wait") { setTimeout(() => reply(true), Math.min(message.ms, 5000)); return true; }
  const answer = !panel ? inTurn(() => fromPage(message, sender)) : typeof message === "string" ? fromRunPage(message) : fromPanel(message);
  answer.then((data) => reply({ ok: true, data }), (error) => reply({ ok: false, error: error instanceof ApiError ? error.message : "Unexpected error.",
    refused: error instanceof ApiError && [404, 409, 410, 422].includes(error.status) }));
  return true;
});

// The run page may wake the extension, bring a tab it opened to the front and test notifications. It gets no data about
// applications here, and what to do always comes from the API.
chrome.runtime.onMessageExternal.addListener((message, sender, reply) => {
  if (sender.origin !== API || typeof message !== "string") return false;
  if (message === "wake") void look();
  fromRunPage(message).then(reply, () => reply(null));
  return true;
});
chrome.alarms.onAlarm.addListener(() => void look());
chrome.runtime.onStartup.addListener(() => void look());

chrome.tabs.onUpdated.addListener(async (id, change) => {
  if (change.status !== "complete" || (await held())?.tab !== id) return;
  await new Promise((done) => setTimeout(done, 700)); // a new tab is briefly blank
  await inTurn(async () => {
    const h = await held();
    const tab = await chrome.tabs.get(id).catch(() => null);
    if (h?.tab === id && tab?.status === "complete" && !approved(tab.url)) {
      await about(h, "lost", { reason: "The page went to a site that isn't approved" }).catch(() => {});
    }
  });
  void look();
});
chrome.tabs.onRemoved.addListener((id) => void inTurn(async () => {
  await chrome.storage.session.set({ watched: (await watched()).filter((w) => w.tab !== id) });
  const h = await held();
  if (h?.tab === id) await about(h, "lost", { reason: "The application's tab was closed" }).catch(() => {});
}).then(look));
