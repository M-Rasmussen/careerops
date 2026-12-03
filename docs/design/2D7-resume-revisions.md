# Stage 2D.7B / 2D.7C design: resume revisions and section rewriting

Status: **design only**. Nothing in this document is implemented. Stage 2D.7A added "Requirements to Verify" and
"Add my experience" (one confirmed accomplishment saved to My Profile). This document says how a later stage turns new
profile evidence into a new resume version without touching earlier ones.

## What exists today (constraints the design keeps)

- A `document_drafts` row stores its **evidence**: a copy of My Profile taken when generation starts. It also stores
  the model's **generated** output, which is set once and never changes. A database trigger blocks changes to both.
  The draft's `content` is the editable copy, guarded by `version` (optimistic concurrency).
- Only the **current** `content` is stored. Earlier edit revisions aren't kept, except as approvals.
- `document_draft_approvals` are insert-only. Each one holds a self-contained copy of the content, the evidence, the
  assembled resume and the contact header, so an approval never depends on a draft that changes later.
- Rendered documents (`rendered_document_versions`) record their provenance:
  - the approval fingerprint (`approval_sha256`)
  - the model, prompt version and renderer version
  - the draft version they were made from

  Documents are never selected automatically.
- Fact ids (`X2.3`) are only meaningful inside one evidence snapshot. Adding a line to My Profile shifts the ids of
  every later line in that record.

## 2D.7B: a revised resume from an existing draft

### Data model (one migration)

Add `document_drafts.parent_draft_id` (nullable FK to `document_drafts`, ON DELETE SET NULL) and
`document_drafts.origin`:
- `generated` is the existing default.
- `revision` means "built from a parent's content and fresh evidence".

A revision is a normal draft row. It has its own evidence (captured from My Profile under the shared profile lock, as
`start` does now), its own `generated` and its own `content`, so every existing rule applies unchanged:
- immutability
- one active generation
- version checks
- approval
- rendering

The parent is never written to. Version history is the chain of parents; there's no separate history table.

### Carrying content forward safely (no model call)

1. Capture the new evidence, then build the child's starting content from the parent's `content`.
2. Map each citation from the parent to the child **only by exact identity**. A cited fact maps when:
   - the child has a fact in the record with the same `record_id`, and
   - that fact has the same kind and the **identical text**.

   When the same text appears more than once in a record, map in order, and only if the counts match. Never map by
   matching id ("X2.3") or by similar text.
3. A bullet or summary sentence whose citations all map is kept, with its wording and any edits, and gets the new ids.
4. A bullet with any citation that doesn't map is **not carried forward silently**. It goes into a "needs review" list
   with the reason (fact removed or changed), and the user can drop it or rewrite it from the current evidence.
5. Records that are new or that gained facts are listed as "new evidence available". They're never inserted
   automatically: the user adds them with the existing "add unused accomplishment" / "Add to resume" controls, or asks
   for a 2D.7C section rewrite.
6. Run the child's prompt-version `check()` on the result. Blocking findings keep it from approval, as today.

The child's `generated` holds the carried-forward content, and the provenance records "revision of draft N, no model".
The original `generated` of the parent stays the model's record.

### Comparing and choosing

The comparison view shows parent and child side by side, section by section:
- summary
- skills
- each employer, with each client/context group inside it
- each project

Per section, the user can accept the child, keep the parent's version, or restore an earlier ancestor's version.
- "Keep the parent's version" is allowed only if that section's citations still map, using the same rule as above.
- Each choice is an ordinary version-checked edit of the child.
- Nothing changes an approval or a document.
- Replacing the application's **selected** resume needs an explicit action in the documents section, as it does today.

### Open questions for 2D.7B

- Should an approved parent be locked against further edits once a child exists? The current answer is no: approvals
  are already frozen copies.
- How should the child be presented when the parent is v4 and the default is v5? The likely answer is that a revision
  always uses the parent's prompt version, and switching versions means a fresh generation.

## 2D.7C: rewriting one section with a model

### Scope

The selectable units are:
- the summary
- the technical skills
- one employer
- one client/context group
- one project

The user adds an instruction ("shorter, focused on backend", "the strongest three accomplishments").

### Rules

- **One metered call** through `ai_usage.metered_completion`. That keeps the existing allowlist, ZDR routing, the
  per-generation cap, the monthly budget and the cloud confirmation with the privacy disclosure.
- **Input:**
  - the draft's own evidence: only the records the section may cite, plus the job description as untrusted data;
  - the section's current content;
  - the instruction, also treated as untrusted data and capped in length.
- **A new prompt version** (for example `resume-section-v1`) with a strict schema for exactly that section type.
  `resume-draft-v5` stays unchanged.
- **Checks:**
  - The output is merged into a copy of the content and checked with the draft's own `check()`, with the same
    blocking rules (citations, numbers, technologies, leadership, mixed groups).
  - Bullets may cite only facts of that section's record or group.
- **Review:** the result is shown before and after, as a pending proposal. It's applied only when accepted, as a
  version-checked edit. Rejecting it leaves the draft unchanged.
- **Rollback:** each accepted rewrite stores the replaced section, so an earlier section can be restored. The
  simplest store is a small insert-only `document_draft_section_changes` table: draft, version before and after,
  section key, old and new JSON, run id.
- **No retries:** nothing is retried automatically, and a failed or blocked rewrite changes nothing.

## Not decided here

- Whether the 2D.7A informational line ("Create a new resume version to use this experience") becomes the entry point
  for 2D.7B. That's likely, but it should start only after an explicit click.
- Whether requirement classification should also consider the evidence of a newer profile snapshot. Today it uses only
  the draft's own evidence, so it describes exactly what that draft was built from.
