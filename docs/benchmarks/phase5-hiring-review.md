# Phase 5 — independent hiring review: evaluation procedure and result

Paid evaluation needs explicit authorization (operations, provider attempts and a reservation cap). Nothing here has
been run. Synthetic or restored-copy data only; never the live database or the live applications.

## What is compared

Phase 5's Stage A is the Phase 4 writer (resume-draft-v11 / resume-revise-v5, unchanged). So one Phase 5 operation
produces both résumés on identical inputs:

- **Phase 4 (no review):** the operation's candidate, `resume_preparations.operation.candidate`. Its draft row stays
  in the database (`discarded` when the correction replaced it), content intact.
- **Phase 5 (with review):** the preparation's final `draft_id` (the candidate itself when no correction ran or the
  correction was rejected).

This is the "start from identical saved candidates" comparison. Phase 4's recorded outputs from the earlier
benchmark can't be reused exactly: their scratch database was dropped and only exports remain.

## Setup (isolated)

1. Make a fresh backup: `scripts/backup.sh`.
2. Restore it into a new scratch database: `scripts/restore.sh <dump> careerops_regress_phase5`.
   `careerops_regress` (pre-existing) is left alone.
3. Run with `-e POSTGRES_DB=careerops_regress_phase5` and `MATCHING_WORKER_ENABLED=false`. Leave
   `RESUME_WORKER_ENABLED` off in the one-off container, so only the driver claims work.
4. Keep the case file (the real application ids, revision messages and checklists) outside the repository, as in
   Phase 4.

## Cases

Same as Phase 4: two applications × (initial generation, one revision) = 4 operations, run sequentially with
`backend/scripts/resume_regression.py --prompts v11`. The script resets each case's preparation and later messages,
and reports every call (`kind` resume_generation / resume_review), the final draft's `verification.review`
(review status, correction state and reasons, selection reason, unresolved items, gaps) and
`verification.provider_calls`.

The end-to-end run is the same command: Prepare → writer → review → optional correction → selection, exactly as the
worker runs it.

## Limits to authorize

- Per operation: at most 4 provider requests, enforced by the application (`resume_preparations.provider_calls`, a DB
  CHECK). Normal path: 2 (writer + review), or 3 with the correction.
- 4 operations: at most 16 requests. Expected about 10.
- Wrap `ai_usage.build_generation_provider` with the Phase 4 guard: it stops before a request when the attempt count
  or the sum of `agent_runs.estimated_cost_usd` since the start would exceed the cap.
- Suggested caps: 16 attempts, $3.00 of reservations. Reservations are worst-case: at the 12,000-token output limit,
  each request reserves about $0.15–0.18.

## Expected cost

From Phase 4's measured usage: Sonnet at about $2/M input and $10/M output, writer input 14k–25k tokens, output
1.4k–2.3k.

| Request | Input tokens | Output tokens | Cost |
|---|---|---|---|
| Writer (unchanged) | 14k–25k | 1.4k–2.3k | $0.05–0.07 |
| Review (`resume-review-v1`) | about the writer's input + 2k–4k (candidate as written and rendered, findings, layout; a shorter system prompt) | 0.5k–1.5k | $0.04–0.07 |
| Correction (`resume-correct-v1`) | about a revision's + 1k–2k | 2k–2.5k | $0.06–0.08 |

- Per operation: about $0.09–0.14 without a correction, $0.15–0.22 with one.
- 4 operations: roughly $0.40–0.90 reported.

## Review protocol

1. For each case, export the candidate and the final résumé as PDFs with `phase4_export.py` (outside the repository;
   random A/B labels).
2. Also export the operation record: review summary, recommendations (accepted and rejected), correction reasons,
   selection reason, layout before and after.
3. Compare blind first. Then check:
   - Did the review find real problems?
   - Were rejected recommendations right to be rejected?
   - Did the correction preserve the strong, quantified accomplishments?
   - Does it fit one page?
   - Did anything get worse?
