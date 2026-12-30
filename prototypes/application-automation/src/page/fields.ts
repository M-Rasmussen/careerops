// Reads and fills form controls. Plain page code without any extension API, so another executor or a test can load it.
import type { Evidence, Field, FieldKind, FillResult, PageRead } from "../protocol";
import type { Platform } from "./platforms";

/** Chrome slows the timers of hidden pages down to one a minute, so an executor may supply a wait that isn't affected. */
export const clock = { wait: (ms: number): Promise<unknown> => new Promise((done) => setTimeout(done, ms)) };
const wait = (ms: number) => clock.wait(ms);
const clean = (text: string | null | undefined) => (text ?? "").replace(/\s+/g, " ").trim();
const same = (a: string, b: string) => clean(a).toLowerCase() === clean(b).toLowerCase();
const sameSet = (a: string, b: string) => {
  const set = (x: string) => x.split("|").map((v) => clean(v).toLowerCase()).sort().join("|");
  return set(a) === set(b);
};

async function until<T>(check: () => T | null | undefined | false, ms: number): Promise<T | null> {
  for (const end = Date.now() + ms; ; await wait(50)) {
    const found = check();
    if (found) return found;
    if (Date.now() > end) return null;
  }
}

async function sha256(file: File) {
  return [...new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer()))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

type Input = HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement;
interface Control { key: string; kind: FieldKind; label: string; required: boolean; box: HTMLElement; inputs: Input[] }

// Hidden and off-screen fields are traps for bots or not meant for people: they are neither read nor filled.
const visible = (el: Element) => el.checkVisibility({ opacityProperty: true, visibilityProperty: true })
  && el.getBoundingClientRect().right > 0;

const isCombobox = (el: Input) => el.getAttribute("role") === "combobox";
const optionLabel = (el: Input) => clean(el.labels?.[0]?.textContent) || el.getAttribute("aria-label") || el.value;

function kindOf(inputs: Input[]): FieldKind {
  const el = inputs[0];
  if (!el) return "unsupported";
  if (isCombobox(el)) return "combobox";
  if (el instanceof HTMLTextAreaElement) return "textarea";
  if (el instanceof HTMLSelectElement) return el.multiple ? "unsupported" : "select";
  if (el.type === "checkbox") return inputs.length > 1 ? "checkboxes" : "checkbox";
  return ["text", "email", "tel", "date", "radio", "file"].includes(el.type) ? el.type as FieldKind : "unsupported";
}

/** Sets a value the way the browser does, so frameworks that track their inputs (React) notice the change. */
function type(el: Input, value: string, leave = true) {
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement : el instanceof HTMLSelectElement ? HTMLSelectElement : HTMLInputElement;
  Object.getOwnPropertyDescriptor(proto.prototype, "value")!.set!.call(el, value);
  el.dispatchEvent(new Event("input", { bubbles: true }));
  if (!leave) return;
  el.dispatchEvent(new Event("change", { bubbles: true }));
  el.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
}

export class Form {
  private touched = new Map<string, string>(); // what the applicant entered or cleared themselves
  private last = new Map<string, string>();
  private hashes = new Map<string, string>(); // of files the applicant attached: another one may have the same name
  checking = 0; // possible edits not judged yet
  private filling: HTMLElement | null = null; // the question we are filling right now

  constructor(private p: Platform, private onEdit: (key: string, label: string, kind: FieldKind, value: string, sha256?: string) => void = () => {},
              private root: Document = document) {
    // Clicking a radio button from a script makes the browser send *trusted* events, so "trusted" alone doesn't mean "a
    // person": what the question being filled reports doesn't count.
    for (const name of ["input", "change", "click"]) {
      root.addEventListener(name, (event) => {
        const target = event.target as Element;
        if (!event.isTrusted || this.filling?.contains(target)) return;
        const upload = target instanceof HTMLInputElement && target.type === "file"; // shown only once the site has it
        if (upload && name === "click") return; // opening the file dialog changes nothing
        this.checking++;
        const chosen = upload ? target.files?.[0] : undefined; // a site may empty the control right away
        const contents = chosen ? sha256(chosen).catch(() => "") : undefined;
        const judge = (tries: number) => setTimeout(async () => {
          const hash = await contents;
          if (!this.edited(target, chosen?.name, hash) && tries) return judge(tries - 1);
          this.checking--;
        }, upload ? 250 : 100); // after the page has reacted
        judge(upload ? 40 : 0);
      }, true);
    }
  }

