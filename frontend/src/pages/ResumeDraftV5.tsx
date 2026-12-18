// Review and editing of a resume-draft-v5 draft: the structured resume (summary, categorized skills, employers newest
// first with the applicant's own client/context headings, projects with links, education) and its evidence. Every
// change edits an unsaved working copy; Save sends it through the usual PATCH (draft version checked, the server
// re-runs v5's checks), so nothing here can bypass them. Headings come from the evidence and are read-only; a bullet's
// group follows from what it cites, so it can't be moved into another client's group.
import { RequirementsToVerify } from "./RequirementsToVerify";
import { useState, type ReactNode } from "react";
import { Link } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { Checks, DraftLine, MAX_TEXT, recordFor } from "./DraftParts";
import {
  SKILL_CATEGORIES, type CitedText, type DocumentDraft, type DraftEvidence, type DraftSection, type EvidenceFact,
  type EvidenceRecord, type ResumeDraftV5Content, type SkillCategory, type SkillOption,
} from "../types";

export const V5 = "resume-draft-v5";
type Part = "experience" | "projects";
type Kinds = Record<string, "heading" | "context" | "accomplishment">;
const LINK_LABELS: Record<string, string> = { repository: "GitHub", demo: "Live demo", link: "Link" };

/** The v5-family structure (skill_groups, grouped bullets): the server says so (`layout`, from its one list of versions);
 * without it, the content's own shape decides. The client keeps no list of prompt versions. */
export function isV5(draft: DocumentDraft): boolean {
  if (draft.layout) return draft.layout === "sections";
  return !!draft.content && "skill_groups" in draft.content;
}

const clone = (c: ResumeDraftV5Content): ResumeDraftV5Content => JSON.parse(JSON.stringify(c)) as ResumeDraftV5Content;
const factKey = (b: CitedText) => [...b.facts].sort().join(",");

function fact(ev: DraftEvidence, id: string): EvidenceFact | undefined {
  return recordFor(ev, id.split(".")[0])?.facts.find((f) => f.id === id);
}

/** The group a bullet belongs to, exactly as the server's assembly decides: its first cited fact of this record is a
 * heading (that heading) or sits under one (its `group`); null = no heading. */
export function groupOf(ev: DraftEvidence, kinds: Kinds, ref: string, b: CitedText): string | null {
  if (!ref.startsWith("X")) return null;
  const first = b.facts.find((id) => id.split(".")[0] === ref && fact(ev, id));
  if (!first) return null;
  return kinds[first] === "heading" ? first : fact(ev, first)?.group ?? null;
}

/** Bullets of one section by group, as the server assembles them: resume-draft-v8 drafts in the order of their bullets
 * (the writer leads with the most relevant client); earlier ones no heading first, then headings in the applicant's
 * order. The saved order within each group. */
export function grouped(ev: DraftEvidence, kinds: Kinds, s: DraftSection, inOrder = false): { key: string | null; items: { b: CitedText; j: number }[] }[] {
  const record = recordFor(ev, s.ref);
  const position = (key: string | null) => key === null ? -1 : record?.facts.findIndex((f) => f.id === key) ?? 0;
  const groups = new Map<string | null, { b: CitedText; j: number }[]>();
  s.bullets.forEach((b, j) => {
    const key = groupOf(ev, kinds, s.ref, b);
    groups.set(key, [...(groups.get(key) ?? []), { b, j }]);
  });
  const entries = [...groups.entries()];
  return (inOrder ? entries : entries.sort(([a], [b]) => position(a) - position(b))).map(([key, items]) => ({ key, items }));
}

// --- Edits (pure: each returns a new working copy) ---

export function moveBullet(c: ResumeDraftV5Content, ev: DraftEvidence, kinds: Kinds, part: Part, i: number, j: number,
  dir: -1 | 1): ResumeDraftV5Content {
  const next = clone(c);
  const bullets = next[part][i].bullets;
  const key = groupOf(ev, kinds, next[part][i].ref, bullets[j]);
  let k = j + dir; // the nearest bullet of the same group in that direction: never into another group
  while (k >= 0 && k < bullets.length && groupOf(ev, kinds, next[part][i].ref, bullets[k]) !== key) k += dir;
  if (k < 0 || k >= bullets.length) return c;
  [bullets[j], bullets[k]] = [bullets[k], bullets[j]];
  return next;
}

