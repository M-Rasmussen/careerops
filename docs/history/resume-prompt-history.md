# Résumé prompt history: model benchmark, v2-v4, v7, consultation

> Moved from `CLAUDE.md` on 2026-12-28 with the wording unchanged. Text describes each stage **as built**: "default", "now"
> and "not yet" mean at that stage. For current versions and rules see `CLAUDE.md`, which wins if they differ.

Read this before changing prompts, to avoid reintroducing a solved problem. v5 and v6 are in
`../features/resume-drafts.md`; v8 and later in `CLAUDE.md`; measurements in `../benchmarks/`.

## Local model benchmark and prompts v2-v4 (2D.3)

- **2D.3A — local model benchmark:** Qwen3 4B Instruct and 8B on fictional scenarios through the real service; results and protocol in `docs/benchmarks/2D3A-local-resume-models.md`. Prompt now `resume-draft-v2` (one section per record, ids only in citation fields, record refs only in `omitted`, keep metrics, no strengthened roles/added outcomes, summary not a copy of bullets, every job included unless explicitly omitted); cloud comparisons must use the same version. "REST API"/"RESTful API" are aliases of "REST APIs". Known: 4B loops in a `gaps` note under v2 (fails as `truncated`). `backend/scripts/resume_benchmark.py` (`plan` = worst-case cost from the public price list; `run` = fictional scenarios through `generate_resume` into a `careerops_bench_*` database only (URL and `current_database()` checked; refused if it holds profiles/applications/documents/jobs), budget capped at $1, model must be in `GENERATION_MODELS`; `drop` removes only such a database) is the benchmark for local and cloud models; cloud setup and routing notes in the benchmark doc. **2D.3C:** prompt `resume-draft-v3` is the default (tailoring permitted: reorder by relevance, faithful paraphrase, combine same-record facts with all citations, consider every project, synthesized summary; every v2 hard limit kept); v2 stays in `SYSTEM_PROMPTS` for comparisons (`build_messages`/`generate_resume`/benchmark `--prompt`), drafts record and assemble with their own version. Numbers may also come from the cited record's own title/role (e.g. a project role "team of 4"), only in bullets/summary sentences citing that record's facts. **2D.3E:** `resume-draft-v4` is the default (v3 + summary states strengths only, gaps keep every missing requirement; no numbers computed from records; the applicant's own part of team work; record technologies aren't task-level evidence); v2/v3 unchanged. Benchmark scenario D (rough notes, ground truth `D_RUBRIC`) runs only with `--scenarios D`; defaults stay A,B,C. The app's generation model is still unconfigured (`GENERATION_MODELS` empty): "Haiku as default" is a recommendation only.

## resume-draft-v7

