// The report in the side panel: plain words first, details below. Asks the open tab for a description; stores and sends nothing.
const $ = (id) => document.getElementById(id);
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter(Boolean));
  return node;
}
const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
/** What is known about a question's choices. Every question with choices has exactly one of these. */
const CHOICES = {
  complete: "All choices",
  seen: "Choices seen when the list was opened; the page doesn't say whether that is all",
  partial: "Only some choices: the list was still loading, or it changed after the form changed",
  closed: "Choices not read yet. They can be read only while the list is open and nothing is typed or chosen in it. If you opened it and still see this, something, perhaps an autofill, had answered it",
  search: "Choices depend on a search, so they aren't read: they would show what was typed",
  none: "No choices on the page",
  unknown: "Choices unknown: this kind of list can't be read safely",
};
/** Whether a file is there. Which one it is, this reader can't check: it has no file to compare with and doesn't read names. */
const ATTACHMENT = {
  attached: "A file is attached, and this reader can't verify which one",
  none: "No attachment seen",
  unknown: "Whether a file is attached can't be seen by this reader",
  gone: "The upload control is gone, so whether a file is attached is unknown",
};
const WORD = { required: "Required", optional: "Optional", uncertain: "Required or optional? Uncertain" };

function documentLine(d, category) {
  const mine = d.questions.filter((q) => q.category === category);
  if (!mine.length) return "Not found. That isn't proof that the form doesn't ask for it: look at the form";
  const strongest = ["required", "uncertain", "optional"].find((r) => mine.some((q) => q.required === r));
  const accept = [...new Set(mine.map((q) => q.accept).filter(Boolean))].join(", ");
  const file = mine.find((q) => q.attachment);
  return WORD[strongest] + (file ? `. ${ATTACHMENT[file.attachment]}` : "") + (accept ? `. Accepts ${accept}` : "") + (mine.some((q) => q.kind === "Long text") ? ". Can also be typed" : "");
}

/** What deserves a look first, in plain words. */
function concerns(d) {
  const list = [], names = (qs) => qs.map((q) => `"${q.label || "no text"}"`).join(", ");
  const unknown = d.questions.filter((q) => !q.kind), uncertain = d.questions.filter((q) => q.required === "uncertain"), numbered = (state) => d.questions.flatMap((q, i) => q.choices === state ? [i + 1] : []);
  if (unknown.length) list.push(`${count(unknown.length, "control")} not recognized: ${names(unknown)}`);
  if (uncertain.length) list.push(uncertain.length === d.questions.length ? "This form marks nothing as required, so every question is uncertain" : `Can't tell whether required: ${names(uncertain)}`);
  if (d.stray.length) list.push(`Text that looks like a question, but without a control: ${d.stray.map((s) => `"${s}"`).join(", ")}`);
  const files = d.questions.filter((q) => ["attached", "gone"].includes(q.attachment)).map((q) => q.label);
  if (files.length) list.push(`Check yourself which file is attached: ${files.join(", ")}. A site can attach an older one by itself`);
  if (d.differs) list.push(d.differs);
  if (d.employerFrom) list.push("The employer's name isn't on the page; it was taken from the address");
  if (!d.posting.id) list.push("No posting number in the address");
  if (d.others) list.push(`${count(d.others, "other form")} on this page that also ${d.others === 1 ? "looks" : "look"} like an application`);
  if (d.frames) list.push(`${count(d.frames, "part")} of the form ${d.frames === 1 ? "comes" : "come"} from another site and can't be read`);
  for (const [state, text] of Object.entries(CHOICES)) if (state !== "complete" && numbered(state).length) list.push(`Question ${numbered(state).join(", ")}: ${text[0].toLowerCase()}${text.slice(1)}`);
  return list;
}
function limits(d) {
  return ["Only what is on the page now is listed. Questions that depend on an answer, or are on a later page, appear here once they appear there.",
    "Optional means: not marked as required, on a form that marks other questions. The employer may still insist when you submit.",
    "Section headings and explanations aren't repeated here. A question can mean more than its label says.",
    d.questions.some((q) => q.category === "Voluntary demographics") && "Voluntary questions that appear after an answer are never listed, because that would show the answer.",
    d.questions.some((q) => q.later) && "A question that appeared later can hint at the answer before it. Check that before you share this report.",
    d.hidden && "Hidden fields are left out: parts of other controls, traps for bots, or questions not shown yet.",
    d.captcha && "The page uses a security check (CAPTCHA). It is always yours to complete.",
    d.buttons.length && `Buttons on the form: ${d.buttons.join(", ")}. Others aren't repeated, as a caption can contain an answer.`].filter(Boolean);
}
const facts = (d) => {
  const by = (r) => d.questions.filter((q) => q.required === r).length, known = d.questions.filter((q) => q.kind).length;
  const kinds = Object.entries(Object.groupBy(d.questions.filter((q) => !/Résumé|Cover letter|Other document/.test(q.category)), (q) => q.category)).map(([name, qs]) => `${name} ${qs.length}`).join(", ");
  return [["Questions", `${d.questions.length}: ${by("required")} required, ${by("optional")} optional, ${by("uncertain")} uncertain`],
    ["Résumé", documentLine(d, "Résumé")], ["Cover letter", documentLine(d, "Cover letter")],
    ["Other documents", d.questions.filter((q) => q.category === "Other document").map((q) => `${q.label || "no text"} (${q.required})`).join(", ") || "None"],
    ["Controls", `${known} recognized, ${d.questions.length - known} not recognized`], ["Kinds", kinds || "None"],
    ["Form", d.embedded ? `Greenhouse form inside ${d.embedded}` : "On Greenhouse's own page"],
    ["Posting", `${d.posting.id || "unknown"} on board "${d.posting.board || "unknown"}" (${d.posting.host})`]];
};
function describe(q) {
  const list = q.options?.length ? `: ${q.options.length > 12 ? `${q.options.length}, such as ${q.options.slice(0, 8).join(" / ")}` : q.options.join(" / ")}` : "";
  const options = q.choices && CHOICES[q.choices] + list;
  return [[q.kind ?? "Not recognized", q.category, q.limit && `up to ${q.limit} characters`, ATTACHMENT[q.attachment]].filter(Boolean).join(" · "), options].filter(Boolean);
}
const notesOf = (q) => [...q.notes, ...(q.later ? ["Appeared only after something changed on the form"] : [])];

