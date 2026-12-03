// Pieces shared by the v4 and v5 draft review screens: checks, one cited line with its evidence, record labels.
import type { ReactNode } from "react";
import type { CitedText, DocumentDraft, DraftEvidence, DraftIssue, EvidenceRecord } from "../types";

export const MAX_TEXT = 300; // the server's limit for one summary sentence or bullet

export function recordFor(evidence: DraftEvidence, ref: string): EvidenceRecord | undefined {
  return [...evidence.experience, ...evidence.projects].find((r) => r.ref === ref);
}

export function recordHeading(r: EvidenceRecord): string {
  return [r.name, r.title, r.dates, r.location].filter(Boolean).join(" · ");
}

export function locationLabel(draft: DocumentDraft, at: string): string {
  const c = draft.content!;
  const skill = /^skill_groups\[(\d+)\](?:\.skills\[(\d+)\])?$/.exec(at);
  if (skill && "skill_groups" in c) {
    const group = c.skill_groups[+skill[1]];
    return skill[2] === undefined ? `Skills: ${group?.category ?? "a category"}` : `Skill “${group?.skills[+skill[2]] ?? "?"}”`;
  }
  if (at === "skill_groups") return "Technical skills";
  const m = /^(summary|experience|projects|skills|education|omitted)\[(\d+)\](?:\.bullets\[(\d+)\])?$/.exec(at);
  if (!m) return recordFor(draft.evidence, at)?.name ?? at; // a record ref ("X2")
  const [, part, i, j] = m;
  if (part === "summary") return `Summary sentence ${+i + 1}`;
  if (part === "experience" || part === "projects") {
    const ref = c[part][+i]?.ref ?? "";
    const name = recordFor(draft.evidence, ref)?.name ?? `unknown record ${ref}`;
    return j === undefined ? name : `${name}, bullet ${+j + 1}`;
  }
  return `${part[0].toUpperCase()}${part.slice(1)} ${+i + 1}`;
}

export function Checks({ draft }: { draft: DocumentDraft }) {
  const issues = draft.report?.issues ?? [];
  const blocking = issues.filter((i) => i.severity === "blocking");
  const warnings = issues.filter((i) => i.severity === "warning");
  const item = (i: DraftIssue, n: number) => <li key={n}><strong>{locationLabel(draft, i.location)}:</strong> {i.message}</li>;
  return (
    <div className="draft-checks" role="group" aria-label="Checks">
      {blocking.length > 0 ? (
        <div className="notice notice-warn" role="alert">
          <strong>{blocking.length} blocking {blocking.length === 1 ? "finding" : "findings"}</strong> (unsupported by this draft's evidence): fix or remove these before using the draft.
          <ul className="reasons">{blocking.map(item)}</ul>
        </div>
      ) : (
        <p className="notice">
          The checks found no unsupported numbers, technologies or citations. That isn't proof the draft is accurate:
          compare every line with its evidence.
        </p>
      )}
      {warnings.length > 0 && (
        <details className="evidence" open={blocking.length === 0}>
          <summary>{warnings.length} {warnings.length === 1 ? "warning" : "warnings"} to review</summary>
          <ul className="reasons">{warnings.map(item)}</ul>
        </details>
      )}
    </div>
  );
}

/** `kinds` (v5): how each fact is read; without it, the evidence's own kind. `children`: tools shown with the line. */
export function DraftLine({ at, item, evidence, edited, original, issues, editable, onEdit, kinds, children }: {
  at: string; item: CitedText; evidence: DraftEvidence; edited: string | undefined; original: string | undefined;
  issues: DraftIssue[]; editable: boolean; onEdit: (at: string, text: string) => void;
  kinds?: Record<string, string>; children?: ReactNode;
}) {
  const text = edited ?? item.text;
  const changedFromGenerated = original !== undefined && item.text !== original;
  const facts = item.facts.map((id) => {
    const record = recordFor(evidence, id.split(".")[0]);
    const fact = record?.facts.find((f) => f.id === id);
    const school = evidence.education.find((e) => e.ref === id);
    return { id, record, fact, school };
  });
  const missing = facts.filter((f) => !f.fact && !f.school);
  return (
    <li className="draft-line">
      {editable ? (
        <textarea aria-label={`Text of ${at}`} value={text} maxLength={MAX_TEXT} rows={2} onChange={(e) => onEdit(at, e.target.value)} />
      ) : <p>{text}</p>}
      <div className="small">
        {issues.map((x, n) => (
          <span key={n} className={x.severity === "blocking" ? "badge badge-blocking" : "badge badge-review"} title={x.message}>
            {x.severity === "blocking" ? "Blocking" : "Warning"}: {x.message}
          </span>
        ))}
        {changedFromGenerated && <span className="badge badge-review">Edited</span>}
      </div>
      {changedFromGenerated && <p className="muted small">Generated text: {original}</p>}
      {missing.length > 0 && (
        <p className="error-text small" role="alert">Cites {missing.map((f) => f.id).join(", ")}, which this draft's evidence doesn't contain.</p>
      )}
      <details className="evidence">
        <summary>Evidence ({item.facts.join(", ") || "no citations"})</summary>
        <ul className="evidence-list">
          {facts.map(({ id, record, fact, school }) => (
            <li key={id}>
              <strong>{id}</strong>{" "}
              {fact && record ? (
                <>
                  <span className="muted">{recordHeading(record)}</span>
                  {(kinds?.[id] ?? fact.kind) !== "accomplishment" && <span className="muted"> (heading, not an accomplishment)</span>}
                  <div className="evidence-text">{fact.text}</div>
                </>
              ) : school ? (
                <span>{[school.degree, school.field_of_study, school.institution, school.dates].filter(Boolean).join(", ")}</span>
              ) : <span className="error-text">Not found in this draft's evidence</span>}
            </li>
          ))}
        </ul>
      </details>
      {children}
    </li>
  );
}