export function removeBullet(c: ResumeDraftV5Content, part: Part, i: number, j: number): ResumeDraftV5Content {
  if (c[part][i].bullets.length <= 1) return c; // a section keeps at least one bullet (the schema's minimum)
  const next = clone(c);
  next[part][i].bullets.splice(j, 1);
  return next;
}

export function addBullet(c: ResumeDraftV5Content, part: Part, i: number, bullet: CitedText): ResumeDraftV5Content {
  const next = clone(c);
  next[part][i].bullets.push({ text: bullet.text, facts: [...bullet.facts] });
  return next;
}

export function editText(c: ResumeDraftV5Content, at: string, text: string): ResumeDraftV5Content {
  const next = clone(c);
  const m = /^summary\[(\d+)\]$|^(experience|projects)\[(\d+)\]\.bullets\[(\d+)\]$/.exec(at);
  if (m?.[1] !== undefined) next.summary[+m[1]].text = text;
  else if (m) next[m[2] as Part][+m[3]].bullets[+m[4]].text = text;
  return next;
}

/** Accomplishments of a record that no bullet of its section cites (headings and context lines are never offered). */
export function unusedFacts(ev: DraftEvidence, kinds: Kinds, s: DraftSection): EvidenceFact[] {
  const cited = new Set(s.bullets.flatMap((b) => b.facts));
  return (recordFor(ev, s.ref)?.facts ?? []).filter((f) => kinds[f.id] === "accomplishment" && !cited.has(f.id));
}

/** Generated bullets of this record that the working copy no longer has (matched by what they cite). */
export function removedBullets(generated: ResumeDraftV5Content | null, s: DraftSection): CitedText[] {
  const kept = new Set(s.bullets.map(factKey));
  const original = [...(generated?.experience ?? []), ...(generated?.projects ?? [])].find((x) => x.ref === s.ref);
  return (original?.bullets ?? []).filter((b) => !kept.has(factKey(b)));
}

export function removeRecord(c: ResumeDraftV5Content, part: Part, i: number): ResumeDraftV5Content {
  const next = clone(c);
  const [gone] = next[part].splice(i, 1);
  if (!next.omitted.includes(gone.ref)) next.omitted.push(gone.ref); // left out on purpose, and listed as such
  return next;
}

const PROJECT_START = 4; // a project added by hand starts with up to this many of its accomplishments

/** Back on the resume: its generated bullets if it had any; otherwise its own accomplishments, verbatim and cited
 * (a job: the first; a project: up to PROJECT_START that fit one bullet). Headings and context lines never. */
export function restoreRecord(c: ResumeDraftV5Content, generated: ResumeDraftV5Content | null, ev: DraftEvidence,
  kinds: Kinds, ref: string): ResumeDraftV5Content {
  const part: Part = ref.startsWith("X") ? "experience" : "projects";
  const original = generated?.[part].find((s) => s.ref === ref)?.bullets;
  const facts = (recordFor(ev, ref)?.facts ?? []).filter((f) => kinds[f.id] === "accomplishment" && f.text.length <= MAX_TEXT)
    .slice(0, part === "projects" ? PROJECT_START : 1);
  const bullets = original?.length ? original : facts.map((f) => ({ text: f.text, facts: [f.id] }));
  if (!bullets.length || c[part].some((s) => s.ref === ref)) return c;
  const next = clone(c);
  next.omitted = next.omitted.filter((r) => r !== ref);
  next[part].push({ ref, bullets: bullets.map((b) => ({ text: b.text, facts: [...b.facts] })) });
  return next;
}

export function removeSkill(c: ResumeDraftV5Content, g: number, i: number): ResumeDraftV5Content {
  const next = clone(c);
  next.skill_groups[g].skills.splice(i, 1);
  next.skill_groups = next.skill_groups.filter((x) => x.skills.length > 0);
  return next;
}