- **`resume-draft-v7` — interview-focused generation (default):**
  - **Same machinery as v5/v6:** schema, checks and assembly (`resume_draft_v5.FAMILY`); only the instructions and
    context differ.
  - **Instructions (`SYSTEM_PROMPT_V7`):**
    - An expert technical résumé writer and advocate whose goal is the best chance of an interview.
    - Start from the original résumé and tailor rather than rewrite; read the whole posting; keywords only where the
      evidence supports them; transferable experience; keep quantified, technical accomplishments (never drop valuable
      ones to save space).
    - Professional experience first; only the projects that help; a tailored summary; no generic AI phrasing.
    - A complete one page (`PAGE_WORDS_V7`, about 380–420 words) with no bullet or skill quotas.
    - A brief plan against the original before answering, the résumé written once (a full-draft self-review in the
      model's reasoning used the whole 12,000-token output limit and truncated the answer).
    - v5's output-format section and its "Hard limits" (non-fabrication) block, reused verbatim, plus the
      deterministic years figure.
  - **Reasoning cap:** `metered_completion` sends OpenRouter `reasoning: {max_tokens: max_output_tokens // 2}` to models
    whose catalog lists `reasoning` (`ModelPrice.reasoning`), so half the output limit always remains for the answer.
  - **Context, in order:**
    1. `job_posting`: company, title and the complete description (up to 30,000 characters; v5/v6 cut it at 12,000).
    2. `original_resume`: `services/resume_baseline.original_resume`, the master résumé from the Document Library read
       with the isolated extractor. The header above the first section heading is dropped; emails, phones, URLs and
       the applicant's name are redacted. `None` when there's no master résumé.
    3. `applicant_evidence`: all of My Profile, with `professional_experience_years_at_least`.
  - **The baseline is frozen with the draft:** `ResumeEvidence.baseline`, stored as `evidence.baseline_resume`
    (optional key, so older drafts read as having none). The skill check also accepts skills written in it
    (advisory).
  - **Rendering: `resume-render-v3`** (`resume_render_v3.py`), compact for v7:
    - 0.5" margins and tighter spacing (about 400–420 words per page vs about 380 for v2).
    - Concise project headings: the name, then a links line; no role or dates.
    - Built on v2's `layout`/`_pdf`/`_docx` with a `Style` preset. v2's defaults are unchanged and its output is
      byte-identical, so v5/v6 drafts and stored documents keep v2.

## Consultation, pending changes and one-page enforcement (v9)

The consultation was removed in Phase 3, and Phase 5 replaced the retry steps. Models by task, pending changes and
verification are still current.

**Résumé consultation, pending changes and one-page enforcement** (migration 0036):
- **Models by task:** `GENERATION_WRITER_MODEL` (generation, revision, page fitting) and `GENERATION_ASSISTANT_MODEL`
  (consultation questions, conversation), each one of `GENERATION_MODELS`; `GenerationSettings.model_for(task,
  requested)` = the configured task model, else the request's, else the default. `GET /api/ai/generation` returns both;
  the UI uses them (no model picker for the conversation when set). compose.yaml passes them and
  `GENERATION_REASONING_EFFORT`.
- **Consultation:** Prepare runs `resume-questions-v3` (assistant model; up to three material factual questions,
  asked together, once; never about emphasis/tailoring; missing qualifications never block). Questions →
  `needs_attention` (UI "Consulting"); the conversation continues (`assistant-chat-v5`: `ready_to_generate` when it has
  what it needs → status `ready_to_generate`, "Generate résumé"). No questions → written at once. Answers never start a
  generation; only Generate / Skip or an explicit "write it now" (`write_resume_now`) do.
- **Pending changes:** chat `resume_change`s are recorded with `request(..., start=False)` (each request gets an `id`;
  migration 0036 backfilled ids) and never start work; "Generate updated résumé" (POST `task: generate` → revise) or an
  explicit "apply them now" applies all of them in one revision. `DELETE …/resume-preparation/requests/{id}` removes
  one (409 while a running revision is applying it; a queued revision left empty is cancelled). After a revision, only
  requests marked `apply` (asked "now" while it ran) re-queue; the rest stay pending. `PreparationRead.requests`.
- **Writer prompts:** `resume-draft-v9` (default) / `resume-revise-v3` = v8's text edited by `_v9` (writer + hiring
  manager, kinds of experience, no stitched bullets, final editorial review), not a second prompt; revise-v3 adds
  `fit_to_page`. v8-family context/checks/assembly; render-v3.
- **One page and the bounded retry policy** (`resume_preparation.MAX_WRITER_CALLS` = 4 per step): a cut-off/unreadable
  answer is retried once; a change found `not_applied` gets one corrected attempt; the rendered PDF
  (`resume_documents.estimate_pages`, byte-identical to the download) over one page gets one shortening attempt, kept
  only if it is shorter and keeps every applied change. Corrective drafts record the parent of the draft they correct
  (so history labels stay right); superseded attempts are discarded. `verification.page = {pages, attempted, corrected,
  fits}`, `writer_calls`. Nothing re-queues itself. Manual edits re-render the preview and page count (`savedKey`), never
  call a model.
- **Verification:** words compared by stem, instruction words ignored; `partial` (30-60%) reported for checking; an
  `edit` naming technologies is `applied` when they're all there.
- **UI states:** Consulting / Ready to generate / Queued / Reviewing the job / Generating / Revising / Pending changes
  (N) / Formatting issue (preview over one page) / Résumé ready / Generation failed (current résumé unchanged, requests
  kept). Pending changes panel with Remove and Generate updated résumé.

## Made-up examples (2027-01-02)

`resume-draft-v13` / `resume-revise-v7` / `resume-correct-v2` and `assistant-chat-v9` are v12 / revise-v6 / correct-v1 and chat v8 with
other examples and nothing else changed. The earlier examples (v8 to v12) resembled one real career. Examples are never evidence and the
checks compare claims with the applicant's own facts, but an example can still steer another applicant's wording. Earlier versions are
unchanged and pinned by hash (`test_prompt_examples.py`). The effect on a real model's output hasn't been measured.