4. Record the result here, anonymized: no employer names, no personal details. Report request counts and the
   reported cost.

## Known input-data issues to note in the evaluation

These are in My Profile and are not fixed by Phase 5. The reviewer sees the same evidence as the writer:

- Two differently worded descriptions of the same 50+ migration accomplishment. The reviewer may treat them as two
  results, or recommend "consolidating" them.
- Statement fragments that are only a percentage ("30%.", "50%."). They can be cited and pass the number checks
  while meaning nothing on their own.
- An outdated CareerOps statement about immutable approvals. Still active evidence, so neither the reviewer nor the
  writer can know it's outdated.

The review can't detect active-but-outdated statements; only correcting My Profile fixes them.

## Result (2026-12-17, first run)

Four operations (two applications × initial + revision) on a restored scratch copy, the configured Sonnet writer:

- **Requests and cost:** 12 provider requests (writer, review and correction on every case), $0.668 reported,
  $2.10 reserved. Limits were 16 requests and $3.00; neither was reached.
- **Time:** about 35 s per operation (writer 11-12 s, review 8-10 s, correction 10-11 s).
- **Reviews:**
  - All four completed. The reviewer recommended a correction every time.
  - The recommendations were specific, cited existing evidence, and correctly kept personal-project experience apart
    from professional experience.
  - None was rejected as unsupported in three cases; one was in the fourth.
  - No case showed a satisfactory résumé ending without a correction attempt.
- **Corrections:** none was kept.
  - Two were refused as invalid output: a consolidated bullet exceeded the 300-character limit, which the prompt
    didn't state.
  - One was rightly rejected: it added content and grew the overflow from 3 to 7 lines.
  - One was wrongly rejected: protection treated a version number ("Java 17") as a measured result. It had reduced
    the overflow from 7 to 3 lines.
- **Pages:** three of the four final résumés were still two pages, 3-7 lines over.
- **Accuracy:** no blocking findings and no invented experience in any final résumé.

All three defects were fixed afterwards, deterministically: the prompt states the limit and paid additions, version
numbers and fragments are no longer protected, and a failed correction's draft is kept for diagnosis. They have not
been re-run with the real model: a deterministic replay on the stored drafts shows the wrongly rejected correction
would now be kept (still two pages). One sample per case: this says nothing about consistency.

## Stabilization (2026-12-17, no model calls)

Deterministic diagnosis of the six stored candidates (four initial, two corrections) and the eight Phase 4 PDFs,
rendered with resume-render-v4, the template unchanged:

- **Capacity was overstated.** v11 said one page holds "roughly 400-450 words". These résumés have two jobs (one with
  three client headings), two or three projects and one degree, and one page held about 335-345 words of summary,
  skills and bullets: 337 fit (11 pt free), 346 was 2 pt over, 349 about 2.5 lines over, 380 about 6 lines over.
  Measured as all PDF text, headings included, about 400 words fit and 407 or more spilled, in Phase 4 too. The old
  figure came from synthetic résumés with fewer headings.
- **Keep-together amplifies small excesses.** A section heading stays with its first entry, and an entry heading with
  its first bullet. In one case the content was only 2 pt over, but Education (heading and entry) moved whole, so
  3 lines spilled. The amount lost to keep-together was 3-40 pt per case. That is correct behaviour (no orphaned
  headings), so the writer needs headroom, not a smaller margin of error.
- **Short last lines cost whole lines.** Each résumé had 2-4 bullets whose last line held 1-3 words, a full 12.5 pt line
  each: 25-50 pt, about the size of the 3-line overflows.
- **Other factors.** Bullets averaged 140-153 characters (two lines each, rarely three). The summary took 3 lines.
  Skills took 3-4 rows. Three projects appeared in both overflowing cases with that application. Two profile
  statements describing the same piece of work were both cited as separate results. The rejected correction of one
  initial case grew the summary from 3 to 4 lines and the overflow from 3 to 7 lines.