/** Adds a skill under a category (creating it in the standard category order); never a duplicate name. */
export function addSkill(c: ResumeDraftV5Content, name: string, category: SkillCategory): ResumeDraftV5Content {
  if (c.skill_groups.some((x) => x.skills.some((n) => n.toLowerCase() === name.toLowerCase()))) return c;
  const next = clone(c);
  const group = next.skill_groups.find((x) => x.category === category);
  if (group) group.skills.push(name);
  else {
    next.skill_groups.push({ category, skills: [name] });
    next.skill_groups.sort((a, b) => SKILL_CATEGORIES.indexOf(a.category) - SKILL_CATEGORIES.indexOf(b.category));
  }
  return next;
}

/** Presentation only: the same name under another category (no new evidence of use). */
export function moveSkill(c: ResumeDraftV5Content, g: number, i: number, category: SkillCategory): ResumeDraftV5Content {
  const name = c.skill_groups[g].skills[i];
  return c.skill_groups[g].category === category ? c : addSkill(removeSkill(c, g, i), name, category);
}

export function availableSkills(c: ResumeDraftV5Content, options: SkillOption[]): SkillOption[] {
  const byName = new Map(options.map((o) => [o.name.toLowerCase(), o.key]));
  const used = new Set(c.skill_groups.flatMap((x) => x.skills.map((n) => byName.get(n.toLowerCase()) ?? n.toLowerCase())));
  return options.filter((o) => !used.has(o.key)); // aliases of an included skill aren't offered again
}

// --- The review screen ---

