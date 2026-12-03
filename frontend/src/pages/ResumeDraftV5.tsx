// Review and editing of a resume-draft-v5 draft: the structured resume (summary, categorized skills, employers newest
// first with the applicant's own client/context headings, projects with links, education) and its evidence. Every
// change edits an unsaved working copy; Save sends it through the usual PATCH (draft version checked, the server
// re-runs v5's checks), so nothing here can bypass them. Headings come from the evidence and are read-only; a bullet's
// group follows from what it cites, so it can't be moved into another client's group.
import { useState, type ReactNode } from "react";
import { Checks, DraftLine, MAX_TEXT, recordFor } from "./DraftParts";
import {
  SKILL_CATEGORIES, type CitedText, type DocumentDraft, type DraftEvidence, type DraftSection, type EvidenceFact,
  type EvidenceRecord, type ResumeDraftV5Content, type SkillCategory, type SkillOption,
} from "../types";

export const V5 = "resume-draft-v5";
type Part = "experience" | "projects";
type Kinds = Record<string, "heading" | "context" | "accomplishment">;
const LINK_LABELS: Record<string, string> = { repository: "GitHub", demo: "Live demo", link: "Link" };

export function isV5(draft: DocumentDraft): boolean {
  return draft.prompt_version === V5;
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

/** Bullets of one section by group: no heading first, then headings in the applicant's order; the saved order within. */
export function grouped(ev: DraftEvidence, kinds: Kinds, s: DraftSection): { key: string | null; items: { b: CitedText; j: number }[] }[] {
  const record = recordFor(ev, s.ref);
  const position = (key: string | null) => key === null ? -1 : record?.facts.findIndex((f) => f.id === key) ?? 0;
  const groups = new Map<string | null, { b: CitedText; j: number }[]>();
  s.bullets.forEach((b, j) => {
    const key = groupOf(ev, kinds, s.ref, b);
    groups.set(key, [...(groups.get(key) ?? []), { b, j }]);
  });
  return [...groups.entries()].sort(([a], [b]) => position(a) - position(b)).map(([key, items]) => ({ key, items }));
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

/** Back on the resume: its generated bullets if it had any, else its first accomplishment, verbatim and cited. */
export function restoreRecord(c: ResumeDraftV5Content, generated: ResumeDraftV5Content | null, ev: DraftEvidence,
  kinds: Kinds, ref: string): ResumeDraftV5Content {
  const part: Part = ref.startsWith("X") ? "experience" : "projects";
  const original = generated?.[part].find((s) => s.ref === ref)?.bullets;
  const first = recordFor(ev, ref)?.facts.find((f) => kinds[f.id] === "accomplishment");
  const bullets = original?.length ? original : first ? [{ text: first.text, facts: [first.id] }] : [];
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
  const line = (at: string, ref: string, item: CitedText, tools?: ReactNode) => (
    <DraftLine key={at} at={at} item={item} evidence={ev} edited={undefined} original={originalOf(ref, item)} kinds={kinds}
      issues={issuesAt(at)} editable={editable} onEdit={(where, text) => onChange(editText(work, where, text))}>{tools}</DraftLine>
  );
  // Employers newest first, as the server orders them (refs it didn't place, e.g. just restored, go last).
  const order = (draft.resume?.experience ?? []).map((s) => s.ref);
  const rank = (ref: string) => (order.indexOf(ref) + 1 || order.length + 1);
  const experience = work.experience.map((s, i) => ({ s, i })).sort((a, b) => rank(a.s.ref) - rank(b.s.ref));
  const options = draft.skill_options ?? [];
  const omitted = work.omitted.map((ref) => ({ ref, record: recordFor(ev, ref) }));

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
        {grouped(ev, kinds, s).map(({ key, items }) => (
          <div key={key ?? "none"} className="draft-group" role="group" aria-label={key ? fact(ev, key)?.text : "Without a heading"}>
            {key && <h5 title="From your evidence, exactly as written (read-only)">{fact(ev, key)?.text}</h5>}
            <ul className="draft-lines">
              {items.map(({ b, j }, n) => line(`${part}[${i}].bullets[${j}]`, s.ref, b,
                  editable && (
                    <div className="draft-line-tools" role="group" aria-label={`Bullet ${j + 1} of ${record?.name ?? s.ref}`}>
                      <button type="button" className="btn btn-small" disabled={n === 0} aria-label="Move up within this group"
                        onClick={() => onChange(moveBullet(work, ev, kinds, part, i, j, -1))}>↑</button>
                      <button type="button" className="btn btn-small" disabled={n === items.length - 1} aria-label="Move down within this group"
                        onClick={() => onChange(moveBullet(work, ev, kinds, part, i, j, 1))}>↓</button>
                      <button type="button" className="btn btn-small" disabled={only}
                        title={only ? (part === "experience" ? "A job keeps at least one bullet" : "Remove the project instead") : undefined}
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
      <section aria-label="Summary">
        <h3>Summary</h3>
        {work.summary.length ? <p className="draft-summary">{work.summary.map((s) => s.text).join(" ")}</p>
          : <p className="muted small">No summary.</p>}
        {work.summary.length > 0 && (
          <details className="evidence">
            <summary>Summary sentences and their evidence</summary>
            <ul className="draft-lines">{work.summary.map((s, i) => line(`summary[${i}]`, "summary", s))}</ul>
          </details>
        )}
      </section>
      <SkillsEditor work={work} options={options} editable={editable} onChange={onChange} />
      <section aria-label="Professional experience">
        <h3>Professional experience</h3>
        {experience.map(({ s, i }) => section("experience", s, i))}
      </section>
      <section aria-label="Projects">
        <h3>Projects</h3>
        {work.projects.length ? work.projects.map((s, i) => section("projects", s, i)) : <p className="muted small">No projects.</p>}
      </section>
      <section aria-label="Education">
        <h3>Education</h3>
        <ul className="reasons">{work.education.map((ref) => {
          const e = ev.education.find((x) => x.ref === ref);
          return <li key={ref}>{e ? [e.institution, [e.degree, e.field_of_study].filter(Boolean).join(", "), e.dates].filter(Boolean).join(" — ") : `${ref} (unknown record)`}</li>;
        })}</ul>
      </section>
      <section aria-label="Not on the resume" className="draft-offpage">
        <h3>Not on the resume</h3>
        <p className="muted small">These are for your review only: they never appear in the PDF or DOCX.</p>
        <h4>Left out</h4>
        {omitted.length ? (
          <ul className="reasons">{omitted.map(({ ref, record }) => (
            <li key={ref}>{record?.name ?? `${ref} (unknown record)`}{" "}
              {editable && record && (
                <button type="button" className="btn btn-small" onClick={() => onChange(restoreRecord(work, generated, ev, kinds, ref))}>
                  Restore {ref.startsWith("P") ? "project" : "job"}</button>
              )}
            </li>
          ))}</ul>
        ) : <p className="muted small">Nothing listed.</p>}
        <h4>Job requirements without evidence</h4>
        {work.gaps.length ? <ul className="reasons">{work.gaps.map((g, n) => <li key={n}><strong>{g.requirement}:</strong> {g.note}</li>)}</ul>
          : <p className="muted small">None listed. That doesn't mean every requirement is met.</p>}
      </section>
    </>
  );
}

function SkillsEditor({ work, options, editable, onChange }: {
  work: ResumeDraftV5Content; options: SkillOption[]; editable: boolean; onChange: (c: ResumeDraftV5Content) => void;
}) {
  const available = availableSkills(work, options);
  const [choice, setChoice] = useState("");
  const [category, setCategory] = useState<SkillCategory | "">("");
  const option = available.find((o) => o.key === choice);
  const target = category || option?.category || "Platforms & Tools";
  return (
    <section aria-label="Technical skills">
      <h3>Technical skills</h3>
      {work.skill_groups.length === 0 && <p className="muted small">No skills listed.</p>}
      {work.skill_groups.map((g, gi) => (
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
      {editable && (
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
            only: moving a skill doesn't change what the evidence shows.
          </p>
        </div>
      )}
    </section>
  );
}