Changes (prompt text and inputs only; their effect on a real model is untested):

- **`resume-draft-v12` / `resume-revise-v6`.** v11 / revise-v5 with two changes:
  - The measured capacity ("about 330-350 words" for that structure, each further job, heading or project costs two or
    three lines), leave 2-3 lines free, and tighten bullets ending in a nearly empty line. There are still no quotas.
  - The validated output limits stated (300 characters and 6 fact ids per line, 3 summary sentences, 12/8 bullets,
    8 categories of 20 skills). The strict schema can't carry them: length keywords are stripped for providers'
    strict mode, and local validation refuses the whole answer.
- **`resume-correct-v1`** now builds on revise-v6 and states its priorities in order:
  1. facts and requests;
  2. one page;
  3. the review;
  4. adding evidence only with room to spare.

  The page steps come in order: tighten short-last-line bullets, remove summary/bullet repetition (never lengthen the
  summary), combine bullets of one group, tighten wording, drop the weakest skills, shorten a relevant project rather
  than removing it, and only then cut lower-value content.
- **Correction inputs:** the layout now carries `lines_to_free` (overflow + 2-line safety margin, `SAFETY_LINES`) and
  `wrap` (summary lines and the bullets with a short last line, `resume_render_v4.wrap`). Material recommendations are
  sent first.

Selection replay on the stored drafts (current code):

- A bare percentage fragment and a project line whose only number is a language version are no longer protected; every other
  quantified fact stays protected.
- With these inputs, no protected fact was released by a request: the revision checklists name no remove/replace of a
  protected fact.
- One initial case is still rejected, rightly: its correction grew the overflow from 3 to 7 lines.
- The other revision's correction would now be kept: it reduced the overflow from 7 to 3 lines, still two pages, with no
  more blocking findings or withdrawn statements, and every requested change kept. It dropped a personal project: the
  reviewer's material layout recommendation offered "drop or fold … into one line or the skills section", and the
  posting names that project's main language only among technologies the company uses. Under the new correction prompt a relevant
  project should be shortened rather than removed. That's a prompt instruction, not a guard, so it needs a real-model
  check.
- Both refused corrections (over 300 characters) left the candidate as the current résumé.
- Limits of deterministic selection: it compares counts (pages, overflow, findings, withdrawn statements, request
  results) and the identity of protected facts. It can't judge whether a shorter résumé is more persuasive, whether a
  dropped project mattered, or whether a reworded bullet still says what the fact says beyond the claim checks.

## Final run and decision (2026-12-17)

Two operations on corrected profile evidence with v12 / revise-v6: one initial generation and one revision of a saved
résumé. 6 requests, $0.333 charged, $1.056 reserved (limits: 8 requests, $1.50). Not a controlled comparison: the
evidence and the prompts both changed.

- **Initial generation:**
  - The first draft fit one page with every quantified result and accurate attribution.
  - The reviewer still called a correction material. One recommendation targeted a problem the draft didn't have.
  - The kept correction changed three lines: two small gains and one first-person phrase.
- **Revision:**
  - The revision ran 3 lines over.
  - The reviewer correctly named the layout problem and how to consolidate.
  - The correction fit one page with 4 lines free and every quantified result.
  - It was rejected by a false positive of the withdrawn-claim guard: an accurate shortened line resembled an older,
    replaced paraphrase of the same accomplishment.

Across six Phase 5 operations the reviewer recommended a correction every time. Decision:
- The review is off by default.
- Corrections are triggered only by measured or concrete problems.
- The withdrawn-claim guard checks the line's own citations and the withdrawn text's removed details.

A deterministic replay shows:
- the initial generation stops after one request;
- the revision's correction is kept (one page, all protected facts).

That correction was written with review input, so the quality of corrections without it is not yet measured. Further
real-model validation happens through actual applications.