function linksOf(r: EvidenceRecord | undefined) {
  return (r?.links ?? []).filter(([, url]) => /^https?:\/\//i.test(url));
}

/** Projects of the draft's evidence that aren't on the resume: listed as left out, or never accounted for. */
export function availableProjects(c: ResumeDraftV5Content, ev: DraftEvidence): { record: EvidenceRecord; listed: boolean }[] {
  const included = new Set(c.projects.map((s) => s.ref));
  return ev.projects.filter((r) => !included.has(r.ref)).map((record) => ({ record, listed: c.omitted.includes(record.ref) }));
}


export function V5DraftContent({ draft, work, editable, dirty, onChange }: {
  draft: DocumentDraft; work: ResumeDraftV5Content; editable: boolean; dirty: boolean;
  onChange: (next: ResumeDraftV5Content) => void;
}) {
  const ev = draft.evidence;
  const kinds: Kinds = draft.fact_kinds ?? {};
  const generated = draft.generated && "skill_groups" in draft.generated ? draft.generated : null;
  // Findings point at the saved revision's positions: shown on lines only while nothing is unsaved.
  const issuesAt = (at: string) => dirty ? [] : (draft.report?.issues ?? []).filter((x) => x.location === at);
  const originalOf = (ref: string, b: CitedText) => {
    const source = ref === "summary" ? generated?.summary : [...(generated?.experience ?? []), ...(generated?.projects ?? [])]
      .find((s) => s.ref === ref)?.bullets;
    const match = source?.find((x) => factKey(x) === factKey(b));
    return match?.text;
  };
  // Lines the applicant wrote (not the generated output's wording) can be kept in My Profile once saved.
  const written = new Set([...(generated?.summary ?? []), ...(generated?.experience ?? []), ...(generated?.projects ?? [])]
    .flatMap((x) => "bullets" in x ? x.bullets.map((b) => b.text) : [x.text]));
  const mine = (ref: string, item: CitedText) => draft.status === "ready" && !dirty && ref !== "summary" && !!generated
    && !written.has(item.text);
  const line = (at: string, ref: string, item: CitedText, tools?: ReactNode, canEdit = editable) => (
    <DraftLine key={at} at={at} item={item} evidence={ev} edited={undefined} original={originalOf(ref, item)} kinds={kinds}
      issues={issuesAt(at)} editable={canEdit} onEdit={(where, text) => onChange(editText(work, where, text))}>
      {tools}
      {mine(ref, item) && <RememberLine draft={draft} refId={ref} item={item} />}
    </DraftLine>
  );
  // Employers newest first, as the server orders them (refs it didn't place, e.g. just restored, go last).
  const order = (draft.resume?.experience ?? []).map((s) => s.ref);
  const rank = (ref: string) => (order.indexOf(ref) + 1 || order.length + 1);
  const experience = work.experience.map((s, i) => ({ s, i })).sort((a, b) => rank(a.s.ref) - rank(b.s.ref));
  const options = draft.skill_options ?? [];
  const omitted = work.omitted.map((ref) => ({ ref, record: recordFor(ev, ref) }));
  const available = availableProjects(work, ev);

  const section = (part: Part, s: DraftSection, i: number) => {
    const record = recordFor(ev, s.ref);
    const unused = unusedFacts(ev, kinds, s);
    const removed = removedBullets(generated, s);
    const only = s.bullets.length <= 1;
    return (
      <article key={s.ref} className="draft-record" aria-label={record?.name ?? s.ref}>
        <h4>
          {record ? <><strong>{record.name}</strong>{record.title && <> — {record.title}</>}{record.location && <>, {record.location}</>}</>
            : <span className="error-text">Unknown record {s.ref} (not in this draft's evidence)</span>}
          {record?.dates && <span className="draft-dates">{record.dates}</span>}
        </h4>
        {part === "projects" && linksOf(record).length > 0 && (
          <p className="small">{linksOf(record).map(([kind, url], n) => (
            <span key={url}>{n > 0 && " | "}{LINK_LABELS[kind] ?? "Link"}: <a href={url} target="_blank" rel="noopener noreferrer">{url}</a></span>
          ))}</p>
        )}
        {issuesAt(`${part}[${i}]`).map((x, n) => <p key={n} className="error-text small">{x.message}</p>)}
        {grouped(ev, kinds, s, !!draft.groups_follow_bullets).map(({ key, items }) => (
          <div key={key ?? "none"} className="draft-group" role="group" aria-label={key ? fact(ev, key)?.text : "Without a heading"}>
            {key && <h5 title="From your evidence, exactly as written (read-only)">{fact(ev, key)?.text}</h5>}
            <ul className="draft-lines">
              {items.map(({ b, j }, n) => line(`${part}[${i}].bullets[${j}]`, s.ref, b,
                  editable && (
                    <div className="draft-line-tools" role="group" aria-label={`Bullet ${j + 1} of ${record?.name ?? s.ref}`}>
                      <button type="button" className="btn btn-small" disabled={n === 0} aria-label={`Move up: ${excerpt(b.text)}`}
                        onClick={() => onChange(moveBullet(work, ev, kinds, part, i, j, -1))}>↑</button>
                      <button type="button" className="btn btn-small" disabled={n === items.length - 1} aria-label={`Move down: ${excerpt(b.text)}`}
                        onClick={() => onChange(moveBullet(work, ev, kinds, part, i, j, 1))}>↓</button>
                      <button type="button" className="btn btn-small" disabled={only}
                        title={only ? (part === "experience" ? "A job keeps at least one bullet" : "Remove the project instead") : undefined}
                        aria-label={`Remove bullet: ${excerpt(b.text)}`}
                        onClick={() => onChange(removeBullet(work, part, i, j))}>Remove</button>
                    </div>
                  )))}
            </ul>
          </div>
        ))}
        {editable && part === "projects" && (
          <button type="button" className="btn btn-small" onClick={() => onChange(removeRecord(work, part, i))}>Remove project</button>
        )}
        {editable && removed.length > 0 && (
          <details className="evidence">
            <summary>Removed bullets ({removed.length})</summary>
            <ul className="evidence-list">{removed.map((b) => (
              <li key={factKey(b)}>{b.text} <span className="muted small">({b.facts.join(", ")})</span>{" "}
                <button type="button" className="btn btn-small" onClick={() => onChange(addBullet(work, part, i, b))}>Restore</button>
              </li>
            ))}</ul>
          </details>
        )}
        {unused.length > 0 && (
          <details className="evidence">
            <summary>Unused evidence ({unused.length})</summary>
            <ul className="evidence-list">{unused.map((f) => (
              <li key={f.id}><strong>{f.id}</strong>{f.group && <span className="muted"> ({fact(ev, f.group)?.text})</span>}
                <div className="evidence-text">{f.text}</div>
                {editable && (f.text.length <= MAX_TEXT
                  ? <button type="button" className="btn btn-small" onClick={() => onChange(addBullet(work, part, i, { text: f.text, facts: [f.id] }))}>
                      Add as bullet</button>
                  : <span className="muted small">Too long for one bullet ({MAX_TEXT} characters): reword it in your applicant information.</span>)}
              </li>
            ))}</ul>
          </details>
        )}
      </article>
    );
  };

  return (
    <>
      <Checks draft={draft} />
      {dirty && <p className="muted small" role="note">Checks and findings are from the last saved revision: save to re-run them.</p>}
      <SummaryEditor draft={draft} work={work} editable={editable} onChange={onChange}
        lines={(edit) => work.summary.map((s, i) => line(`summary[${i}]`, "summary", s, edit && (
          <div className="draft-line-tools">
            <button type="button" className="btn btn-small" onClick={() => onChange({ ...work, summary: work.summary.filter((_, n) => n !== i) })}>
              Remove sentence</button>
          </div>
        ), edit && editable))} />
      <SkillsEditor work={work} options={options} editable={editable} onChange={onChange} />
      <section aria-label="Professional experience">
        <h3>Professional experience</h3>
        {experience.map(({ s, i }) => section("experience", s, i))}
      </section>
      <section aria-label="Projects">
        <h3>Projects</h3>
        {work.projects.length ? work.projects.map((s, i) => section("projects", s, i)) : <p className="muted small">No projects on the resume.</p>}
        {available.length > 0 && (
          <div className="draft-available" role="group" aria-label="Available projects">
            <h4>Available projects</h4>
            <ul className="reasons">{available.map(({ record, listed }) => (
              <li key={record.ref}>
                <strong>{record.name}</strong>{record.title && <> — {record.title}</>}
                <span className="muted small"> {listed ? "(left out by the draft)" : "(not used, and not listed as left out)"}</span>{" "}
                {editable && (
                  <button type="button" className="btn btn-small" onClick={() => onChange(restoreRecord(work, generated, ev, kinds, record.ref))}>
                    Add to resume</button>
                )}
              </li>
            ))}</ul>
            <p className="muted small">Adding a project uses its own accomplishments, word for word and cited; edit or remove them before saving.</p>
          </div>
        )}
        {ev.projects.length === 0 && <NoProjectsNotice />}
      </section>
      <section aria-label="Education">
        <h3>Education</h3>
        <ul className="reasons">{work.education.map((ref) => {
          const e = ev.education.find((x) => x.ref === ref);
          return <li key={ref}>{e ? [e.institution, [e.degree, e.field_of_study].filter(Boolean).join(", "), e.dates].filter(Boolean).join(" — ") : `${ref} (unknown record)`}</li>;
        })}</ul>
      </section>
      <details className="draft-offpage evidence">
        <summary>Not on the resume · Requirements to Verify</summary>
      <section aria-label="Not on the resume">
        <p className="muted small">These are for your review only: they never appear in the PDF or DOCX.</p>
        <h4>Left out</h4>
        {omitted.length ? (
          <ul className="reasons">{omitted.map(({ ref, record }) => (
            <li key={ref}>{record?.name ?? `${ref} (unknown record)`}{" "}
              {editable && record && ref.startsWith("X") && ( // projects: "Available projects" above
                <button type="button" className="btn btn-small" onClick={() => onChange(restoreRecord(work, generated, ev, kinds, ref))}>
                  Restore {ref.startsWith("P") ? "project" : "job"}</button>
              )}
            </li>
          ))}</ul>
        ) : <p className="muted small">Nothing listed.</p>}
        {available.some((p) => !p.listed) && (
          <p className="small notice-warn" role="note">
            {available.filter((p) => !p.listed).map((p) => p.record.name).join(", ")} {available.filter((p) => !p.listed).length === 1 ? "isn't" : "aren't"} on
            the resume and {available.filter((p) => !p.listed).length === 1 ? "wasn't" : "weren't"} listed as left out by the draft.
          </p>
        )}
        <RequirementsToVerify requirements={draft.requirements} gaps={work.gaps} />
      </section>
      </details>
    </>
  );
}

function SkillsEditor({ work, options, editable, onChange }: {
  work: ResumeDraftV5Content; options: SkillOption[]; editable: boolean; onChange: (c: ResumeDraftV5Content) => void;
}) {
  const available = availableSkills(work, options);
  const [editing, setEditing] = useState(false);
  const [choice, setChoice] = useState("");
  const [category, setCategory] = useState<SkillCategory | "">("");
  const option = available.find((o) => o.key === choice);
  const target = category || option?.category || "Platforms & Tools";
  return (
    <section aria-label="Technical skills">
      <div className="draft-section-head">
        <h3>Technical skills</h3>
        {editable && (
          <button type="button" className="btn btn-small" aria-expanded={editing} onClick={() => setEditing(!editing)}>
            {editing ? "Done" : "Edit skills"}</button>
        )}
      </div>
      {work.skill_groups.length === 0 && <p className="muted small">No skills listed.</p>}
      {!editing && (
        <dl className="skill-rows">{work.skill_groups.map((g) => (
          <div key={g.category}><dt>{g.category}:</dt> <dd>{g.skills.join(", ")}</dd></div>
        ))}</dl>
      )}
      {editing && work.skill_groups.map((g, gi) => (
        <div key={g.category} className="skill-group" role="group" aria-label={g.category}>
          <strong>{g.category}:</strong>{" "}
          <ul className="chips">{g.skills.map((name, i) => (
            <li key={name}>
              {name}
              {editable && (
                <>
                  <select aria-label={`Category of ${name}`} value={g.category}
                    onChange={(e) => onChange(moveSkill(work, gi, i, e.target.value as SkillCategory))}>
                    {SKILL_CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
                  </select>
                  <button type="button" className="btn btn-small" aria-label={`Remove skill ${name}`}
                    onClick={() => onChange(removeSkill(work, gi, i))}>×</button>
                </>
              )}
            </li>
          ))}</ul>
        </div>
      ))}
      {editing && (
        <div className="skill-add">
          <label>
            <span>Add a skill</span>
            <select value={choice} onChange={(e) => setChoice(e.target.value)}>
              <option value="">{available.length ? "Choose a supported skill" : "Every supported skill is listed"}</option>
              {available.map((o) => <option key={o.key} value={o.key}>{o.name}</option>)}
            </select>
          </label>
          <label>
            <span>Category</span>
            <select value={target} onChange={(e) => setCategory(e.target.value as SkillCategory)}>
              {SKILL_CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
          </label>
          <button type="button" className="btn btn-small" disabled={!option}
            onClick={() => { if (option) onChange(addSkill(work, option.name, target)); setChoice(""); setCategory(""); }}>Add skill</button>
          <p className="muted small">
            Only your own skills, or technologies your evidence shows you using, can be added. A category is presentation
            only: moving a skill doesn't change what the evidence shows. Changes are saved with Save changes below.
          </p>
        </div>
      )}
    </section>
  );
}

/** The whole summary replaced by the applicant's own paragraph: its sentences take the old ones' place (never added
 * after them). Each new sentence cites what the old summary cited (citations are evidence links, the wording is the
 * applicant's, so no claim checks apply to it). Up to 3 sentences of at most 300 characters (the schema's limits). */
export function replaceSummary(work: ResumeDraftV5Content, paragraph: string): ResumeDraftV5Content | string {
  const sentences = paragraph.replace(/\s+/g, " ").trim().split(/(?<=[.!?])\s+(?=\S)/).filter(Boolean);
  if (!sentences.length) return "Write the new summary first.";
  if (sentences.length > 3) return "A summary has at most 3 sentences: combine or shorten some.";
  if (sentences.some((x) => x.length > 300)) return "Each sentence can be at most 300 characters: split or shorten it.";
  const cited = [...new Set([...work.summary, ...work.experience.flatMap((x) => x.bullets)].flatMap((x) => x.facts))].slice(0, 6);
  if (!cited.length) return "There's no evidence on the résumé to link the summary to.";
  return { ...work, summary: sentences.map((text) => ({ text, facts: [...cited] })) };
}

/** One paragraph; "Edit summary" opens its sentences (each keeps its own citations, so evidence is never reassigned)
 * with a live preview. Cancel returns to the saved sentences. */
function SummaryEditor({ draft, work, editable, onChange, lines }: {
  draft: DocumentDraft; work: ResumeDraftV5Content; editable: boolean; onChange: (c: ResumeDraftV5Content) => void;
  lines: (editing: boolean) => ReactNode;
}) {
  const [editing, setEditing] = useState(false);
  const [replacing, setReplacing] = useState<string | null>(null); // the new paragraph being written
  const [problem, setProblem] = useState<string | null>(null);
  const saved = draft.content && "skill_groups" in draft.content ? draft.content.summary : [];
  const paragraph = work.summary.map((s) => s.text).join(" ");
  const words = paragraph.split(/\s+/).filter(Boolean).length;
  return (
    <section aria-label="Summary">
      <div className="draft-section-head">
        <h3>Summary</h3>
        {editable && !editing && replacing === null && (
          <>
            <button type="button" className="btn btn-small" onClick={() => setEditing(true)}>Edit summary</button>
            <button type="button" className="btn btn-small" onClick={() => { setReplacing(paragraph); setProblem(null); }}>
              Replace summary</button>
          </>
        )}
        {editing && (
          <>
            <button type="button" className="btn btn-small" onClick={() => setEditing(false)}>Done</button>
            <button type="button" className="btn btn-small btn-ghost"
              onClick={() => { onChange({ ...work, summary: JSON.parse(JSON.stringify(saved)) }); setEditing(false); }}>Cancel</button>
          </>
        )}
      </div>
      {replacing !== null ? (
        <div className="draft-replace">
          <label>
            <span>New summary (replaces the whole paragraph)</span>
            <textarea value={replacing} rows={4} onChange={(e) => setReplacing(e.target.value)} />
          </label>
          {problem && <p className="error small" role="alert">{problem}</p>}
          <button type="button" className="btn btn-small btn-primary" onClick={() => {
            const next = replaceSummary(work, replacing);
            if (typeof next === "string") return setProblem(next);
            onChange(next); setReplacing(null);
          }}>Use this summary</button>{" "}
          <button type="button" className="btn btn-small btn-ghost" onClick={() => setReplacing(null)}>Cancel</button>
          <p className="muted small">Then choose Save changes below: the preview and downloads use the saved revision.</p>
        </div>
      ) : work.summary.length ? <p className="draft-summary">{paragraph}</p> : <p className="muted small">No summary.</p>}
      {editing ? (
        <>
          <p className="muted small" role="note">
            {words} words. Each sentence keeps the evidence it cites, so edit sentence by sentence; the paragraph above
            updates as you type. Save changes below re-runs the checks.
          </p>
          <ul className="draft-lines" aria-label="Summary sentences">{lines(true)}</ul>
        </>
      ) : work.summary.length > 0 && (
        <details className="evidence">
          <summary>Evidence for the summary</summary>
          <ul className="draft-lines">{lines(false)}</ul>
        </details>
      )}
    </section>
  );
}

/** Why a draft has no projects: it keeps the evidence it was generated from; new drafts read the latest My Profile. */
function NoProjectsNotice() {
  const data = useData();
  const profile = useAsync(() => data.getApplicantProfile(), [data]);
  const inProfile = profile.data?.projects.length ?? 0;
  return (
    <p className="notice" role="note">
      {inProfile > 0
        ? <>This draft was generated without projects. My Profile has {inProfile} now: generate a new draft to include them
            (a new draft always uses your latest saved My Profile).</>
        : <>My Profile had no projects when this draft was generated. Add them in <Link to="/profile">My Profile</Link>, then
            generate a new draft.</>}
    </p>
  );
}

/** "Remember in My Profile" for a line the applicant wrote: saved as their own statement of that job or project. */
function RememberLine({ draft, refId, item }: { draft: DocumentDraft; refId: string; item: CitedText }) {
  const data = useData();
  const [state, setState] = useState<"idle" | "busy" | "added" | "known" | string>("idle");
  const save = async () => {
    setState("busy");
    try {
      const r = await data.rememberDraftLine(draft.application_id, draft.id, { ref: refId, text: item.text, facts: item.facts });
      setState(r.added ? "added" : "known");
    } catch (e) {
      setState((e as Error).message);
    }
  };
  if (state === "added") return <span className="muted small" role="status"> ✓ Saved to My Profile</span>;
  if (state === "known") return <span className="muted small" role="status"> Already in My Profile</span>;
  return (
    <>
      <button type="button" className="btn btn-ghost btn-small" disabled={state === "busy"} onClick={() => void save()}>
        Remember in My Profile
      </button>
      {state !== "idle" && state !== "busy" && <span className="error small" role="alert"> {state}</span>}
    </>
  );
}

/** A bullet's opening words, so each line's Move / Remove buttons have their own accessible name. */
function excerpt(text: string): string {
  return text.length > 60 ? `${text.slice(0, 57).trimEnd()}…` : text;
}
