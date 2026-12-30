// Draws one application the same way on the run page and in the side panel. Plain DOM: this interface is temporary.
export interface Need { key: string; label: string; reason: string; kind: string; options: string[] | null; maxLength: number | null; unreadable: boolean; answerable: boolean; choices: string[]; mark: string; shown: string; expected: string }
export interface Line { name: string; label?: string; step?: string; status: string; detail: string }
export interface Shown {
  id: string; app: string; state: string; status: string; reached: string[]; todo: string; run: number; employer: string; position: string; needs: Need[];
  checks: { lines: Line[]; details: Line[]; text: string; clean: boolean } | null;
  actions: string[]; documents: { kind: string; name: string; opened: boolean }[]; evidence: { reference: string } | null; sent: { documents: { name: string }[] } | null;
}
export interface Handlers {
  act(op: string, attempt: Shown): void;
  preview(kind: string, attempt: Shown): void;
  answer?(answers: Record<string, string | null>, attempt: Shown): void; // only where answers can be given
  decide?(need: Need, choice: string, attempt: Shown): void;
}

type Child = Node | string | null | false | undefined;
export function el<K extends keyof HTMLElementTagNameMap>(tag: K, props: Partial<HTMLElementTagNameMap[K]> = {}, ...children: Child[]): HTMLElementTagNameMap[K] {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c): c is Node | string => !!c));
  return node;
}

const MARK: Record<string, string> = { failed: "✗ Failed", missing: "✗ Missing", conflict: "! Conflicting", attention: "! Requires attention", unverified: "? Unverified",
  provided: "• Entered by you", confirmed: "✓ Confirmed by you", verified: "✓ Verified", skipped: "– Optional, left out", not_applicable: "– Not applicable" };
const ACTION: Record<string, string> = { show: "Go to application", retry: "Try the failed fields again", reopen: "Open it again", skip: "Skip this application" };

/** A warning's two sides, and the applicant's choice between them. */
function decision(n: Need, a: Shown, decide: Handlers["decide"]) {
  const file = n.kind === "file", TEXT: Record<string, string> = { prepared: file ? "Use the prepared document" : "Use the prepared answer", keep_run: "Keep mine for this whole run", keep: file ? "Keep this file" : "Keep the application answer" };
  return el("div", {}, n.shown && el("small", { textContent: `On the form: ${n.shown}${n.expected && `. Prepared: ${n.expected}`}` }), n.shown && el("br"),
    ...decide ? n.choices.map((c) => el("button", { type: "button", textContent: TEXT[c], onclick: () => decide(n, c, a) })) : [el("small", { textContent: "Decide on the CareerOps page, or change it on the form." })]);
}

function answerInput(need: Need) {
  const options = need.options ?? (need.kind === "checkbox" ? ["yes"] : null);
  const input = options ? el("select", { multiple: need.kind === "checkboxes" }, ...["", ...options].map((o) => el("option", { value: o, textContent: o || "Choose…" })))
    : el("input", { type: need.kind === "date" ? "date" : "text", maxLength: need.maxLength ?? 5000 });
  input.name = need.key;
  input.setAttribute("aria-label", need.label);
  return input;
}

/** What needs the applicant, with one button for all their answers. */
function questions(a: Shown, { answer, decide }: Handlers) {
  const form = el("form", { className: "needs" }, el("ul", {}, ...a.needs.map((n) => el("li", {}, n.label && el("b", { textContent: `${n.label}: ` }), n.reason, " ",
    n.choices.length > 0 && decision(n, a, decide),
    answer && (n.unreadable ? el("button", { type: "button", textContent: "I completed this on the form", onclick: () => answer({ [n.key]: null }, a) }) : n.answerable && answerInput(n))))),
    answer && a.needs.some((n) => n.answerable) && el("button", { textContent: "Enter in the form" }));
  form.onsubmit = (event) => {
    event.preventDefault();
    const given = [...form.querySelectorAll<HTMLInputElement | HTMLSelectElement>("[name]")].map((input) => [input.name,
      input instanceof HTMLSelectElement ? [...input.selectedOptions].map((o) => o.value).filter(Boolean).join("|") : input.value.trim()] as const).filter(([, value]) => value);
    if (given.length) answer!(Object.fromEntries(given), a);
  };
  return form;
}

export function application(a: Shown, on: Handlers): HTMLElement {
  const line = (l: Line) => el("li", { className: l.status }, el("b", { textContent: MARK[l.status] }), ` ${l.step ? `${l.step}: ` : ""}${l.label ?? l.name}`, l.detail && el("small", { textContent: ` ${l.detail}` }));
  return el("section", { className: `application ${a.status !== "Ready to submit" ? "" : a.checks?.clean ? "ready" : "ready-yours"}` },
    el("h2", { textContent: `${a.employer}: ${a.position}` }),
    el("p", {}, el("strong", { className: "status", textContent: `${a.status}.` }), a.todo && ` ${a.todo}`),
    el("p", {}, ...a.actions.map((op) => el("button", { type: "button", textContent: ACTION[op], onclick: () => on.act(op, a) }))),
    a.needs.length > 0 && questions(a, on),
    a.checks && el("div", { className: "checks" },
      el("h3", { textContent: `Validation: ${a.checks.text}` }),
      el("ul", {}, ...a.checks.lines.map(line)),
      a.checks.details.length > 0 && el("details", { open: true }, el("summary", { textContent: "Not verified by CareerOps, or left out" }), el("ul", {}, ...a.checks.details.map(line))),
      el("small", { textContent: "Verified means the form shows the prepared value, or yours agrees with it. Entered or confirmed by you means CareerOps relies on your word. Neither says that the employer accepts it." })),
    el("ul", { className: "documents" }, ...a.documents.map((d) => el("li", {}, `${d.name} `, !d.opened && el("b", { textContent: "Not opened by you yet " }),
      el("button", { type: "button", textContent: "Preview", onclick: () => on.preview(d.kind, a) })))));
}

export interface Notifications { sound: boolean; seen: string; allowed: boolean; refused: string }
export function notifications(n: Notifications | null): string {
  if (!n) return "Notifications: the extension doesn't answer. Is it installed in this browser?";
  if (!n.allowed) return "Notifications are BLOCKED for this extension in Chrome. Watch this page instead.";
  if (n.refused) return `Chrome refused the last notification: ${n.refused}`;
  return `Notifications: allowed by Chrome, sound ${n.sound ? "on" : "off"}. ` + (n.seen === "yes" ? "You confirmed that Windows shows them."
    : n.seen === "no" ? "You said Windows didn't show the test. Check Windows Settings > System > Notifications (Google Chrome on, Do not disturb off)."
    : "Not confirmed yet that Windows shows them: use Test notification.");
}

/** Redraws only when something changed, and keeps answers that are being typed. */
export function draw(target: HTMLElement, data: unknown, make: () => Node[]) {
  const now = JSON.stringify(data);
  if (target.dataset.shown === now) return;
  target.dataset.shown = now;
  const typed = [...target.querySelectorAll<HTMLInputElement>("[name]")].map((i) => [i.name, i.value, i === document.activeElement] as const);
  target.replaceChildren(...make());
  for (const [name, value, focused] of typed) {
    const input = target.querySelector<HTMLInputElement>(`[name="${CSS.escape(name)}"]`);
    if (!input) continue;
    input.value = value;
    if (focused) input.focus();
  }
}
export function openPdf(data: Uint8Array<ArrayBuffer>) { window.open(URL.createObjectURL(new Blob([data], { type: "application/pdf" }))); }