  private edited(target: Element, file?: string, hash?: string): boolean {
    let any = false;
    const all = this.controls();
    const inside = all.filter((c) => c.box.contains(target));
    // a dropdown's list may be drawn outside its question
    for (const c of inside.length ? inside : all.filter((c) => c.kind === "combobox" && c.box !== this.filling)) {
      const value = this.value(c);
      if (c.kind === "unsupported" && inside.length) { // can't be read, so any use of it counts
        this.touched.set(c.key, "");
        this.onEdit(c.key, c.label, c.kind, "");
        any = true;
        continue;
      }
      if (!this.last.has(c.key)) continue;
      if (this.last.get(c.key) === value) {
        if (!hash || value !== file) continue; // not shown yet
        any = true;
        if (this.hashes.get(c.key) === hash) continue; // noted already; otherwise another file with the same name
      }
      this.last.set(c.key, value);
      this.touched.set(c.key, value);
      if (hash) this.hashes.set(c.key, hash);
      this.onEdit(c.key, c.label, c.kind, value, hash);
      any = true;
    }
    return any;
  }

  private controls(): Control[] {
    const seen = new Map<string, number>();
    return [...this.root.querySelectorAll<HTMLElement>(`${this.p.form} ${this.p.question}`)].filter(visible).flatMap((box) => {
      const text = clean(box.querySelector(this.p.label)?.textContent);
      const label = text.replace(/\s*\*$/, "");
      if (!label) return [];
      const inputs = [...box.querySelectorAll<Input>("input, textarea, select")]
        .filter((el) => el.type !== "hidden" && (el.type === "file" || isCombobox(el) || visible(el)));
      const required = text.endsWith("*") || inputs.some((i) => i.required || i.getAttribute("aria-required") === "true");
      const base = label.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/-$/, "").slice(0, 80);
      const n = (seen.get(base) ?? 0) + 1;
      seen.set(base, n);
      return [{ key: n > 1 ? `${base}-${n}` : base, kind: kindOf(inputs), label, required, box, inputs }];
    });
  }

  private find(key: string) { return this.controls().find((c) => c.key === key); }

  private value(c: Control): string {
    const el = c.inputs[0];
    if (!el || c.kind === "unsupported") return "";
    const checked = c.inputs.filter((i) => (i as HTMLInputElement).checked);
    if (c.kind === "radio" || c.kind === "checkboxes") return checked.map(optionLabel).join("|");
    if (c.kind === "checkbox") return checked.length ? "yes" : "";
    if (c.kind === "select") return el.value ? clean((el as HTMLSelectElement).selectedOptions[0]?.textContent) : "";
    if (c.kind === "combobox" && !this.p.chosen && this.options(c).length) return ""; // still searching: nothing is chosen
    if (c.kind === "combobox") return clean(this.p.chosen ? c.box.querySelector(this.p.chosen)?.textContent : el.value);
    if (c.kind === "file") return this.attached(c);
    return el.value;
  }

  private options(c: Control): HTMLElement[] {
    const id = c.inputs[0]!.getAttribute("aria-controls");
    return [...((id && this.root.getElementById(id)) || c.box).querySelectorAll<HTMLElement>("[role=option]")].filter(visible);
  }

  /** The attached file's name, only when the page itself shows it: a hidden input that merely holds a file proves nothing. */
  private attached(c: Control): string {
    const el = c.inputs[0] as HTMLInputElement;
    const held = el.files?.[0]?.name;
    if (held && visible(el)) return held;
    return /[^\s/\\]+\.(?:pdf|docx)\b/i.exec(clean(c.box.innerText))?.[0] ?? "";
  }

  present() { return !!this.root.querySelector(this.p.form); }

  isSubmit(target: EventTarget | null) { return target instanceof Element && !!target.closest(this.p.submit); }

  errors() {
    return [...this.root.querySelectorAll(this.p.error)].filter(visible).map((e) => clean(e.textContent).slice(0, 200)).filter(Boolean);
  }

  confirmation(): Evidence | null {
    const box = this.root.querySelector(this.p.confirmation);
    return box && visible(box) ? {
      heading: clean(box.textContent).slice(0, 120),
      reference: clean(this.root.querySelector(this.p.reference)?.textContent).slice(0, 60),
    } : null;
  }

  read(): PageRead {
    const text = (selector?: string) => clean(selector ? this.root.querySelector(selector)?.textContent : "").slice(0, 300);
    const fields = this.controls().map((c): Field => {
      const value = this.value(c);
      if (!this.checking) this.last.set(c.key, value);
      const el = c.inputs[0];
      const max = el && "maxLength" in el && el.maxLength > 0 ? el.maxLength : undefined;
      const options = c.kind === "select" ? [...(el as HTMLSelectElement).options].filter((o) => o.value).map((o) => clean(o.textContent))
        : c.kind === "radio" || c.kind === "checkboxes" ? c.inputs.map(optionLabel) : undefined;
      return { key: c.key, label: c.label, kind: c.kind, required: c.required, value, byUser: this.touched.has(c.key),
        ...(options ? { options } : {}), ...(max ? { maxLength: max } : {}) };
    });
    return { posting: { employer: text(this.p.employer), position: text(this.p.position) }, step: text(this.p.step), fields,
      errors: this.errors(), canAdvance: !!this.p.next && !!this.root.querySelector(this.p.next) };
  }

  /** Waits for the site to finish reading an uploaded résumé: not busy, and no field changed for a moment. */
  async settle(ms = 8000) {
    const busy = () => !!this.p.busy && !!this.root.querySelector(this.p.busy);
    const values = () => this.controls().map((c) => this.value(c)).join("\n");
    let before = values(), quiet = Date.now();
    await until(() => {
      const now = values();
      if (busy() || now !== before) { before = now; quiet = Date.now(); }
      return Date.now() - quiet > 600;
    }, ms);
  }

  async fill(key: string, value: string, own = false): Promise<FillResult> {
    // The applicant's own entry wins: only another entry of theirs may replace it, and never while they are typing.
    if (this.checking || !own && this.touched.has(key) && this.touched.get(key) !== value) return { key, ok: true, skipped: true };
    if (own) this.touched.set(key, value);
    return this.act(key, async (c) => {
      const problem = await this.set(c, value);
      await wait(120); // let the page re-render before believing it
      const now = this.find(key);
      const kept = now ? this.value(now) : "";
      return problem ?? ((c.kind === "checkboxes" ? sameSet(kept, value) : same(kept, value)) ? null : "The page didn't keep the value");
    });
  }

  async attach(key: string, file: File, own = false): Promise<FillResult> {
    if (this.checking || !own && this.touched.has(key)) return { key, ok: true, skipped: true };
    if (own) { this.touched.delete(key); this.hashes.delete(key); }
    return this.act(key, async (c) => {
      const el = c.inputs[0] as HTMLInputElement;
      const transfer = new DataTransfer();
      transfer.items.add(file);
      el.files = transfer.files;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      const shown = await until(() => { const now = this.find(key); return !!now && this.attached(now) === file.name; }, 4000);
      return shown ? null : "The page didn't accept the file; attach it yourself";
    });
  }

  private async act(key: string, work: (c: Control) => Promise<string | null>): Promise<FillResult> {
    const c = this.find(key);
    if (!c) return { key, ok: false, reason: "The field is no longer on the page" };
    this.filling = c.box;
    try {
      const reason = await work(c);
      const now = this.find(key);
      if (now) this.last.set(key, this.value(now));
      return reason ? { key, ok: false, reason } : { key, ok: true };
    } finally {
      this.filling = null;
    }
  }

  /** Goes to the form's next page. Refuses anything that could be the final submission. */
  advance(): boolean {
    const button = this.p.next ? this.root.querySelector<HTMLElement>(this.p.next) : null;
    if (!button || button.matches(this.p.submit) || /submit|apply|send|finish/i.test(button.textContent ?? "")) return false;
    button.click();
    return true;
  }

  private async set(c: Control, value: string): Promise<string | null> {
    const el = c.inputs[0]!;
    if (c.kind === "radio" || c.kind === "checkbox" || c.kind === "checkboxes") {
      const wanted = value.split("|");
      for (const input of c.inputs as HTMLInputElement[]) {
        const on = c.kind === "checkbox" ? value === "yes" : wanted.some((w) => same(w, optionLabel(input)));
        if (input.checked !== on && (on || c.kind !== "radio")) input.click();
      }
      return null;
    }
    if (c.kind === "select") {
      const matches = [...(el as HTMLSelectElement).options].filter((o) => same(o.textContent ?? "", value));
      if (matches.length !== 1) return "The page doesn't offer this option";
      type(el, matches[0]!.value);
      return null;
    }
    if (c.kind === "combobox") return this.choose(c, el as HTMLInputElement, value);
    type(el, value);
    return null;
  }

  private async choose(c: Control, el: HTMLInputElement, value: string): Promise<string | null> {
    el.focus();
    el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, button: 0 }));
    type(el, value, false);
    const option = await until(() => {
      const found = this.options(c).filter((o) => same(o.textContent ?? "", value));
      return found.length === 1 && found[0];
    }, 2500);
    if (!option) { // never the closest one: clear the search and leave the choice to the applicant
      type(el, "", false);
      el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
      el.blur();
      return "The list has no exact match";
    }
    option.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, button: 0 }));
    option.click();
    el.blur();
    return null;
  }
}