let current = null, shown = "", asked = 0, lastPlace = "";
const wrong = new Set();

function show(d) {
  const text = JSON.stringify(d ?? null);
  if (text === shown) return;
  shown = text;
  const place = d?.form ? `${d.posting.host}|${d.posting.id}|${d.position}` : "";
  if (place && place !== lastPlace) { wrong.clear(); $("notes").value = ""; lastPlace = place; } // not when a form is only drawn again
  current = d?.form ? { ...d, place } : null;
  $("copied").textContent = "";
  $("review").hidden = !current;
  if (!current) {
    $("report").replaceChildren(el("h1", { textContent: d?.failed ? "The form couldn't be read" : d ? "No application form here yet" : "No Greenhouse page in this tab" }),
      el("p", { textContent: d?.failed ? `Please report this: ${d.failed}` : d ? "This is a Greenhouse page, but no application form is open on it. If there is an Apply button, click it yourself." :
        "Open a Greenhouse job posting in this tab. The report appears here by itself. If it is one already, reload the page once. Some employers use Greenhouse behind a form of their own; this reader can't see those." }));
    return;
  }
  const check = concerns(d);
  $("report").replaceChildren(...[
    el("h1", { textContent: d.position || "Position not found" }), el("p", { className: "big", textContent: d.employer || "Employer not found" }),
    el("dl", {}, ...facts(d).flatMap(([name, value]) => [el("dt", { textContent: name }), el("dd", { textContent: value })])),
    check.length ? el("div", { className: "check" }, el("h2", { textContent: "Look at these first" }), el("ul", {}, ...check.map((c) => el("li", { textContent: c })))) : null,
    el("h2", { textContent: "Questions, in the form's order" }),
    el("ol", {}, ...d.questions.map((q) => {
      const box = el("input", { type: "checkbox", checked: wrong.has(q.key), onchange: () => { box.checked ? wrong.add(q.key) : wrong.delete(q.key); } });
      box.setAttribute("aria-label", `Wrong: ${q.label}`);
      return el("li", {}, el("label", { className: "wrong" }, box, " Wrong"), el("b", { textContent: q.label || "(no text found)" }), " ", el("span", { className: q.required, textContent: WORD[q.required] }),
        ...describe(q).map((line) => el("div", { className: "quiet", textContent: line })), ...notesOf(q).map((n) => el("div", { className: "note", textContent: n })));
    })),
    d.gone.length ? el("p", { className: "note", textContent: `No longer on the form: ${d.gone.join(", ")}` }) : null,
    el("h2", { textContent: "What this report can't tell" }), el("ul", { className: "quiet" }, ...limits(d).map((l) => el("li", { textContent: l })))].filter(Boolean));
}

/** The same report as text, with the applicant's marks. */
function asText(d) {
  const marked = d.questions.filter((q) => wrong.has(q.key)).length;
  return [`FORM REPORT (reader ${chrome.runtime.getManifest().version})`, `${d.position} - ${d.employer}`, ...facts(d).map(([name, value]) => `${name}: ${value}`), "",
    `Marked wrong: ${marked} of ${d.questions.length}`, `Notes: ${$("notes").value.trim() || "none"}`, "", "Look at first:", ...(concerns(d).map((c) => `- ${c}`)), "",
    ...d.questions.flatMap((q, i) => [`${i + 1}. ${wrong.has(q.key) ? "[WRONG] " : ""}${q.label || "(no text found)"} | ${WORD[q.required]}`, ...describe(q).map((l) => `   ${l}`), ...notesOf(q).map((n) => `   ! ${n}`)]),
    ...(d.gone.length ? [`No longer on the form: ${d.gone.join(", ")}`] : []), "", ...limits(d).map((l) => `* ${l}`)].join("\n");
}

async function look() {
  const mine = ++asked;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const d = await chrome.tabs.sendMessage(tab.id, "describe").catch(() => null) ?? null; // nobody answers: not a Greenhouse page
  if (mine === asked) show(d);
}
$("copy").onclick = async () => { await navigator.clipboard.writeText(asText(current)); $("copied").textContent = "Copied."; };
void look();
setInterval(() => void look(), 1500);
