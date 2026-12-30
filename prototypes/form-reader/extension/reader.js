// Describes the application form on this page, when the side panel asks. Read-only: it looks at labels, control types, options
// and "required" marks. It never reads what was entered, chosen or attached, changes nothing on the page and has no network
// access. tests/readonly.mjs refuses any code here that could. Pages also show answers as ordinary text (chosen values, file names,
// messages, captions), so text is reported only from places known to hold questions, and as it was before anything was answered.
(() => {
  const clean = (text) => (text ?? "").replace(/\s+/g, " ").trim();
  const norm = (text) => clean(text).toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
  const CONTROLS = "input, textarea, select, [contenteditable=true], [role=combobox], [role=listbox], [role=slider], [role=spinbutton], [role=radiogroup], [role=switch], [role=textbox]";
  const KINDS = { text: "Text", email: "Email", tel: "Phone", url: "Web address", number: "Number", date: "Date", textarea: "Long text", radio: "Choose one (radio buttons)",
    checkbox: "Checkbox", checkboxes: "Choose any (checkboxes)", select: "Dropdown", multiselect: "Dropdown, several answers", combobox: "Dropdown with search", file: "File upload" };

  const visible = (el) => !!el && el.checkVisibility({ visibilityProperty: true, opacityProperty: true }) && el.getBoundingClientRect().right > 0;

  /** What an element is for, from its class: "MuiChip-label" gives "mui-chip-label". Generated names with digits are ignored. An id can
   *  be a question's own name ("veteran_status"), so it is used only where asked for. */
  const plain = (name) => (name ?? "").replace(/([a-z])([A-Z])/g, "$1-$2").toLowerCase().replace(/[a-z0-9]*\d[a-z0-9]*/g, "-").replace(/[^a-z]+/g, "-");
  const has = (el, pattern, id = false) => new RegExp(`(^|-)(${pattern})(-|$)`).test(`${plain(el.getAttribute("class"))}-${id ? plain(el.id) : ""}`);
  const ANSWER = "values?|chips?|tags?|tokens?|pills?|file-?names?", MESSAGE = "errors?|messages?|invalid|alerts?|validation|feedback|status";
  const spoken = (el) => el.matches("[aria-live], [role=alert], [role=status], output");

  /** A label's own words, from a copy without the controls, answers and messages in it. A choice's words are the same whether it is
   *  chosen or not, so nothing that looks like an answer is left out there: a gap would show which one was chosen. */
  function words(el, choice = false) {
    if (!el) return "";
    const copy = el.cloneNode(true);
    for (const inner of copy.querySelectorAll("*")) if (inner.matches(`${CONTROLS}, button, [role=button], [role=option], option, script, style, svg`) || spoken(inner) || has(inner, MESSAGE) || !choice && has(inner, `${ANSWER}|selected|selection`)) inner.remove();
    return clean(copy.textContent).slice(0, 400);
  }
  /** Is this element there to name a question? Anything else is not repeated. */
  function names(el) {
    if (!el || spoken(el) || has(el, MESSAGE)) return false;
    for (let up = el; up && !/^(FORM|BODY)$/.test(up.tagName); up = up.parentElement) if (has(up, ANSWER)) return false;
    return /^(LABEL|LEGEND|H[1-6])$/.test(el.tagName) || has(el, "labels?|titles?|questions?|legends?|headings?", true) && !has(el, `${ANSWER}|selected|selection`, true);
  }
  const byIds = (ids) => (ids ?? "").split(/\s+/).map((id) => id && document.getElementById(id)).filter((el) => el && names(el));
  const textOf = (els) => clean(els.map((el) => words(el)).join(" "));
  const GENERIC = /^(attach|upload|choose|browse|select|drop|add|or|enter manually|resume or cv file)\b.{0,40}$/i, FILENAME = /\.\w{2,5}\b/; // a button's text, not a question

  const groupOf = (el, form) => {
    const group = el.parentElement?.closest("fieldset, [role=group], [role=radiogroup]");
    return group && form.contains(group) ? group : null;
  };
  // aria-label is never used: it can hold the answer ("Shade, blue selected"), and nothing tells the two apart
  /** Text a group points to names the group, so it needs no sign of being a label, only none of being an answer. */
  function groupLabels(group) {
    const own = (group?.getAttribute("aria-labelledby") ?? "").split(/\s+/).map((id) => id && document.getElementById(id)).filter((el) => el && (names(el) || !spoken(el) && !has(el, MESSAGE) && !has(el, `${ANSWER}|selected|selection`, true))),
      legend = group?.querySelector(":scope > legend");
    return own.length ? own : legend ? [legend] : [];
  }
  function ownLabels(el) {
    const own = [...(el.labels ?? [])].filter(names);
    return own.length ? own : byIds(el.getAttribute("aria-labelledby"));
  }

  /** Upload places without their control. A site takes the control away once a file is attached, also when it attaches one by itself,
   *  so "no control" never means "not asked for". Found by a label that is just the document's name, or by the signs of a file. */
  const PAPER = /^(resume|cv|curriculum vitae|resume ?(\/|or) ?cv|cover letter)( \([^)]*\))?$/;
  const FILE = /\S\.(pdf|docx?|odt|rtf|txt|pages)\b/i;
  /** Whether a file is there: a yes or no. Its name is looked at for that and never kept or reported. */
  const holdsFile = (box) => [...box.querySelectorAll("*")].some((e) => !has(e, "accepted|types?") && (has(e, "file-?names?") && clean(e.textContent) || !e.children.length && FILE.test(e.textContent) || e.matches('button[aria-label^="remove" i], button[aria-label^="delete" i], button[aria-label^="replace" i]') || e.tagName === "BUTTON" && /^(remove|delete|replace)\b/i.test(clean(e.textContent))));
  let papers = [];
  function papersOf(form, all) {
    const found = [];
    const groups = [...form.querySelectorAll("[role=group], fieldset, [class*=upload i]")].map((g) => [g, groupLabels(g).length ? groupLabels(g) : nearby(g)]);
    const labelled = [...form.querySelectorAll("label, legend, [class*=label i]")].filter(names).map((l) => [l.parentElement.closest("[role=group], fieldset, [class*=upload i]") ?? l.parentElement, [l]]);
    for (const [box, labels] of [...groups, ...labelled]) {
      const text = norm(textOf(labels).replace(/\*/g, "").replace(/\((required|optional)\)/gi, ""));
      if (!text || !visible(box) || box === form || !form.contains(box) || GENERIC.test(text) || FILENAME.test(text)) continue;
      if (all.some((c) => box.contains(c)) || found.some((f) => f.box.contains(box) || box.contains(f.box))) continue;
      if (PAPER.test(text) || holdsFile(box)) found.push({ box, labels });
    }
    return found;
  }
  /** attached, none, or unknown: a plain file control shows its file only to the applicant. */
  function attachmentOf(el, box) {
    const own = el.closest("[role=group], fieldset, [class*=upload i]"), scope = own && [...own.querySelectorAll("input[type=file]")].every((c) => c === el) && !papers.some((q) => own.contains(q.box) && q.box !== own) ? own : box;
    return scope && holdsFile(scope) ? "attached" : el.matches("input") && visible(el) && el.getBoundingClientRect().width > 2 ? "unknown" : "none";
  }

  /** The box around a control that holds no other question. */
  function boxOf(controls, form) {
    let best = null;
    for (let box = controls[0].parentElement; box && box !== form && form.contains(box); box = box.parentElement) {
      if ([...box.querySelectorAll(CONTROLS)].some((c) => !controls.includes(c) && !c.closest("[aria-hidden=true]") && c.getAttribute("type") !== "hidden" && !c.matches("[role=listbox]")) || papers.some((q) => box.contains(q.box))) break;
      best = box;
    }
    return best;
  }
  /** The nearest label before the control: a guess, and reported as one. */
  const nearby = (box) => box ? [...box.querySelectorAll("label, legend, h3, h4, [class*=label i]")].filter((l) => names(l) && words(l) && !GENERIC.test(words(l)) && !FILENAME.test(words(l))).slice(0, 1) : [];

  function kindOf(el) {
    const role = el.getAttribute("role");
    if (role === "combobox" || el.getAttribute("aria-autocomplete") === "list") return "combobox";
    if (el instanceof HTMLTextAreaElement) return "textarea";
    if (el instanceof HTMLSelectElement) return el.multiple ? "multiselect" : "select";
    if (el instanceof HTMLInputElement) return KINDS[el.type] ? el.type : el.type === "search" ? "text" : null;
    return null; // a custom control
  }

  const helpOf = (controls, group, box) => [...new Set([...[...controls, ...(group ? [group] : [])].flatMap((c) => (c.getAttribute("aria-describedby") ?? "").split(/\s+/)).map((id) => id && document.getElementById(id)),
    ...(box ? box.querySelectorAll("[class*=description i], [class*=help i], [class*=hint i], [class*=instruction i]") : [])])].filter((el) => el && !spoken(el) && !has(el, `${MESSAGE}|${ANSWER}|accepted|types?|counter`) && !has(el, "errors?", true) && words(el));

  /** Signs of "required" on a question. A star counts when it stands apart from the words, or opens or ends them. One inside the text,
   *  raised, or repeated in the explanation may be a footnote: that alone is no answer. */
  function signsOf(controls, labels, group, box, help) {
    const text = textOf(labels), all = [...controls, ...(group ? [group] : [])];
    const apart = labels.flatMap((l) => [...l.querySelectorAll("*")]).filter((s) => clean(s.textContent) === "*" && !spoken(s) && !has(s, MESSAGE));
    const marked = apart.some((s) => s.tagName !== "SUP" && !s.closest("sup"));
    const edge = !apart.length && /^\*|\*$/.test(text), footnote = help.some((h) => /^\*/.test(words(h)));
    return {
      star: marked || edge && !footnote || /\(required\)/i.test(text),
      maybe: text.includes("*"),
      code: [...controls, ...(box ? box.querySelectorAll("[aria-hidden=true][required]") : [])].some((c) => c.hasAttribute("required")) || all.some((c) => c.getAttribute("aria-required") === "true"), // react-select marks a hidden twin
      optional: /\(optional\)|\boptional$/i.test(text.replace(/\*$/, "").trim()),
      denied: all.some((c) => c.getAttribute("aria-required") === "false"),
    };
  }
  function requirement(s) {
    if ((s.star || s.code) && s.optional) return ["uncertain", "Marked as required and as optional"];
    if (s.star && s.denied && !s.code) return ["uncertain", "The label says required, the control itself says it isn't"];
    if (s.star || s.code) return ["required", s.star ? "" : "Marked in the page's code only, without a clear star"];
    if (s.maybe) return ["uncertain", "There is a star in the text, but it may be a footnote"];
    return [s.optional || s.denied ? "optional" : "unmarked", ""];
  }

  const CATEGORY = [ // first match wins
    ["Résumé", (q) => q.kind === "file" && /\b(resume|cv|curriculum)\b/.test(q.about)],
    ["Cover letter", (q) => q.kind === "file" && /cover[ _-]?letter/.test(q.about)],
    ["Other document", (q) => q.kind === "file"],
    ["Résumé", (q) => q.kind === "textarea" && /\b(resume|cv)\b/.test(q.about) && q.about.length < 60],
    ["Cover letter", (q) => q.kind === "textarea" && /cover[ _-]?letter/.test(q.about) && q.about.length < 60],
    ["Messages from the employer", (q) => /\b(sms|text(ing)? (you|me|messag\w*)|text messag\w*|marketing|hear about (other|related|future) .*(jobs?|opportunit\w*))\b/.test(q.about)],
    ["Consent or declaration", (q) => /\b(i (certify|agree|consent|understand|confirm|attest|have read)|acknowledge\w*|certify|attest|consent|double-?check|privacy (policy|notice)|terms (of|and)|signature|gdpr|retain my|data protection)\b/.test(q.about)],
    ["Voluntary demographics", (q) => q.demographic || /\b(gender|race|racial|ethnic\w*|hispanic|latino|latinx|veteran|disabilit\w+|sexual orientation|transgender|lgbt\w*|pronouns?|neurodivers\w*)\b/.test(q.about)],
    ["Education", (q) => q.education || /^(school|university|college|(highest )?degree|discipline|field of study|major|gpa|(start|end|graduation) (date )?(month|year))( name| obtained| \(.*)?$/.test(q.name)],
    ["Personal information", (q) => /^((legal |preferred )?(first|last|middle|full|legal|preferred|given|family) name|name|e-?mail.*|(mobile |cell )?phone.*|country|location( \(.*)?|city.*|(legal |home |mailing )?address|zip.*|postal.*|linkedin.*|github.*|website.*|portfolio.*|twitter.*|personal (site|website).*|(other )?links?)$/.test(q.name)],
    ["Written answer", (q) => q.kind === "textarea"],
    ["Screening question", () => true],
  ];

  const PLACE = /^(location|city|address|school|university|college|employer)\b/, PLACE_ID = /(^|-)(location|city|address|school|university|college)(-|$)/;
  /** The choices, and how sure that is: complete, seen (no word on completeness), partial, closed, search, none, unknown.
   *  A list may be filtered by what was typed, lack what was chosen, or depend on another answer, and so give the answer away. Only the
   *  first one is kept, and a list that opens is read only while its box shows its placeholder: nothing typed and nothing chosen. */
  function optionsOf(q, controls, el, memory) {
    if (["select", "multiselect", "radio", "checkboxes"].includes(q.kind)) {
      const now = q.kind.endsWith("select") ? [...el.options].filter((o) => o.getAttribute("value") !== "" && !o.disabled).map((o) => clean(o.textContent)) : controls.map((c) => clean([...(c.labels ?? [])].map((l) => words(l, true)).join(" ")) || "(no text)");
      if (!memory.options || !settled) memory.options = now;
      if (JSON.stringify(now) !== JSON.stringify(memory.options)) memory.changed = true;
      return [memory.options, memory.changed ? "partial" : memory.options.length ? "complete" : "none"];
    }
    if (q.kind !== "combobox") return [null, null];
    if (PLACE.test(q.about) || PLACE_ID.test(plain(el.id))) return [null, "search"]; // the suggestions show what was typed
    const box = el.parentElement?.closest("[class*=control i]"), inside = box ? [...box.querySelectorAll("*")] : [];
    const waiting = inside.some((e) => has(e, "placeholder")), filled = inside.some((e) => has(e, "(single|multi)-values?|chips?|tags?|tokens?|pills?"));
    memory.readable ||= waiting || filled;
    const list = document.getElementById(el.getAttribute("aria-controls") || el.getAttribute("aria-owns") || "");
    if (list && !memory.readable) memory.state = "unknown";
    if (list && waiting && !filled && (!memory.options || memory.state === "partial")) {
      const now = [...list.querySelectorAll("[role=option]")], size = Number(now[0]?.getAttribute("aria-setsize"));
      const all = [...new Set([...(memory.options ?? []), ...now.map((o) => clean(o.textContent))])];
      memory.state = !all.length ? "search" : list.getAttribute("aria-busy") === "true" || size > all.length ? "partial" : size === all.length ? "complete" : "seen";
      if (all.length) memory.options = all;
    }
    return [memory.options ?? null, memory.state ?? "closed"];
  }

  function findForm() {
    const isApplication = (f) => !!f.querySelector("input[type=file]") || !!f.querySelector("input[type=email], input[autocomplete=email], input[id*=email i]") && f.querySelectorAll("input, textarea, select").length > 4;
    const forms = [...document.forms].filter(isApplication).sort((a, b) => b.elements.length - a.elements.length);
    if (forms.length) return { form: forms[0], others: forms.length - 1 };
    const box = document.querySelector("#application, #application-form, #application_form, [class*=application-form i], [class*=application--form i]");
    return box && isApplication(box) ? { form: box, others: 0 } : null;
  }

  /** Sites draw their controls again, so a question is known by its id or name; choices share a name and need their id. */
  const memoryKey = (el) => el.id || !["radio", "checkbox"].includes(el.type) && el.getAttribute("name") || el;

  function question({ el, controls, kind, type, labels, guessed, marker, box, memory }) {
    // What a question says is fixed once the form has settled, or when it first appears after that: later text may be an answer.
    const help = helpOf(controls, marker, box), signs = signsOf(controls, labels, marker, box, help);
    if (!settled || memory.text === undefined) { memory.text = textOf(labels); memory.guessed = guessed; memory.more = help.length > 0; }
    memory.star ||= signs.star; memory.code ||= signs.code; memory.maybe ||= signs.maybe; // the mark may go away with the answer
    const [required, note] = requirement({ ...signs, star: memory.star, code: memory.code, maybe: memory.maybe });
    const text = clean(memory.text.replace(/^\s*\*|\*\s*$/g, "").replace(/\((required|optional)\)/gi, "")).slice(0, 300);
    const about = norm(`${text} ${type === "file" || kind === "textarea" ? `${el.id} ${el.getAttribute("name") ?? ""}`.replace(/[_\-[\]]/g, " ") : ""}`);
    const q = { label: text, kind, required, notes: [], about, name: norm(text), education: !!el.closest("[id*=education i], [class*=education i]"),
      demographic: !!el.closest("[id*=demographic i], [class*=demographic i], [id*=eeoc i], [class*=eeoc i]") };
    if (note) q.notes.push(note);
    if (!text) q.notes.push("No text on the page is clearly this question's. Look at the form");
    else if (memory.guessed) q.notes.push("The page doesn't connect this text to the control: it is the nearest one");
    if (memory.more) q.notes.push("The form explains more about this question. That text isn't in this report: read it there");
    if (!kind) q.notes.push(`Unrecognized control (${el.getAttribute("role") || type || el.tagName.toLowerCase()})`);
    q.memory = memory;
    if (kind === "file") q.attachment = attachmentOf(el, box);
    return q;
  }

  function questionsOf(form) {
    const all = [...form.querySelectorAll(CONTROLS)].filter((el) => !(el instanceof HTMLInputElement && ["hidden", "submit", "button", "image", "reset"].includes(el.type)));
    const lists = new Set(all.map((el) => el.getAttribute("aria-controls") || el.getAttribute("aria-owns")).filter(Boolean)); // a dropdown's open list belongs to it
    papers = papersOf(form, all.filter((c) => !c.closest("[aria-hidden=true]")));
    const known = new Set(all), used = new Set(), found = [];
    let hidden = 0;
    for (const el of all) {
      if (lists.has(el.id)) continue;
      if (used.has(el) || el.closest("[aria-hidden=true]")) { if (!used.has(el)) hidden++; continue; } // also traps for bots
      if (!(el instanceof HTMLInputElement) && [...el.querySelectorAll(CONTROLS)].some((inner) => known.has(inner) && !inner.closest("[aria-hidden=true]"))) continue; // a wrapper: its control follows
      const custom = visible(el) || [...(el.labels ?? [])].some(visible);
      const type = el instanceof HTMLInputElement ? el.type : "";
      if (!custom && !(["file", "radio", "checkbox"].includes(type) || el.getAttribute("role") === "combobox") || !visible(el.parentElement?.closest("div, fieldset, li, p, section, form"))) { hidden++; continue; }
      let kind = kindOf(el), controls = [el];
      const group = groupOf(el, form), named = groupLabels(group), choiceBox = group && named.length ? group : null;
      if (type === "radio") controls = all.filter((c) => c instanceof HTMLInputElement && c.type === "radio" && (el.name ? c.name === el.name : groupOf(c, form) === group));
      if (type === "checkbox" && textOf(named)) controls = all.filter((c) => c instanceof HTMLInputElement && c.type === "checkbox" && groupOf(c, form) === group);
      if (type === "checkbox" && (controls.length > 1 || textOf(named))) kind = "checkboxes";
      controls.forEach((c) => used.add(c));

      const memory = remembered.get(memoryKey(el)) ?? {}, box = type === "radio" || kind === "checkboxes" ? choiceBox ?? boxOf(controls, form) : boxOf(controls, form), marker = type === "radio" || type === "checkbox" || type === "file" ? group : null;
      remembered.set(memoryKey(el), memory);
      const own = type === "radio" || kind === "checkboxes" ? [] : ownLabels(el), usable = (els) => { const t = textOf(els); return t && !GENERIC.test(t) && !(type === "file" && FILENAME.test(t)); };
      let labels = (type === "file" ? [named, own] : [own, named]).find(usable), guessed = false;
      if (!labels) { labels = nearby(box); guessed = true; }
      found.push({ q: question({ el, controls, kind, type, labels, guessed, marker, box, memory }), controls, el });
    }
    for (const { box, labels } of papers) {
      const memory = remembered.get(box.id || box) ?? {};
      remembered.set(box.id || box, memory);
      found.push({ q: question({ el: box, controls: [box], kind: "file", type: "file", labels, guessed: false, marker: null, box, memory }), controls: [], el: box });
    }
    found.sort((a, b) => a.el.compareDocumentPosition(b.el) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1);
    const counts = new Map();
    const questions = found.map(({ q, controls, el }) => {
      const base = `${q.kind}|${q.label}`, n = (counts.get(base) ?? 0) + 1;
      counts.set(base, n);
      const key = `${base}|${n}`, category = CATEGORY.find(([, test]) => test(q))[0];
      const limit = Number(el.getAttribute("maxlength")) || null;
      const [options, choices] = optionsOf(q, controls, el, q.memory);
      return { key, label: q.label, kind: q.kind ? KINDS[q.kind] : null, category, required: q.required, notes: q.notes, limit,
        options, choices, attachment: q.attachment, accept: q.kind === "file" ? clean(el.getAttribute("accept")) : "" };
    });
    // no mark at all: on a form that marks others it means optional; on one that marks nothing it means nothing
    const marks = questions.some((q) => q.required === "required");
    for (const q of questions) {
      if (q.required !== "unmarked") continue;
      q.required = marks ? "optional" : "uncertain";
      if (!marks) q.notes.push("This form marks nothing as required");
    }
    return { questions, hidden };
  }

  /** From the address only: other parts of it can identify the applicant and are left out. */
  function posting() {
    const url = new URL(location.href), at = (name) => clean(url.searchParams.get(name)).slice(0, 80);
    const path = /^\/([\w-]+)\/jobs\/(\d+)/.exec(url.pathname);
    return { host: url.host, board: path?.[1] ?? at("for"), id: path?.[2] ?? (at("token") || at("gh_jid")) };
  }

  function titles(board) {
    const title = /^job application for (.+) at (.+?)\s*$/i.exec(clean(document.title));
    const heading = [...document.querySelectorAll("h1")].filter(visible).map(words).find(Boolean) ?? "";
    const company = clean(document.querySelector(".company-name")?.textContent).replace(/^at /i, "");
    const logo = clean(document.querySelector("img[alt$=' logo' i]")?.getAttribute("alt")).replace(/ logo$/i, "");
    const employer = title?.[2] ?? (company || logo);
    return { position: heading || title?.[1] || "", employer: employer || board, employerFrom: employer ? "" : "taken from the address",
      differs: heading && title && norm(heading) !== norm(title[1]) ? `The page's heading says "${heading}", its title says "${title[1]}"` : "" };
  }

  // Only captions known to be the form's own. Any other may hold an answer ("Remove <choice>") and isn't repeated.
  const BUTTONS = /^(attach|upload( a)?( file)?|browse|choose( a)? file|dropbox|google drive|enter manually|paste|add another|locate me|autofill( with my ?greenhouse)?|apply( now)?|submit( application)?)$/i;

  // Kept while the page is open, never stored. Questions that show up or go away after the form had settled depend on an answer.
  let settled = null, before = "", place = "", strays = [], covered = false;
  const known = new Map(), later = new Set(), captions = new Set(), remembered = new Map();

  function report() {
    const at = posting();
    if (place !== `${at.board}|${at.id}`) { place = `${at.board}|${at.id}`; settled = null; before = ""; covered = false; for (const kept of [known, later, captions, remembered]) kept.clear(); }
    const found = findForm(), base = { posting: at, ...titles(at.board), embedded: window !== top ? location.ancestorOrigins?.[0] ?? "another page" : "" };
    if (!found) return { form: false, ...base };
    const { form, others } = found, { questions: all, hidden } = questionsOf(form);
    // Which voluntary question follows depends on the answer to the one before, so there only the first state is ever shown.
    const sensitive = (q) => q.category === "Voluntary demographics", questions = all.filter((q) => !settled || !sensitive(q) || settled.has(q.key));
    for (const q of questions) { // the control takes its "required" mark and file types with it when it goes
      const old = q.attachment && known.get(q.key);
      if (old?.required === "required" && q.required !== "required") { q.required = "required"; q.notes = old.notes; }
      if (old) q.accept ||= old.accept;
    }
    const keys = JSON.stringify(questions.map((q) => q.key));
    if (settled) for (const q of questions) if (!settled.has(q.key)) later.add(q.key);
    if (!settled) {
      strays = [...form.querySelectorAll("label[for]")].filter((l) => visible(l) && !document.getElementById(l.getAttribute("for")) && names(l)).map((l) => words(l)).filter((t) => t && !GENERIC.test(t) && !FILENAME.test(t));
      covered = hidden > 0;
      if (keys === before && questions.length) settled = new Set(questions.map((q) => q.key));
    }
    before = keys;
    for (const q of questions) { q.later = later.has(q.key); known.set(q.key, q); }
    const shown = new Set(questions.map((q) => q.key)), order = [...(settled ?? [])];
    order.forEach((key, i) => {
      const old = known.get(key), typed = old.attachment && questions.some((q) => q.category === old.category); // "Enter manually" took its place
      if (!shown.has(key) && (sensitive(old) || old.attachment && !typed)) questions.splice(questions.findIndex((q) => q.key === order[i - 1]) + 1, 0, old.attachment ? { ...old, attachment: "gone" } : old);
    });
    const now = new Set(questions.map((q) => q.key));
    for (const b of form.querySelectorAll("button, [role=button]")) if (visible(b) && BUTTONS.test(clean(b.textContent))) captions.add(clean(b.textContent));
    const frames = [...document.querySelectorAll("iframe")].map((f) => f.getAttribute("src") ?? "");
    return { form: true, ...base, questions, gone: [...known.values()].filter((q) => settled && !now.has(q.key)).map((q) => q.label), hidden: covered, others, stray: strays,
      captcha: frames.some((s) => /recaptcha|hcaptcha|turnstile/i.test(s)), frames: [...form.querySelectorAll("iframe")].filter((f) => visible(f) && !/recaptcha|hcaptcha|turnstile/i.test(f.getAttribute("src") ?? "")).length,
      buttons: [...captions] };
  }

  // A list may be open for less time than there is between two looks. This notices it at once, under the same rules as any look.
  let watching = false;
  function watch() {
    if (watching) return;
    watching = true;
    new MutationObserver(() => {
      const fresh = [...document.querySelectorAll("[aria-controls], [aria-owns]")].some((el) => { const memory = remembered.get(memoryKey(el)); return memory && !memory.options && document.getElementById(el.getAttribute("aria-controls") || el.getAttribute("aria-owns")); });
      const found = fresh && findForm();
      if (found) questionsOf(found.form);
    }).observe(document, { subtree: true, childList: true, attributeFilter: ["aria-controls", "aria-owns", "aria-expanded"] });
  }

  chrome.runtime.onMessage.addListener((message, _sender, reply) => {
    if (message !== "describe" || window !== top && !findForm()) return;
    watch();
    try { reply(report()); } catch (error) { reply({ form: false, failed: String(error?.name) }); }
  });
})();
