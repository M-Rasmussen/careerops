# CareerOps — Claude Code project instructions

## Purpose
CareerOps is a local-first, Dockerized job-application tracker that will progressively add AI-assisted job discovery, matching, and operational monitoring. The full app is private and runs locally; a safe, static React demo using synthetic data will be deployed publicly for portfolio viewers.

## Read first
- `docs/PROJECT_SPEC.md`: goals, scope, architecture, invariants, data model, roadmap.
- `docs/PHASE_01_PROMPT.md`: the original Phase 1 task (completed). The current state is under "Current milestone" below; do not silently implement later phases.

## Stack and architecture
- Backend: Python 3.12+, FastAPI, Pydantic, SQLAlchemy 2, Alembic, psycopg.
- Database: PostgreSQL 17 in Docker with a named persistent volume.
- Frontend (later): React + TypeScript + Vite. Share components between live and demo adapters.
- Agents (later): explicit Python tool loop and an interchangeable OpenAI-compatible LLM provider.
- Operations (later): integrate the existing standalone Node/Express Incident Monitoring System through HTTP; don't copy its code into this repo.
- Dev environment: WSL Linux, Docker Desktop with WSL integration, Bash, Git, VS Code. Do not require PowerShell.

## Non-negotiable correctness and safety
- Never treat a container filesystem as durable storage; use named Docker volumes for the database.
- Never run `docker compose down -v`, `docker volume prune`, or destructive SQL without explicit user approval.
- Backups are separate from persistence. Include a tested `pg_dump` / restore process before real personal data is imported.
- Persist all application records and, later, agent execution/checkpoint data in PostgreSQL.
- Keep secrets in ignored `.env` or secret stores; commit `.env.example` only.
- An application is marked `applied` only after user-confirmed submission or verifiable confirmation. Discovery, draft generation, and clicking an apply link do not count.
- AI agents may suggest or draft actions but cannot submit applications, send external messages, or delete data without explicit approval and authorization.
- Do not scrape websites in violation of restrictions. Prefer permitted job feeds or official APIs.
- The public demo must not require a real backend or paid LLM API. Only synthetic records and clearly labeled prerecorded traces are public; no personal data, credentials, or production database copies.
- Use deterministic code for deduplication, validation, cost limits, and retries; the LLM must not control those policies.

## Engineering conventions
- Prefer simple, maintainable solutions over speculative abstractions. Do not add services, caches, queues, or frameworks unless the phase requires them.
- Use Python type hints, Pydantic validation, SQLAlchemy 2 idioms, Alembic migrations, and pytest.
- Separate API handlers, persistence models, schemas, and service logic.
- Use explicit UTC timestamps in persistent records; return unambiguous ISO-8601 values.
- Protect inputs with validation and bound SQL parameters; avoid SQL string concatenation.
- Write meaningful tests for behavior and failure cases. Do not claim tests passed unless executed.
- One feature branch per task, with descriptive commits. Show commands run, tests/results, changed files, and a concise handoff after each task.
- Ask before adding any paid service or broadening scope materially.

## Current milestone
Phases 1–4B and application-workflow Stages 1, 2A, 2A.1 and 2B are complete: tracker foundation, applications and Excel export, React dashboard with offline demo, optional AI job matching (local Ollama or an OpenAI-compatible provider), and **Phase 4B employer-sourced job discovery** (migrations up to 0012).

Phase 4B, as built:
- Job discovery imports postings from employers' own ATS boards (Greenhouse, Lever, Lever EU, Ashby) through their official public APIs. A board is imported only after **ownership** is verified: the employer's official site (verified domain or a user-approved careers domain) names it, or the user confirmed it, and the provider's own board name / JSON-LD hiring organization doesn't contradict it.
- Company registry (curated seed + manual + discovered), career-source discovery (homepage → careers page → own scripts, JSON-LD, sitemap; bounded standard and per-company deep scans; SSRF-safe pinned fetches; robots.txt honoured), unsupported platforms recorded (Workday, iCIMS, Oracle, Phenom, Eightfold…), domain/careers-domain changes only on user approval, evidence-based company merges.
- Discovery generations (archive without deleting), deduplication across sources, non-vacancy exclusion (interest forms / talent pools), board roles (general vs talent pool), closed-posting tracking (2 complete syncs + 12 h), Save / Pass / Later / Restore / Unsave (never creates or changes applications).
- Background sync worker in the API process over a PostgreSQL task queue: every eligible board synced on Run discovery and every 24 h (configurable, can be disabled), fair overdue-first order, backoff, per-host rate limits, SKIP LOCKED claiming, restart recovery.
- Himalayas and JSearch remain optional and off by default.

Known limitations / not started:
- **Workday ingestion is not implemented.** A sitemap + schema.org JobPosting approach looks technically feasible, but the applicable terms and permission for automated retrieval must be clarified first. Embark's Workday board is recorded (ownership verified) with ingestion disabled.
- iCIMS, Oracle Recruiting, Phenom, Eightfold and similar platforms are recorded but not supported; companies with no verified domain need one entered manually (no search provider).
Application workflow (branch `feature/application-workflow`, migrations 0013–0016), as built:
- **Stage 1 — application drafts:** "Start application" on a saved job creates (or reopens) one `preparing` draft and opens its Preparation page. Drafts have no submission date and never count as Applied; Unsave keeps drafts.
- **Stage 2A — Applicant Profile** (`/profile`, API `/api/applicant-profile`; `/api/profile` remains the AI-matching résumé): single-row profile (id = 1) with contact details, links, education, employment, skills and common application questions (tri-state, never defaulted). Completeness indicator (X of 6). The live profile starts empty; nothing is inferred.
- **Stage 2A.1 — resume import:** PDF (pypdf) or DOCX (stdlib zip/XML) parsed locally by a deterministic rule-based parser in an isolated, time/memory-limited child process; no AI, no network, file never stored or logged. Preview returns suggestions with source evidence and "needs review" flags compared against the saved profile; only `POST /resume/import` writes, all-or-nothing, with an idempotency key (`applicant_profile_imports`). Common application questions are never imported. Upload limit `RESUME_MAX_BYTES` (5 MiB). `ResumeParser` is the seam for a future AI-assisted parser.
- **Stage 2B — application-specific applicant information:** Start Application creates the draft and its own copy of My Profile in one transaction (`application_applicant_info`, one row per application: JSONB `snapshot` = `schemas.ApplicantSnapshot`, now schema_version 2 (see 2D.0), `version` for optimistic concurrency). Edited on the Preparation page via `/api/applications/{id}/applicant-info` (GET, PATCH, GET `/compare`, POST `/refresh`). Edits never touch My Profile or other applications; My Profile changes reach an application only through a selective, confirmed refresh (records matched by `source_id`; nothing removed automatically). Read-only once the application is submitted. Saves on the Preparation page are queued (one at a time, each with the latest version), so only a genuine change from another tab gets a 409. This snapshot is the input contract for later document generation and autofill.
- `scripts/delete_drafts.py`: deletes named Preparing drafts only (dry run by default; refuses submitted applications).
- No authentication: the profile is readable by anyone who can reach 127.0.0.1. Every API route refuses Host headers other than `localhost` / `127.0.0.1` (any port) with 400 (`TrustedHostMiddleware` in `app/main.py`, DNS-rebinding protection); the Vite proxy uses `changeOrigin: false` so the browser's Host reaches the API. Every POST/PUT/PATCH/DELETE also needs `X-CareerOps-Request: 1` and is refused (403) with a foreign, `null` or malformed Origin or `Sec-Fetch-Site` other than `same-origin` (`CrossSiteRequestMiddleware`, CSRF protection; the live adapter's `request()` sends the header, local scripts and curl must too). Vite `cors: false` (its default approved other localhost origins). No OCR for scanned PDFs.

Stage 2C — Document Library (in progress on `feature/document-library`): migration 0017 (`document_files` bytes in PostgreSQL addressed by SHA-256, `documents`, immutable `document_versions`, `application_document_selections`; constraints and triggers documented in `models.py`) and the internal storage service `app/services/document_storage.py` (store / read / delete_if_unreferenced / purge_unreferenced; never commits, callers own the transaction; inputs must already be validated), validation `app/services/document_validation.py` (reuses `resume/files.py` checks; `DOCUMENT_MAX_BYTES`, default 5 MiB) and the library quota `document_storage.store_within_quota` (`DOCUMENT_LIBRARY_MAX_BYTES`, default 250 MiB of unique stored bytes; concurrent uploads serialized by a transaction-level advisory lock; only stored files used by a version count). API `/api/documents` (2C.5A): POST upload (raw body, `?kind=`, percent-encoded `X-Document-Title` / `X-Document-Filename` headers so names never reach the access log), GET list, GET `/{id}`, GET `/versions/{id}/content` (attachment, nosniff, no-store, hash-checked). 2C.5B: POST `/{id}/versions` (same raw-body upload; next version number under the document's row lock; 409 if identical to the current version; earlier bytes may return as a new version) and PATCH `/{id}` JSON `{title?, is_master?}` (master: library documents only, replaces the previous master of that kind; master changes serialized by advisory lock `documents.MASTER_LOCK`, the partial unique index is the backstop). 2C.5C: DELETE `/{id}` (library documents only; refused while master or selected by an application; versions cascade; only that document's unshared bytes are removed via `delete_if_unreferenced`) and DELETE `/versions/{id}` (earlier versions only: the current one can't be deleted, so a document always has a version and numbers are never reused; refused if selected). Documents of a submitted (non-Preparing) application can't be renamed, versioned or deleted. Lock order: master lock → application → document → versions → files (→ quota lock); document changes read the owner unlocked first (ownership can only be cleared). Uploads require a binary content type. No application-document management or UI yet.
- **2C.6A — deleting an application:** only Preparing drafts can be deleted; submitted applications are a record and are refused (409, `SubmittedApplicationProtected`, status read under the row lock so a concurrent submission can't race it; the drafts script refuses them too). A draft that owns documents: `DELETE /api/applications/{id}?documents=delete|keep` (and `scripts/delete_drafts.py --documents delete|keep`); without a choice it's refused (409 / `DraftDeletionRefused`) and nothing changes. `delete` removes the application's selections, its own documents and their unshared bytes; `keep` detaches them into the library (never masters). One transaction (`documents.release_application_documents`). Applications without documents delete as before.
- **2C.6B.1 — document selection:** `GET /api/applications/{id}/documents` (selections + the application's own documents, metadata only), `PUT …/documents/selection/{kind}` `{version_id}` and `DELETE …/documents/selection/{kind}` (`app/services/application_documents.py`). At most one resume and one cover letter per application, pinned to an exact version of a library document or the application's own (never another application's; kind must match); master changes and newer versions never move a selection. Preparing only (409 once submitted; submission keeps the selection). Locks: application FOR UPDATE → the version's document FOR SHARE. A selection records the intended document, not what an employer received.
- **2C.6B.2 — application copies:** `POST /api/applications/{id}/documents` `{source_version_id}` copies an exact **library** version into a new document owned by that Preparing application (version 1, `source='copied'`, `copied_from_version_id`, same stored bytes: no new storage or quota). Never a master, never auto-selected; source untouched (copies of copies and other applications' documents refused, 409). Further versions use `/api/documents/{id}/versions` while Preparing. Deleting the source later clears `copied_from_version_id` (ON DELETE SET NULL); the copy's bytes stay.
- **2C.7 — backups:** document bytes are in PostgreSQL, so `scripts/backup.sh` (now: optional source db, `*.partial` then rename, archive read-back check, mode 600) already covers them. `scripts/restore.sh` refuses existing/system scratch targets, checks the archive first, restores with `--single-transaction --exit-on-error`, and always restarts the API after a live restore. `scripts/verify_backup.sh` (+ `backend/scripts/backup_check.py`, only `careerops_backupcheck_*` databases) verifies a full synthetic round trip.
- **2C.8A — Documents page** (`/documents`, `pages/DocumentsPage.tsx`): library list (title, kind, master badge, latest version, format, updated), per-document versions (number, format/size, file name, date, source) and exact-version downloads (server file name, object URL revoked); upload form (kind, title, PDF/DOCX ≤ 5 MB checked client-side, server authoritative; one upload at a time; never sets master). Live adapter sends the raw file with percent-encoded `X-Document-Title`/`X-Document-Filename` headers. Demo (`demo/documents.ts`): fictional metadata in memory, uploads never read the file, downloads are a text placeholder.
- **2C.8B — document management UI:** each row has Manage / Download; the Manage panel offers make/clear master (one per kind; shows which master it replaces), rename (title in the PATCH body), upload new version, the version history with Download and Delete (never for the current version), and a separate Delete document (disabled for the master until cleared; confirms first). The API stays authoritative: its 409s (selected by an application, identical version, master) are shown as-is. The demo simulates the same rules (a fictional application has selected the master resume's v1). No UI for application documents yet.
- **2C.9A — Preparation page document selection** (`pages/ApplicationDocumentsSection.tsx`): Resume and Cover letter panels show the selected document (title, master badge, library vs this application's copy, exact version, format, a note when a newer version exists) with Download and Clear, and a picker (document, then exact version; latest by default) that calls the selection API. Nothing is selected automatically; selections stay pinned to their version. Submitted applications: read-only. The UI says a selection records intent only (CareerOps doesn't send documents). Demo keeps selections in memory in `demo/documents.ts`.
- **2C.9B.1 — application copies UI:** the picker's **Create application copy** (library documents only) copies the chosen exact version via `POST /api/applications/{id}/documents`; the copy is listed under "This application's copies" (never selected automatically; selected through the picker like any version), and each copy has **Upload new version** (`/api/documents/{id}/versions`) while Preparing. Library documents are never edited from this page. Demo: copies are owned in memory, follow the API's rules, and `documents.forget` drops a deleted draft's copies and selections.
- **2C.9B.2 — managing copies:** `DELETE /api/applications/{id}/documents/{document_id}` (`application_documents.delete_owned`): only the owning Preparing application's copy (library document 409, another application's 404, submitted 409, selected 409: clear or change the selection first; never cleared automatically); versions cascade and only unshared bytes are removed (`delete_if_unreferenced`), one transaction; locks application FOR UPDATE then the document. Copies are renamed with `PATCH /api/documents/{id}` (Preparing only). UI: Rename and Delete copy per copy (delete disabled while selected; confirms first).

Stage 2D — AI document generation (in progress on `feature/ai-document-generation`; new resume drafts use resume-draft-v5 since 2D.5G):
- **2D.0 — structured Projects:** migration 0018 (`applicant_projects`: name required; optional role/context, http(s) URL, dates, `is_ongoing` (no end date), description lines, and `technologies` used on that project only, so they're attributable to it; the Skills list stays global). A `projects` entry in `applicant_profile.COLLECTIONS` gives the usual CRUD/reorder routes (`/api/applicant-profile/projects`) and flows through snapshot copy, compare and selective refresh. Projects don't count toward completeness (still X of 6). `ApplicantSnapshot` schema_version 2 adds `projects`; stored version-1 snapshots read as having none (no data migration) and are written as version 2 on their next save (submitted ones never change). Resume import is unchanged: it fills only links/education/experience/skills (`importer.IMPORTED`); a résumé's Projects text stays in the preview's unrecognized sections. No automatic project extraction.
- **2D.1 — AI provider and cost foundation (backend only):** generation models are a server-side allowlist (`GENERATION_MODELS` = `ollama:<model>` / `openrouter:<vendor/model>`; clients pick by id only; base URLs fixed: `GENERATION_OLLAMA_BASE_URL`, `https://openrouter.ai/api/v1`); no paid model is ever the implicit default. `OPENROUTER_API_KEY` is optional (local-only works without it) and never logged or returned. The existing `OpenAICompatibleProvider` gained optional tools, `response_format`, server-chosen extra fields, `usage.cost` / `finish_reason` / `id` parsing, errors inside 200 responses, and HTTP-error `reason`s (auth, credits, spending_limit via `metadata.limit_source` on 402 or 403, rate_limited, no_provider, timeout); matching keeps `kind="provider_http_error"`. Prices come from OpenRouter's public `/models` (`agent/pricing.py`, cached 1 h, missing/invalid price → refused). `services/ai_usage.metered_completion` is the only way to call a generation model: reserve (advisory lock `BUDGET_LOCK`, worst case = prompt estimate at 2 bytes/token + every `max_tokens` output token, incl. reasoning; per-generation cap across an `operation_id`; monthly UTC budget) → call (no DB connection; OpenRouter `provider: {data_collection: deny, require_parameters: true, max_price, zdr?}`, no model fallback) → settle (reported cost replaces the reservation; uncertain outcomes stay charged at the estimate; only pre-inference refusals 400/401/402/403/404/413/422/429/503 release it; stale reservations swept after 1 h). Ledger = `agent_runs` (migration 0019: `operation_id`, `cost_status` none/reserved/reported/assumed, `estimated_cost_usd`, `reported_cost_usd`, `provider_request_id`, consistency CHECKs). Matching's daily limit counts `kind = 'job_match'` only. `GET /api/ai/generation`: models, budget (estimates), privacy disclosure; no secrets. The only hard spending cap is the OpenRouter key's own limit.
- **2D.2A — resume generation engine (backend core, nothing persisted):** `agent/resume_facts.build_evidence(snapshot)` turns an application's snapshot (v1 or v2; never My Profile) into numbered evidence: employment X1.., projects P1.., each description line a fact (X1.1..) kept verbatim; short headings above bullets are `context` (citable, never sole support); education E1..; skills by name; contact details and answers excluded. `agent/resume_draft`: strict `ResumeDraftOutput` (summary, experience/projects sections by ref with fact-cited bullets, skills, education refs, omitted, gaps; no employer/title/date/school fields), the prompt (job description as untrusted JSON data, capped 12k chars), `check()` (blocking: unknown/foreign/context-only citations, unknown/duplicate refs, quantities not in the cited facts or record dates (unit-aware: same value in the same unit category - 40% = 40 percent, 2 hours = 120 minutes, $50k = 50,000 USD, 1.2M = 1,200,000; the same number with another unit is `unit_mismatch`, a unit the source never states is a `unit_unverified` warning), technologies not in that record's description/list (global skills don't count), skills not in the snapshot, empty draft; warnings: omissions, low wording overlap, first person, duplicates) and `assemble()` (generated wording under the snapshot's identity fields). `services/resume_generation.generate_resume` = one `metered_completion` (kind `resume_generation`, schema validated inside the metered call so malformed output fails the run) + check + assemble; `load_inputs` reads a Preparing application's snapshot and job.
- **2D.2B — persistent drafts (backend):** migration 0020 `document_drafts` (kind `resume`; status generating/ready/failed/discarded; `version` for edits; `model_id`, `prompt_version`, `snapshot_version`, `job_description_sha256`, `idempotency_key` UNIQUE, `runner` = API process, `run_id` -> agent_runs; JSONB `evidence` (no contact details), `generated` (model output, set once), `content` (editable), `report`; `error_type`/`error` safe). DB: one generating draft per application (partial unique index), status/content CHECKs, trigger keeps identity/evidence/`generated` immutable, nothing returns to generating, failed -> discarded only, discarded final; CASCADE with its (Preparing) application. `services/document_drafts`: `start` (application FOR UPDATE, idempotent replay, refuses a second generating draft, stores evidence) -> FastAPI BackgroundTasks `run` (generate_from_evidence via metered_completion, operation_id = draft id, no retry) -> `finish` (application FOR UPDATE again: submitted meanwhile = failed `application_submitted`, nothing kept, cost recorded). Ready even with blocking findings (report says so). `edit` (Preparing + ready + version; refs/facts must exist; same `check()` re-run; edited text marked `edited`), `discard` (not while generating). Drafts of another process (restart) or older than 1 h become failed `interrupted` when read. API `/api/applications/{id}/document-drafts` (POST 202/200 replay, GET list, GET/PATCH `/{draft_id}`, POST `/{draft_id}/discard`); another application's draft is 404; submitted: read-only (409).
- **2D.3A — local model benchmark:** Qwen3 4B Instruct and 8B on fictional scenarios through the real service; results and protocol in `docs/benchmarks/2D3A-local-resume-models.md`. Prompt now `resume-draft-v2` (one section per record, ids only in citation fields, record refs only in `omitted`, keep metrics, no strengthened roles/added outcomes, summary not a copy of bullets, every job included unless explicitly omitted); cloud comparisons must use the same version. "REST API"/"RESTful API" are aliases of "REST APIs". Known: 4B loops in a `gaps` note under v2 (fails as `truncated`). `backend/scripts/resume_benchmark.py` (`plan` = worst-case cost from the public price list; `run` = fictional scenarios through `generate_resume` into a `careerops_bench_*` database only (URL and `current_database()` checked; refused if it holds profiles/applications/documents/jobs), budget capped at $1, model must be in `GENERATION_MODELS`; `drop` removes only such a database) is the benchmark for local and cloud models; cloud setup and routing notes in the benchmark doc. **2D.3C:** prompt `resume-draft-v3` is the default (tailoring permitted: reorder by relevance, faithful paraphrase, combine same-record facts with all citations, consider every project, synthesized summary; every v2 hard limit kept); v2 stays in `SYSTEM_PROMPTS` for comparisons (`build_messages`/`generate_resume`/benchmark `--prompt`), drafts record and assemble with their own version. Numbers may also come from the cited record's own title/role (e.g. a project role "team of 4"), only in bullets/summary sentences citing that record's facts. **2D.3E:** `resume-draft-v4` is the default (v3 + summary states strengths only, gaps keep every missing requirement; no numbers computed from records; the applicant's own part of team work; record technologies aren't task-level evidence); v2/v3 unchanged. Benchmark scenario D (rough notes, ground truth `D_RUBRIC`) runs only with `--scenarios D`; defaults stay A,B,C. The app's generation model is still unconfigured (`GENERATION_MODELS` empty): "Haiku as default" is a recommendation only.
- **2D.4A — resume draft review UI** (`pages/ResumeDraftSection.tsx` on the Preparation page; no backend change): lists the application's drafts (newest active shown; discarded ones read-only), polls a generating draft, shows failed drafts without retrying, and renders a ready draft from the draft's own recorded evidence (never My Profile; a notice when the application's applicant info version changed since). Each summary sentence and bullet shows its citations and the cited facts with their record; missing citations are flagged, blocking findings and warnings listed (passing checks is never called accurate). Text edits save through PATCH with the draft `version` (server re-runs checks; 409 keeps the edits and offers a reload; empty text refused client-side); the generated original is shown for edited lines; unsaved edits warn on page unload. Generate only when `GET /api/ai/generation` lists an available model (cloud models confirm first, with the privacy disclosure; one idempotency key per click); submitted applications are read-only. Discard confirms. No approve / save-to-Documents / download: a draft never becomes or selects a document. Live errors are `ApiError` (keeps the HTTP status). Demo: no drafts, never generates.
- **2D.4B — approval:** migration 0021 `document_draft_approvals` (insert-only: an UPDATE trigger refuses changes; unique per draft revision; CASCADE with its draft/application). `POST …/document-drafts/{id}/approve` `{version, acknowledge_warnings}` (201 new, 200 same revision already approved; 409 not ready / not the current revision / submitted; 422 blocking findings or unacknowledged warnings) and `GET …/{id}/approvals/{approval_id}`; drafts list their `approvals`. `service.approve` locks application then draft (same order as edits, so edit/approve are serialized), re-runs the checks, and stores a self-contained copy: content, evidence, `resume` (content under the recorded records), `contact` (résumé header fields + links from the application's applicant info at approval, with its version), report, model/prompt/snapshot provenance. No model call, no document/selection/master change. UI: Approval panel (confirm; save first; blocking blocks; warnings need a checkbox; 409 offers reload; approved revision labelled, earlier ones listed). Unsaved draft edits use the existing `useUnsavedWarning` (in-app links + tab close; not browser back/forward: BrowserRouter has no blocker, and a data router breaks the jsdom tests).
- **2D.4C — rendering approved résumés:** `services/resume_render.py` (RENDERER_VERSION `resume-render-v1`): one layout spec from an approval's frozen `resume` + `contact` only, rendered as PDF (ReportLab, Liberation Sans from Debian `fonts-liberation2` installed in the API image; characters the font lacks are refused with a message, never dropped) or DOCX (python-docx; template thumbnail/customXml/app.xml removed, fixed core properties and ZIP timestamps). Byte-reproducible per approval/format/renderer version. Never shows fact ids, checks, gaps or omitted lists; nothing truncated (more pages instead). `services/resume_documents.create_from_approval`: render (no lock) → validate like an upload → one transaction: application FOR UPDATE (Preparing), re-check, `store_within_quota`, new application-owned document + version 1 `source='generated'` + provenance row. Migration 0022 `rendered_document_versions` (insert-only; PK = version id, CASCADE with the version; approval/application/draft ids copied, not FKs, so provenance survives the approval's deletion when a document is kept; unique approval+format+renderer version = idempotency). API `POST …/document-drafts/{id}/approvals/{approval_id}/documents {format}` (201 new / 200 existing; 404/409/422/507); approvals list their `documents`. Downloads and selection reuse the existing endpoints and picker; never selected or master. UI: Create PDF / Create DOCX / Download per approval on the Preparation page (one request at a time), and the documents section reloads and labels generated copies.
- **2D.4E — provenance hardening:** migration 0023 adds to `rendered_document_versions`, copied at rendering from the frozen approval: `approval_sha256` (`resume_documents.approval_fingerprint`: SHA-256 of the UTF-8 JSON `{"contact", "format": "approval-content-v1", "resume"}` with sorted keys, compact separators, no ASCII escaping; `fingerprint_version`), `model_id`, `prompt_version`, `approved_at`, `warnings_acknowledged`. CHECK: all set or all empty (empty only for a pre-0023 row whose approval was already gone: backfill uses existing approvals only). Provenance is insert-only and now also refuses DELETE while its version exists (it goes only with its version). The fingerprint identifies the approved content; it doesn't reconstruct the approval's evidence or text, which go with the approval when a Preparing application is deleted (documents kept).
- **2D.5A — composition foundations (no prompt, output or renderer change):** migration 0024 adds `applicant_projects.repository_url` (GitHub repository: github.com/owner/repo only) and `demo_url` (live demo); the existing `url` stays an unlabelled "Other link" (never assumed to be a repository). Snapshots need no migration or version bump: projects stored without the keys read as having neither link (and compare as unchanged); new links reach applications only through the selective refresh. Evidence (`agent/resume_facts`), fact ids/kinds/text unchanged: employment accomplishments get `group` = id of the nearest group heading above them in the same record (a context fact passing `is_group_heading`: a trailing colon, or a short line not starting like an action ("Led…", "…ed"); a context line that isn't one ends the group, so nothing is credited across an unclear boundary; projects are never grouped; nothing from technologies or the job); records get `period` (start/end (year, month|None), current) and projects `links` (("link"|"repository"|"demo", url)); `chronological()` = current first (latest start), then end (or start) date, missing month counts earlier, undated last, ties keep the applicant's order, nothing computed. Stored evidence without these keys reads as unknown (never re-derived). `_record_json` is unchanged: v2-v4 messages and the v4 schema are pinned by hash in `test_resume_composition_foundations.py`. `agent/skill_categories.py`: résumé categories (Languages, Backend, Frontend, Databases, Cloud & DevOps, Platforms & Tools, Testing, Data & AI) from the applicant's own category when its words point to exactly one, else the shared vocabulary (frameworks split Backend/Frontend), else None (uncategorized, kept); duplicates (aliases) marked, never dropped. Not yet used by any prompt.
- **2D.5B — resume-draft-v5 (implemented, not the default):** `agent/resume_draft_v5.py` (prompt, strict schema `ResumeDraftOutputV5`: v4's fields with `skill_groups` [{category: one of the 8, skills}] instead of `skills`, up to 12 bullets per job; `build_messages` sends employment newest first, heading/group markers and category hints, no links; `check`; `assemble` → `GeneratedResumeV5`). v5 selects from the evidence (relevance, depth, results, metrics, recency, no repetition; soft size targets, never padding). Checks added for v5 only: `mixed_groups` (a bullet may combine facts of one client/context group, its own heading included; blocking), a short employment line that isn't a group heading is an ordinary accomplishment, `technology_not_in_cited_facts` is blocking (a record's technology list never supports a task claim; cited facts or the record's own title must name it; aliases via the shared vocabulary), `unsupported_leadership` (a bullet starting with Led/Managed/Owned/Oversaw/Supervised/Directed/Headed/Spearheaded/Mentored/Coached/Architected needs that kind of claim in the cited facts or the record's title; blocking), skills must be the applicant's own or shown in a record's facts (blocking; a list alone isn't enough), warnings `duplicate_skill`, `duplicate_category`, `summary_repeats_bullet`; numbers/units/citations/summary checks as v4. Assembly: employers by `chronological()`, each job's bullets under its headings (no heading first, then headings in the applicant's order, the model's order within each; `bullets` = all in display order), project `links`, flat `skills` kept for renderer v1. `agent/resume_versions.py` dispatches by a draft's recorded `prompt_version` (parse/check/assemble/messages/schema) in generation, drafts (edit refuses the other version's format: 422), approval and the API (`Content`/`Resume` unions, v5 tried first); `run` uses the draft's own version. The default stays v4 (`resume_draft.PROMPT_VERSION`); v5 only via tests or the benchmark (`--prompt resume-draft-v5 --scenarios E`; scenario E is fictional: current job, a consultancy with three client groups, projects with links). v4's check was split into shared helpers without behaviour change. The UI doesn't show v5 drafts yet (2D.5C), and renderer v1 shows a v5 approval flat.
- **2D.5C — v5 review/editing and resume-render-v2:** the Preparation page shows a v5 draft (`pages/ResumeDraftV5.tsx`; v2-v4 drafts keep the text-only editor, shared pieces in `pages/DraftParts.tsx`) as Summary (one paragraph; sentences with evidence), Technical skills (by category), Professional experience (newest first, the server's order; the applicant's headings read-only; a bullet's group follows from what it cites, so ↑/↓ move only within its group), Projects (links), Education, then "Not on the resume" (left out, gaps). Edits change an unsaved working copy saved through the same PATCH (version-checked; 409 keeps edits; the server re-runs v5 checks): remove a bullet (a section keeps one), restore generated bullets (matched by citations), add unused accomplishments verbatim with their citation (headings/context never offered; facts over 300 characters can't), remove/restore projects (kept consistent with `omitted`; restored records get their generated bullets or first accomplishment), remove/move/add skills (only `skill_options`: the applicant's skills or technologies shown in a record's facts, aliases by canonical key; moving a category is presentation only). `GET …/document-drafts/{id}` adds `fact_kinds` and `skill_options` for v5 (`resume_draft_v5.review_aids`). `GET …/{id}/page-estimate` (read-only, saved revision, in-memory PDF with the renderer approval would use; nothing stored). `services/resume_render_v2.py` (RENDERER_VERSION `resume-render-v2`): one layout for PDF and DOCX (header; SUMMARY; TECHNICAL SKILLS "Category: a, b"; PROFESSIONAL EXPERIENCE "Employer — Title, Location" + right-aligned dates, client headings (DOCX Heading 2), bullets; PROJECTS with labelled GitHub / Live demo / Link hyperlinks; EDUCATION "Institution — Degree, Field" + graduation date = the end of the recorded range); deterministic; reuses v1's font, glyph-refusal and ZIP helpers; v1 untouched (its output pinned by hash in `test_resume_render_v2.py`). `resume_documents.renderer_for`: v5 approvals render with v2, every earlier approval with v1; provenance and the idempotency lookup use that renderer's version. Frontend tests: `testTimeout` 20 s (vite.config.ts) and Testing Library `asyncUtilTimeout` 5 s (setup.ts): the intermittent failures were time limits under CPU load (reproduced by running two suites at once), not wrong behaviour.
- **2D.5E — v5 technology evidence:** the shared matcher (`technologies_in`) accepts ambiguous names (Celery, Express, Spring, Rust, Swift, Spark, Flask, Redux, ...) only written exactly, so a lowercase fact ("moved ... to celery jobs") didn't support "Celery jobs" (a false blocking finding in the 2D.5D benchmark). v5 now reads evidence with `resume_draft_v5.evidenced`: the shared matcher plus, for names the applicant lists (that record's technology inventory or the skills), any capitalization as a whole word next to technical context (`TECH_CONTEXT` nouns within 3 words, a neighbouring technology, or ".js"); one- and two-letter names stay exact; an inventory alone is never evidence. Used for v5's cited-fact support, record attribution, fact-shown skills and `review_aids`; the claim side (names in the model's wording) is unchanged and v4 is untouched. Tests: `test_resume_v5_evidence.py`; the scenario E workflow end to end: `test_resume_v5_e2e.py`. The recorded D output re-checks with only its omitted-job warning. **2D.5F:** `resume_draft_v5.DERIVATIVES` lists established verb forms that name one technology (only Docker so far: dockerize/dockerized/dockerizing/dockerizes and the -ise spellings), matched in any capitalization as whole words in the cited fact; no general suffix stripping ("containerized" alone isn't Docker). Both 2D.5D/final D benchmark outputs now re-check with warnings only.
- **2D.5G — v5 is the generation default:** `resume_versions.PROMPT_VERSION = "resume-draft-v5"` is what new drafts record (document_drafts, resume_generation and the benchmark import it from there); `resume_draft.PROMPT_VERSION` stays "resume-draft-v4" as v4's own version. Existing drafts keep their recorded version for reading, editing, checks, approval and rendering (v1 for v2-v4, v2 for v5). Tests covering v4 drafts pin `service.PROMPT_VERSION` to v4 (autouse in test_document_drafts / test_draft_approvals / test_resume_documents / test_document_provenance; explicit elsewhere); `test_resume_v5_e2e.py` uses the real default.
- **2D.6A — review UX after the first real v5 draft:** the missing projects were a frozen snapshot (the application was started before the projects existed in My Profile; snapshots change only by the selective refresh), not a generation fault. The v5 review now shows **Available projects** (projects in the draft's evidence that aren't on the resume, including ones the generator never listed as left out) with **Add to resume** (its generated bullets, or up to 4 of its own accomplishments verbatim and cited), and explains a draft with no project evidence (the application has projects now: generate a new draft; only My Profile has them: Refresh from My Profile first). Technical skills show as compact "Category: a, b" rows; **Edit skills** / Done opens the add/move/remove controls. The summary is a paragraph with **Edit summary** (per-sentence editing, so each sentence keeps its citations; live preview; remove a sentence; Cancel restores the saved sentences). Skill category hints: a bare catch-all own category ("Tools", "Misc", "Other") yields to a specific vocabulary category (REST APIs -> Backend); specific choices, including a written-out "Platforms & Tools", are kept.
- **2D.6B — My Profile is the single source:** the Preparation page shows a compact **Applicant profile** card ("Using your latest saved My Profile information." + View My Profile) instead of the per-application editor (`ApplicantInfoSection` removed; the `/api/applications/{id}/applicant-info` API, its stored snapshots and the adapter methods stay for compatibility and history, but nothing in the UI edits them). `document_drafts.start` captures the latest saved My Profile (`profile_snapshot`: `snapshot_from_profile(get_profile())` under `applicant_profile.lock_profile(shared=True)`, advisory key 4_041_003; every profile write and the resume import take it exclusively, so a capture never sees half an edit) inside the start transaction, before the model call; that evidence is the draft's, immutable. New drafts record `snapshot_version` 0 and approvals `applicant_info_version` 0 (= My Profile); earlier rows keep their application-copy versions. The approval header and the page estimate use My Profile's contact details at that moment. Existing drafts, approvals, documents and the applications' own copies never change; incomplete profiles get "Add employment or project descriptions to My Profile first" (422) with an Open My Profile link.
- **2D.7A — Requirements to Verify and evidence capture (no migration, no model call):** a draft's gaps (the model's requirement + note, unchanged) are classified on read by `agent/requirements.py` (`CLASSIFIER_VERSION` "requirements-v1", returned as `requirements` / `requirements_version` on `GET …/document-drafts/{id}`, never stored) against that draft's own frozen evidence: `partially_supported` (an accomplishment shows a named technology (v5 `evidenced`) or ≥2 of its distinctive words; "only in personal projects" when so), `not_documented` (its words appear somewhere in the profile but no accomplishment shows it), `not_demonstrated` (nothing mentions it), `uncertain` (nothing distinctive, or no structured dates), `supported_by_dates` (a role duration, "N+ years as a <role>", met by dated jobs whose title contains the role words). Durations are lower bounds (missing month = latest start / earliest end, overlaps once, undated records listed and not counted, current jobs end at the draft's creation); a technology's or topic's duration is never read from job dates; nothing is ever written onto a resume. Wording is about the evidence, never the applicant. **Add my experience** (`services/profile_evidence.py`; `GET /api/applicant-profile/accomplishments/targets`, `POST …/accomplishments/preview`, `POST …/accomplishments` with `base_sha256` + `confirmed: true`): one line composed from the applicant's own fields (action, result, `Technologies: …`, context; ≤300 chars, not rewritten, user-attested, not verified) inserted as a bullet into an existing employment/project record of My Profile, at the end of the chosen client/context group (or before the first group heading, or at the end); refused if it would change how any existing line is read. Blocking: exact duplicate in the record, copy of the requirement, too long, unknown record/group (422); warnings: near duplicate, another group's client named, a year outside the record's dates, close to the requirement's wording. Written through `update_record` under the exclusive profile lock; stale description = 409, a repeated save = 200 unchanged (no new table). Skills are never added automatically: technologies not in Skills are offered as separate "Add X to Skills" buttons. Existing drafts, approvals and documents never change; new evidence reaches the next generation. UI: `pages/RequirementsToVerify.tsx` (v4 and v5 views; form → preview → confirm; "Create a new resume version to use this experience." is informational). Design for 2D.7B (revisions) and 2D.7C (section rewriting): `docs/design/2D7-resume-revisions.md`.
- **2D.8A — long-form evidence:** "Add my experience" now saves **detailed experience** instead of one 300-character bullet (the 2D.7A bullet insertion into `description` is gone). Migration 0025 `applicant_evidence_entries` (additive: one row per entry; `experience_id` XOR `project_id`, CASCADE with its record; optional `group_heading` (a heading line of that job's description, as written; jobs only); `body` 1-20,000 chars kept as written (line breaks), `technologies`, `result`, `context` (≤5,000), `requirement` (metadata only, never evidence), `provenance` 'user_provided', unique `idempotency_key`). API `GET /api/applicant-profile/evidence` (list), `GET …/evidence/targets`, `POST …/evidence/preview` (statements, issues, `new_skills`, `base_sha256` = fingerprint of the record's description + its entry ids), `POST …/evidence` (`base_sha256`, `idempotency_key`, `confirmed: true`; 201 / 200 same key / 409 stale / 422 blocking). Checks: exact duplicate of an entry or a description line, copy of the requirement, >30 entries per record (blocking); near duplicate, another client named, year outside the record's dates, close to the requirement (warnings). Evidence: `resume_facts.build_evidence(snapshot, entries)` appends each entry's statements (`split_statements`: lines, then sentences; only separating whitespace dropped) to its record's facts as accomplishments (`Fact.source` = "entry:<id>:<n>", stable; stored as an optional key), under the heading whose text matches (no match = ungrouped, never another client); entry technologies join the record's list (reads ambiguous names only, never support a claim). `profile_evidence.current_evidence(session)` (shared profile lock, then profile + entries) is the one source for generation (and matching, 2D.8C). v5's prompt and checks are unchanged (statements are ordinary facts); stored drafts read as before. No My Profile management UI for entries yet (read-only list via the API). The preview shows the whole text (pre-wrap) and how it splits into statements; CSS keeps Requirements to Verify within its container (min-width 0, wrapping).
- **2D.8B/C — AI matching reads My Profile** (audit: `docs/design/2D8-matching-audit.md`; before this, matching read only the pasted `candidate_profiles.resume_text` and discovery only displayed existing assessments). `agent/matching_profile.py` builds the applicant side from `profile_evidence.current_evidence` (the same evidence as resume generation, captured once per run under the shared profile lock): professional_experience (newest first, statements with `client_or_context`, headings not statements), projects (not employment), listed_skills (familiarity only), education; no contact details. Prompt `job-match-v3` (orchestrator): verbatim quotes from one statement/record line/skill/education entry (`matching_profile.locate`, enforced by `save_match_assessment`), professional vs project said in notes, list-only skills at most partial, no years from dates, "not shown" never "lacks". Migration 0026 adds nullable `job_matches.profile_source` ('my_profile'; NULL = old pasted profile), `profile_fingerprint`, `job_fingerprint`, `profile_snapshot`, `prompt_version` (CHECK all set for 'my_profile'). `matching.freshness` (read-only): historical (pasted profile) / stale (My Profile fingerprint, saved job + description, prompt version, or configured model differ; reasons listed) / current; `evidence_sources` maps each quote to its source (kind, record, client). `JobMatchRead` adds `profile_source`, `freshness`, `stale_reasons`, `evidence_sources`. One assessment per job at a time (409 while a `running` job_match run younger than `max_steps × timeout + 60 s` exists; older ones are crash leftovers); reuse by `input_hash` and the daily limit unchanged. `PUT /api/profile` is retired (410); `GET /api/profile` stays (history; the demo's recorded traces quote it). `GET /api/ai/matching-profile`: counts of what matching reads. Discovery's `experience_match` (experience fit) statuses: not_evaluated / running / current / stale / historical / failed (+ `stale_reasons`); listing never assesses; job details offer "Assess experience fit" (saved jobs, the posting's description, same service) on an explicit click. UI: AI matching shows "Your experience comes from My Profile" (no pasted-profile form), freshness notices, evidence sources, "Not shown in your profile" with a link to My Profile; discovery says "Preference fit" vs "Experience fit (AI)".
- **2D.8D — integrated check:** `tests/test_integrated_evidence_matching.py` runs the whole loop on one fictional profile (requirement → detailed entry → unchanged earlier draft → new draft and matching use it → earlier assessment stale → preference fit untouched → nothing approved/selected/submitted). Assessments set `created_at` explicitly (now() ties within one transaction made "latest" ambiguous). Migrations 0025/0026 were checked on a restored copy of the development database (data fingerprint identical; copy dropped).
- **2D.9 — automatic AI matching of discovered jobs** (audit: `docs/design/2D9-discovery-matching-audit.md`):
  - **Durable queue** (migration 0027):
    - `match_tasks`: one row per requested assessment of a posting *identity* (`coalesce(duplicate_of_id, id)`).
      Statuses queued/running/done/failed/cancelled; at most one queued and one running per identity (partial unique
      indexes; enqueue is `ON CONFLICT DO NOTHING`).
    - `matching_queue_state`: one row with the pause switch and the local model's outage backoff.
    - `job_matches` and `agent_runs` gain `discovered_job_id`; `job_matches.job_id` is nullable, with exactly one of
      the two set.
  - **`services/match_queue.py`:**
    - Eligible = visible in Job Discovery (active generation, a vacancy, not closed, first appearance of its
      identity), saved or not, whatever its preference fit.
    - Descriptions under 200 chars read as `insufficient`, with no model call.
    - `enqueue` queues only jobs with no current assessment and no waiting task: same My Profile fingerprint, same
      posting fingerprint (SQL sha256 of the fields the model sees), same `PROMPT_VERSION`, same configured model.
      Within one action, preference matches go first, then newest; across actions it's FIFO. At most
      `MATCHING_MAX_ENQUEUE` per action.
    - `run_next` claims under advisory lock 4_041_004:
      - it first recovers tasks past the lease (`matching.running_window`);
      - it refuses when paused, during an outage, at `AI_MAX_RUNS_PER_DAY`, when the endpoint isn't local
        (`is_local`: localhost, a Docker service name, private IPs), or at `MATCHING_CONCURRENCY` (default 1);
      - it then runs the same three phases as AI matching, with no transaction open during inference.
    - A worker that lost its lease stores nothing (run recorded as `superseded`).
    - Retries: model failures back off `MATCHING_RETRY_BASE_SECONDS`×2ⁿ up to `MATCHING_MAX_ATTEMPTS`. Unreachable
      model: no attempt used; the whole queue waits (5 min doubling, ≤1 h). Daily limit: requeued in 15 min, no
      attempt used.
  - **`MatchWorker`** (`services/worker.py`): threads in the API process. It processes queued work after a restart
    but never enqueues; `MATCHING_WORKER_ENABLED=false` in tests.
  - **Run discovery (manual)** queues the backlog when it starts and new jobs when the run finishes
    (`sync.finish_if_done`). Scheduled syncs, page loads and startup never queue AI work. Discovery never fails
    because of matching (`enqueue_quietly`; the reason goes in the run warnings).
  - **API `/api/matching/queue`:** GET (real counts), `/reassess` (Reassess with My Profile: missing/stale only; no
    job source contacted), `/jobs/{id}` (one job, priority 10), `/pause`, `/resume`, `/cancel` (queued only),
    `/retry-failed`.
  - **Classification** (`job-match-v4`, migration 0028): `FitAssessment` = classification
    (strong_match / good_match / stretch / unlikely / insufficient_information), recommendation,
    `strongest_evidence` (≤3 verbatim quotes), supported/partial/missing, uncertainties.
    - `tools.fit_problems` refuses a category the model's own lists contradict (e.g. strong with an essential
      requirement missing). It never chooses one.
    - `job_matches.classification` is set for v4; older rows keep `overall_match` (never converted; they read as
      stale). Exactly one of the two is set.
  - **Job Discovery:**
    - Run discovery and Reassess with My Profile sit side by side, with a progress line (polled every 5 s only while
      work is queued).
    - Cards show "Preference fit" and "Experience fit" with the stored reason.
    - `experience_fit` filter (classifications, not_evaluated, pending, stale, failed); sort `experience` (the latest
      result's class, then insufficient, then unassessed).
    - Details offer "Assess this job next".
    - `ExperienceMatch` adds queued/insufficient, `error_type`, `retry_at`. It now comes only from automatic
      (discovered) assessments; saved-job assessments from the AI Matching page show on that page.
  - **AI Matching:** an Automatic matching panel (model, availability, daily use, counts, failures by cause,
    pause/resume, cancel, retry failed), classified views with strongest evidence and profile revision, and
    `?match=<id>` links.
  - **Demo:** automatic matching isn't simulated.
  - **Tests** run with `AI_PROVIDER=""` unless they configure AI.
- **Relevance screening, Stage 1 — career-role eligibility** (branch `feature/discovery-role-eligibility`, migration 0029):
  - **What it answers:** is this posting an occupation you pursue? It's separate from preference fit
    (`filter_result`, unchanged); location, workplace, seniority and salary never affect it.
  - **Target occupations** are the existing preferences: `role_families` (none chosen = all), `title_keywords`
    (eligible) and `excluded_keywords` (excluded).
  - **`services/role_eligibility.classify(title, department, description, criteria)`** (`CLASSIFIER_VERSION`
    "roles-v1", deterministic, no AI) returns eligible / excluded / unclear, the role family and reasons:
    - **Role segment:** the first part of the title whose head word is an occupation. Leading labels ("Senior,",
      "Large Enterprise,") and department qualifiers (", Engineering") are skipped.
    - **Head noun:** engineering, management, non-technical or other, read past levels ("II", "Intern").
    - **Families:** role-family phrases are word-bounded, the most specific wins, and under a non-engineering head
      only descriptive phrases count.
    - **Order of decision:**
      1. excluded and title keywords;
      2. management (head noun, or director / VP / head of anywhere in the role segment);
      3. pre-sales engineering, then non-software engineering (decided by the role segment);
      4. a role family;
      5. non-technical occupations (the role segment; the qualifier only after a head word that names no
         occupation);
      6. hands-on software specialties (frontend, mobile, data, ML/AI, security, forward deployed…), which count
         under the Software engineering family;
      7. for anything else: the department (technical / non-technical), then the description (≥3 known
         technologies plus software wording). Customer-facing engineering titles are decided by department, or
         stay unclear.
    - No technology platform gets special treatment.
  - **Storage:** `discovered_jobs` columns `department` (the provider's own department/team field — Greenhouse
    `departments`, Lever `categories.department/team`, Ashby `department/team` — filled on the next sync),
    `role_eligibility` (CHECK, indexed), `role_family`, `role_reasons` (JSONB), `role_version`. NULL = not classified.
  - **When it's computed:** in `persist_jobs` (every sync, like `filter_result`), in `save_filters` (role
    preferences changed), and by `discovery.reclassify_roles` / `scripts/classify_roles.py` (dry run by default,
    `--apply`, idempotent; touches only the role columns).
  - **API:** returned on discovered-job reads. No UI and no change to AI matching yet.
  - **Unclear jobs** stay visible; nothing is deleted.
- **Discovery inbox simplification** (same branch):
  - **Excluded occupations:** Job Discovery hides them by default (`occupations=relevant`; eligible, unclear and
    unclassified jobs stay). The filter is applied in `discovery._conditions`, so it's before paging and identical in
    the summary, which adds `excluded_occupations`. `occupations=excluded|all` shows them.
  - **No automatic AI matching from discovery:** the 2D.9C `enqueue_quietly` calls in `api/discovery.start_run` and
    `sync.finish_if_done` are removed. Reassess, "Assess" on AI Matching and the queue itself are unchanged, but
    Discovery no longer shows them.
  - **A re-posted job keeps your decision:** a new posting flagged as a duplicate of a saved, ignored or "later" job
    takes that review status (`discovery._inherit_review`, logged with `via: duplicate`). Existing rows already keep
    theirs on every sync.
  - **UI (`DiscoveryPage.tsx`):**
    - Save (primary) and Ignore (= the existing `skipped` status; recover with Review → Ignored → Restore); Review
      later stays as a secondary action.
    - Common filters visible: search, review, role family, location, work arrangement, occupations, sort. The rest sit
      under "More filters".
    - A "Career role" line in details; no experience-fit display, queue progress or AI controls.
    - "Experience required" shows up to 3 whole sentences, with Show more for the rest: `experience_requirements`
      (`job_insights.experience_requirements`, up to 8, in the employer's words). Order: years under requirements,
      years elsewhere, required items naming a technology, years under "preferred". `experience_required` (short
      phrases) is unchanged for the Preparation page.
- **Résumé workflow simplification — Generate → Review/Edit → Download → Apply:**
  - **Checks are advisory.** `document_drafts.approve` no longer refuses over findings or needs an acknowledgement
    (the report is recorded; `warnings_acknowledged` = any findings). The draft view re-runs the deterministic checks
    on read, so checker fixes reach existing drafts; the stored report stays as saved.
  - **Download from the draft:**
    - `POST …/document-drafts/{id}/download {version, format}` = `resume_documents.download`: an automatic approval
      of that saved revision, then `create_from_approval`. Both are idempotent; storage, quota and provenance are as
      before; nothing is selected.
    - `GET …/{id}/preview` renders the saved revision in memory (inline PDF, `X-Resume-Pages`). It's byte-identical
      to the downloaded PDF.
    - The UI has Preview PDF / Download PDF / Download DOCX at the top of a ready draft (disabled while edits are
      unsaved), and shows the page count from the preview.
    - Removed from the UI: the Approval panel, "Create PDF/DOCX" and Estimate pages. The approve/render APIs remain.
  - **Collapsed by default:** Checks ("to review", advisory) and "Not on the resume · Requirements to Verify".
    Per-line evidence was already collapsed.
  - **OpenShift false positive:**
    - "OpenShift" (aliases "Red Hat OpenShift", "OpenShift Container Platform") was missing from the shared vocabulary,
      so the applicant's own "OpenShift" in a job description was never recognized. It's now added.
    - The v5/v6 skill check also accepts any skill name (3+ characters) written as a whole word in a record's facts
      (`resume_draft_v5._written_in_facts`).
  - **`resume-draft-v6` is the generation default:**
    - Same schema, checks, assembly and renderer as v5 (`resume_draft_v5.FAMILY`); only the instructions differ
      (`SYSTEM_PROMPT_V6`, built from v5's with every hard limit kept).
    - One page (about 340–380 words, calibrated on renderer v2): 2-sentence summary; current job 2–3 bullets; a major earlier employer 4–7
      bullets across relevant client groups; at most 2 relevant projects with 2–3 bullets each; 12–18 skills.
    - Tailor by selection and ordering and keep strong wording and metrics; the posting's terms only where the facts
      support them; no generic phrases or keyword stuffing.
    - One deterministic years figure: `professional_years(evidence)` = `requirements.dated_months` // 12, sent as
      `professional_experience_years_at_least`. The summary check accepts "N years" for it (`_check_summary`
      `extra_sources`).
    - v5 drafts keep their own prompt and messages.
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

**Career assistant, Stage 1 — professional knowledge foundation** (branch `feature/professional-knowledge`, migration
0030; Stages 2-4 = application conversations, hybrid conversational memory, conversational résumé revision: not started):
- **Statements are the source.** `profile_statements`: one row per accomplishment/context line of a job or project, or
  something learned (`kind` learning; education or no owner = general familiarity). Stable id, `position`, `status`
  active/superseded/retracted, `supersedes_id`, `source` (profile / resume_import / detailed_experience / conversation)
  + `source_detail` JSONB (e.g. entry id, part, requirement), explicit `technologies`. `profile_contexts`: a job's
  client/context groups (statements point to them; one position sequence with the job's statements; inactive = removed).
- **`description` is a view.** The columns are dropped; `ApplicantExperience/Project.description` (`models._Described`)
  renders active items (accomplishments as "- " bullets) and an assigned text becomes statement changes at flush
  (`before_flush` → `profile_statements.sync`: difflib in order; equal lines keep their statement, a similar replaced
  line (ratio ≥ 0.6) supersedes, others retract/create; headings matched by name). So My Profile's editor, the resume
  import (`session.info["statement_source"]`), tests and fixtures work unchanged. Description limit now 100,000.
- **Changes one at a time** (`profile_statements.add / supersede / retract / restore`; callers commit; profile lock):
  `add` puts a grouped statement at the end of its group and an ungrouped one before the first group; `restore` undoes
  a retraction or a whole correction chain. "Add my experience" keeps writing the entry (the text as written) and adds
  its sentences as `detailed_experience` statements. `GET /api/applicant-profile/statements[?history=true]` (owner,
  group, derived `skills` = explicit + named in the text). No UI for history yet.
- **Evidence:** `current_evidence` = snapshot identity fields + `evidence_items` (`build_evidence(..., items=)`): the same
  fact ids/kinds/texts/groups as parsing the rendered text, with `source` "statement:<id>" / "context:<id>". Learning
  and education statements are stored but not resume or matching evidence yet. Stored drafts, approvals, documents and
  application snapshots are unchanged. Migration 0030 parses descriptions with the same rules (the first migration that
  imports app code: `parse`, `split_statements`, `render_items`), adds entry statements at the end of their group
  (exact duplicates skipped), and was checked on a restored copy and live: evidence and matching fingerprint identical,
  downgrade/upgrade round trip identical.

**Career assistant, Stage 2 — application conversations** (migration 0031; Stage 3 memory and Stage 4 résumé revision
not started):
- `conversations` (one per application, unique partial index, CASCADE with the application; `application_id` NULL is
  reserved for general career conversations) and `conversation_messages` (role user/assistant, content, `created_at` set
  by the app; assistant turns record `model_id`, `prompt_version`, `run_id` → agent_runs SET NULL).
- `services/conversations.reply`: saves the applicant's message (conversation row locked), builds the prompt, commits,
  then one `ai_usage.metered_completion` (kind `assistant_chat`, allowlisted model, cost cap, monthly budget, ledger; no
  transaction open), then stores the reply only if that message is still the latest (else another reply answered it).
  A failed reply keeps the message; `content` omitted = answer the latest unanswered message (retry).
- `agent/assistant_chat.py` (`assistant-chat-v1`): advocate/coach instructions (not a screening system; never invent
  experience; job posting untrusted; new experience stays in the conversation: suggest My Profile; can't edit the
  resume or profile; plain text). System message = instructions + context JSON rebuilt every reply: job posting (≤30k
  chars), original résumé (`resume_baseline`, redacted), My Profile (employment with rendered accomplishments, projects
  with links, education, skills, other active statements without a job/project); no contact details or answers. History:
  latest turns within 60k chars, starting with the applicant, consecutive same-role turns merged.
- API `GET /api/applications/{id}/conversation`, `POST …/conversation/messages {model, content?}` (synchronous; 404 /
  409 nothing to answer / 422 refused before any call / 503 prices / 502 call failed, message kept). Reuses the drafts'
  `get_generation_provider` / `get_price_catalog` overrides.
- UI `pages/ApplicationAssistant.tsx` on the Preparation page (above Resume draft): chat log, Enter to send, thinking
  state, errors with Try again (saved message) or the text given back (not saved), model picker when several, cloud
  confirm once per visit with the privacy disclosure. Demo: no assistant. Nothing changes My Profile, drafts or documents.

**Career assistant, Stages 3-4 — AI résumé assistant** (migration 0032):
- **Background preparation:** `resume_preparations` (one row per application; no row = not started; statuses
  queued / preparing / needs_attention / ready / failed, separate from the application's status; `task` prepare /
  generate / revise; `draft_id` = the current résumé). `services/resume_preparation`: `request` (never duplicates queued
  or running work), `ResumeWorker` threads in the API process (`RESUME_WORKER_ENABLED`, `RESUME_CONCURRENCY` default 2;
  `RESUME_WAKE` starts them at once) claim with SKIP LOCKED; rows of a gone process or past `LEASE` (20 min) are queued
  again, failed after `MAX_ATTEMPTS` (3); a worker that lost its claim stores nothing. Model = the request's, else
  `GENERATION_DEFAULT_MODEL`, else the first allowlisted. Every call is `metered_completion`.
- **Prepare** asks at most two questions once (`agent/resume_questions.py`, `resume-questions-v1`, v7's context + the
  conversation; usually none), posted as an assistant note (`conversations.post_assistant`, prompt_version
  `resume-preparation-v1`) with status needs_attention; else it generates with `document_drafts.start/run` (v7). An answer
  in the chat, "write it now" or Skip (`task: generate`) continues; missing qualifications never block.
- **Chat replies are structured** (`assistant-chat-v2`: `reply`, `remember`, `resume_change`, `write_resume_now`; the
  context adds statement refs X/P/E/S, `current_resume` (`resume_revision.readable`) and the preparation status).
  Replies are stored only if no chat reply already answered that message (worker notes don't count). After commit, a
  change request queues `revise`; "write now" or an answer to the questions queues `generate`.
- **Memory** (`services/conversation_memory.py`, `profile_proposals`): `assess` drops facts whose numbers or ≥30% of
  content words aren't in the applicant's message, and exact/near (≥0.9) duplicates; auto-saves clear additions;
  corrections, conflicts (similar statement, other numbers), uncertain wording, unknown record/client group wait for
  confirmation. Saved = `profile_statements` source `conversation` (`source_detail`: conversation/message/application
  ids, `nature` experience/project/familiarity/learning, `quote`); familiarity/learning = kind `learning` (general or
  education). Confirm / dismiss / undo (`POST …/conversation/learned/{id}/{action}`; undo retracts, or restores the
  corrected statement). Statements outlive the conversation and application.
  **Projects (migration 0033, `assistant-chat-v3`):** the reply also lists `projects` the applicant described (key N..,
  name, ref, role, dates, links, technologies); facts may use the key as `about`, and carry `technologies`.
  `assess_project`: dropped unless ≥60% of the name's words are in the applicant's messages; matched by ref, repository
  link or name (ratio ≥0.85), else a new project with a planned id; links, years and technologies kept only if the
  applicant wrote them. A `project` proposal creates the project (or adds empty links/dates and new technologies to an
  existing one, `before` kept for undo). A personal-project fact without a project goes to the message's single
  project, else the one the message names, else the one mentioned last in the conversation; otherwise
  `needs_record`. Facts of a waiting project wait too. `POST …/learned/messages/{message_id} {action, project_id? |
  new_project?}` confirms (one project choice for the whole message), dismisses or undoes a message's group (a new
  project is deleted if nothing else was added to it). Earlier pending details with no owner read as `needs_record`.
  UI: one "✓ Saved to My Profile: new project “X” · N details · technologies" line (Details, Undo) and one pending
  card per message (project picker incl. "New project…", Save / Not now). The reply never claims something was saved.
- **Revisions:** `resume-revise-v1` (v5 family, baseline version, render-v3): v7's prompt + current résumé + request +
  recent conversation, written against the current My Profile; `resume_revision.remap` carries citations onto the new
  evidence (statement source, else record + text). New draft with `document_drafts.revision_of` / `instruction`.
  `POST …/resume-preparation/restore {draft_id}` makes an earlier ready draft current (nothing deleted).
- **API:** `GET /api/resume-preparations`, `GET|POST /api/applications/{id}/resume-preparation {task, model?}` (202),
  `…/restore`; the conversation response adds `learned` and `preparation`.
- **UI:** Applications → Preparing: per-row Prepare résumé / Queued / Preparing / ! Needs your attention / Résumé ready
  (links to `/applications/drafts/{id}#workspace`) / Failed + Retry, Prepare all, polls every 5 s while work runs; one
  cloud confirmation per browser session (`pages/resumePreparation.ts`). Preparation page: `ResumeWorkspace` (chat
  full width, PDF preview full width below at one page's aspect ratio, viewer hints `#navpanes=0&view=FitH&zoom=page-width`,
  Open full screen; downloads, page count and revision history with Restore above the preview; preview follows the current
  revision; manual editing stays in Resume draft below). Learned items under the applicant's message (Undo / Save / Not
  now). Demo: no preparation.

**Résumé evidence review (no migration):** vocabulary aliases Selenium WebDriver/WebDriver -> Selenium, Cucumber BDD ->
Cucumber, RestAssured -> REST Assured, Java 8/11/17/21 -> Java; new TestNG, Maven, Allure (Cucumber/Allure/Maven
ambiguous: exact case in running text). v5-family checks read a bullet against its whole context: a project's facts and
its own technology list, or all facts of the cited client/context group of a job (a job's technology list alone and
other groups/projects still don't count); skills may come from any record's technology list. Lines and skills the
applicant wrote (text not in the draft's generated output) get no claim checks (`resume_draft_v5.user_authored`,
`resume_versions.review`; structural findings stay), applied on read, edit and approval. `POST
…/document-drafts/{id}/remember {ref, text, facts}` saves such a line to My Profile (source `profile`, `source_detail.via`
`resume_edit`) in the cited fact's client group (201; 200 if already there); UI "Remember in My Profile" on the
applicant's own saved lines. Memory: uncertainty is judged on the fact's own sentences (`conversation_memory.unsure`);
the chat prompt asks for facts stated inside corrections and change requests too.

**Mark as applied (no backend change):** `pages/MarkApplied.tsx` on Preparing drafts in Saved Jobs and on the
Preparation page: an inline confirmation (`role="dialog"`) with the application date (today by default; not in the
future) calls the existing confirmed submission `POST /api/applications {job_id, submission_confirmed: true,
applied_date}`, which turns the draft row into the Applied record (same id; résumé drafts, conversation, preparation,
documents kept and read-only; a second submission is 409). No résumé or AI step is required.

**Résumé quality, Stage A — revisions, source hierarchy, v8 prompt, preferences** (migration 0034):
- **Requests are durable and ordered:** `resume_preparations.requests` (JSONB list of `{verbatim, instruction,
  checklist, message_id, at}`); `request()` always appends; a claim snapshots them; `_finish(consumed=True)` removes
  only the claimed ones after a successful revision, and requests that arrived meanwhile queue the next `revise`
  (`RESUME_WAKE`). Failures and restarts keep them; Retry revises the current résumé with them (`pending_requests`).
- **Prompts:** `resume-draft-v8` (default) and `resume-revise-v2` (`SYSTEM_PROMPT_V8` + revision rules), v5 family,
  render-v3. Sources by authority: the applicant's verbatim requests (over the chat's checklist) > applicant_evidence
  (My Profile) > original_resume (supplementary); earlier AI résumés are never evidence (`current_resume` is only what
  to revise). `withdrawn_statements` (`profile_statements.withdrawn_texts`: superseded/retracted texts no active
  statement repeats) must never be stated (`withdrawn_fact` warning). `standing_preferences` = My Profile's
  `resume_preferences` (`GET|PUT /api/applicant-profile/resume-preferences`, ≤4,000 chars). Bullet length is a
  guideline; v8 orders a job's client groups by the model's bullets. Frozen with the draft: `ResumeEvidence.preferences`,
  `withdrawn`, `stated` (verbatim requests count as support in the checks).
- **Revisions:** `current` = `resume_revision.remap(..., successors, authored, mark=True)` (corrected statements map to
  their successor, withdrawn ones lose the citation; lines the applicant wrote in this or an earlier revision are
  `written_by_applicant` and kept verbatim; `document_drafts.earlier_authored`). Chat `assistant-chat-v4` returns
  `resume_change {instruction, checklist[action add|remove|replace|edit, where, old, new]}`.
  `agent/revision_check.verify` checks each item on the new résumé (applied / not_applied / unverified; edits and
  whole-résumé items are unverified); one corrected attempt (`not_yet_applied`) when an item was missed; the result is
  stored in `document_drafts.verification {requests, unrelated_kept, retried}` and shown in the workspace.
- **Reliability (migration 0035):** `agent_runs.diagnostics` (JSONB) on every metered call: finish/native finish
  reason, completion vs `reasoning_tokens`, answer length, served_by, and for a failure the safe cause (Pydantic field
  paths, error types, numeric limits, or the JSON error position; never content). `GENERATION_REASONING_EFFORT`
  (none/minimal/low/medium/high) sends OpenRouter `reasoning.effort` instead of the half-output token cap, which the
  Google-hosted Haiku endpoint ignored (reasoning used all 12,000 tokens = truncated). v5-family `gaps` are clipped to
  10 (and their text to its limits) instead of failing the résumé. `_write` retries a `truncated`/`invalid_response`
  attempt once (new draft; the failed one stays). A failed run never replaces the current résumé; the workspace says
  so and that the requests are kept.
- `backend/scripts/resume_regression.py`: real-model regression/comparison on a restored `careerops_regress*` copy only
  (advisory lock: one instance; refuses while work is queued; resets each case's preparation and later messages so
  models get identical inputs; one JSON line per case, flushed; hard exit). Case files name real applications: keep
  them outside the repository.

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

**Résumé assistant reliability, context and attribution (no migration):**
- **Draft layout comes from the server:** `GET …/document-drafts/{id}` adds `layout` ("sections" = any `resume_draft_v5.FAMILY`
  version, "text" = v2-v4) and `groups_follow_bullets` (`V8_VERSIONS`). The frontend keeps no prompt-version lists
  (`isV5` reads `layout`, else the content's shape); before this, v8/v9/revise-v2/v3 drafts fell into the v4 view and
  crashed the page. `components/ErrorBoundary.tsx` wraps every page (Layout) and the draft view: a render error shows a
  contained message with Try again, never a blank app.
- **Attribution** (`conversation_memory.assess`): a denial (`DENIAL`: "did not", "no … experience", "haven't"…) is never
  saved; as a correction it takes the old statement back (`payload.retract`; undo restores it). A fact labelled job
  experience whose own words say "personal/side project" is project work. The group confirm also takes
  `experience_id` (one of My Profile's jobs; at most one of experience_id / project_id / new_project), so a detail
  without an owner can always be saved; the UI offers one "Where does this belong?" selector (Jobs, Projects, New
  project…). `GET …/conversation` adds `jobs` and each learned item's `payload.where` ("Employer — Title · Client: X" /
  project); the saved line is grouped by place.
- **This résumé only:** confirm with `scope: "application"` = true but not saved to My Profile (proposal `dismissed` +
  `payload.application_only`; refused for new projects and corrections). `profile_evidence.current_evidence(session,
  application_id)` (generation, revision, questions; never matching) appends them to their job/project as facts
  (`Item.origin` "conversation" → source `conversation:<proposal id>`, under the job's client group), frozen with the
  draft; exact duplicates of My Profile skipped. Undo ("Stop using") → `undone`. Not now = not used anywhere.
- **Revisions:** a request whose checklist was found `not_applied` stays in Pending changes (`unapplied: true`, never
  re-queued by itself); the page-fitting attempt is kept only if every change applied before is still applied (per
  change, not a count).
- **Manual editing:** "Replace summary" (`ResumeDraftV5.replaceSummary`): one paragraph replaces every old sentence (≤3
  sentences of ≤300 chars), each citing the old summary's facts; the applicant's wording gets no claim checks.
- Tests: `test_experience_attribution.py` (Scenarios A, B, F, this-résumé-only), version/boundary tests in
  `resumeDraftsV5.test.tsx`; conftest clears the developer's task-model/effort variables.

**Frontend simplification and workflow consolidation** (branch `feature/frontend-simplification`, no migration):
- **Workflow:** Discover jobs → Save → Saved jobs "Prepare application" → Preparation workspace (Prepare résumé →
  consultation → review / ask for changes / edit → Download PDF or DOCX → Open employer application) → Mark as applied.
- **Navigation** (`components/Layout.tsx`):
  - Job Search: Dashboard, Discover jobs, Saved jobs, Applications.
  - Career Resources: Documents, My profile.
  - `/matching` and `/companies` routes and deep links stay. Company Directory is now "Manage sources", linked from
    Discover jobs; Discover jobs stays highlighted while it's open.
- **Legacy AI matching is opt-in:**
  - `MATCHING_WORKER_ENABLED` defaults to false (config, compose, `.env.example`). Nothing else in the workflow
    depends on matching.
  - Ollama is only used by matching (`GENERATION_MODELS` are OpenRouter), so it runs only with
    `docker compose --profile local-ai up -d`. A container already started keeps running (`restart: unless-stopped`)
    until `docker compose stop ollama`.
  - To use legacy matching: set `AI_PROVIDER`/`AI_MODEL`/`AI_BASE_URL`, start Ollama with the profile, set
    `MATCHING_WORKER_ENABLED=true` for queued work, and open `/matching`.
  - Tables, history and the API are unchanged; cancelled match tasks are never re-queued.
- **Discover jobs:**
  - The default view is your explicit preferences: `filter_result` match + unknown. The API takes repeatable
    `filter_result`; the page URL uses `filter_result=all` or a comma list, and an older single value still works.
  - "All jobs" is one click; links with `company=` default to all of that employer's jobs.
  - Compact cards: no coloured borders, and "Outside preferences" is neutral. Role classification, source, timestamps,
    duplicates and filter reasons sit under Details.
  - Run status and provider errors live in "Sources and coverage"; a failed or partial latest run shows one
    dismissible line.
- **Manage sources:** `GET /api/companies?sort=useful` (watchlist, then verified ATS, then job count, then name) is the
  page default; the API default stays `name`.
- **Saved jobs:**
  - Shows "Not started" by default (`?show=preparing|submitted|all`).
  - Prepare application (primary), Mark as applied (direct; works without a draft, same confirmed submission), and a
    quiet Remove. Record application stays on Applications.
- **Applications:**
  - Preparing / Submitted views (`?view=submitted`).
  - Preparing rows: résumé state, started date, Continue, Mark as applied, Delete draft.
  - Submitted rows: Open workspace (read-only) and Edit.
- **Delete draft** (`pages/DeleteDraft.tsx`, existing `DELETE /api/applications/{id}?documents=keep|delete`):
  - Preparing only, with an explicit confirmation of what goes and what stays.
  - Documents are kept by default when the application owns any.
  - The saved job and everything in My Profile stay.
- **Preparation workspace** (`pages/ResumeWorkspace.tsx`), the only generation and revision path in the UI:
  - Action bar: Open employer application/posting next to Mark as applied; Delete draft at the end.
  - Tabs (`?tab=edit|history`; `?tab=assistant` = the Résumé tab; panels stay mounted and hidden, so polling and
    unsaved edits survive):
    - Résumé: status, consultation, pending changes, the Career assistant conversation (collapsible, open by default),
      then the preview header (revision, page check, Download PDF/DOCX of the current revision (preparing; disabled
      while edits are unsaved), Open PDF, Refresh) and the preview. The preview draws the server's PDF bytes page by
      page with pdf.js (`components/PdfPages.tsx`, `pdfjs-dist`, lazy chunk) as white sheets (max 60rem wide); if
      pdf.js can't run it falls back to the browser's viewer in an iframe.
    - Edit résumé: `ResumeDraftSection`, always the current revision, says "Editing Revision N"; no Generate, model
      picker, draft picker, discard or duplicate downloads.
    - Revision history, with Restore.
  - Layout: `main` is centred up to 1640px; Discover jobs shows two card columns from 1700px, the Dashboard puts
    follow-ups beside next steps from 1500px.
  - Job details are collapsed; Application documents are collapsed (open once submitted).
  - The Applicant profile card is gone.
  - Legacy draft endpoints (`POST …/document-drafts`, approve/render, discard) remain in the API; nothing in the UI
    calls them.
- **Dashboard:** next steps from existing endpoints (overdue follow-ups, consultation questions, pending changes,
  résumés ready, learned details waiting, saved jobs not started, new preference matches), compact totals (preparing
  is never counted as submitted), and upcoming follow-ups.
- **My Profile:**
  - Section order: Professional experience, Personal projects, Technical skills, Education and qualifications, Other
    knowledge, Contact information + links, Common application questions, Résumé preferences, completeness.
  - Statements: `GET /api/applicant-profile/statements[?history=true]`; new `POST …/statements/{id}/correct {text}`
    (supersede; source `profile`, `source_detail.via` `my_profile`), `…/retract` and `…/restore` (404 unknown, 409
    not allowed).
  - Each job and project lists its statements by client group, with source, Edit (correction), Remove (retract) and
    History/Restore. Nothing is deleted permanently.
  - "Waiting for your decision" (`GET /api/learned/pending`: pending proposals across applications, grouped by
    message) reuses the conversation's PendingCard and group endpoint, and never blocks generation.
  - Skills are chips by category behind "Edit technical skills". Category names that differ only by case or "&"/"and"
    display together; the data is unchanged.
  - The privacy note says relevant profile knowledge goes to the configured AI provider when AI help is requested.
- **Documents:** a master résumé / cover letter summary, the master row highlighted, and a note that application
  résumés live with their application.
- Tests: `backend/tests/test_frontend_simplification.py`, `frontend/src/test/simplification.test.tsx`.

**Résumé workflow foundations, Phase 1A** (branch `feature/resume-workflow-foundations`, no migration):
- **No cloud AI confirmations:** configuring a cloud model and its key on the server is the authorization. The
  `window.confirm` before Career assistant messages and the per-session one before résumé work
  (`pages/resumePreparation.ts`, sessionStorage `careerops-resume-cloud-confirmed`) are removed; nothing replaces them.
  Spending caps, budgets, reservation/settlement, privacy routing and the server-side key are unchanged; destructive
  actions keep their confirmations.
- **Revision baseline = the résumé the workspace shows:** `resume_preparation.adopt_current` (called by `request()` unless a
  worker is running) makes `current_draft()` (the preparation's ready draft, else the newest ready draft) the
  preparation's `draft_id` when it names none that is still ready, so applications whose drafts predate preparations
  revise that résumé (`resume-revise-v3`, `revision_of` set) instead of generating a new one. A valid current draft (a
  restored revision) is never replaced; only v5-family drafts are adopted (v2-v4 text drafts and failed or other
  applications' drafts never are: the next step is an initial generation). A change recorded on such an application
  reads as ready with pending changes (task revise), not "ready to generate". No new model calls, retries or workers.
- **Standing constraint for later phases:** every AI operation has a finite, backend-enforced budget (generation,
  review, correction and provider retries all count; restarts never reset it); the model never decides how many calls
  are made; limits reached = stop and keep the best valid résumé.
- Tests: `backend/tests/test_resume_workflow_foundations.py`, "Cloud AI actions never ask for confirmation" in
  `frontend/src/test/assistant.test.tsx`.

**Résumé workflow foundations, Phase 1B — one authoritative résumé and honest revision reporting** (no migration):
- **The workspace's draft is the only résumé** (`current_draft`: the preparation's ready draft, else the newest ready
  one): preview, downloads, verification and completion notes all use it; a failed revision never replaces it.
- **Chat (`assistant-chat-v6`):** discusses and suggests (single bullets/wording allowed); never writes a complete résumé
  or claims a change. `assistant_chat.guard` (deterministic) cuts a complete résumé (3+ section headings on their own
  lines) and drops sentences claiming a change was made (unless future/pending wording); an all-claim reply becomes
  `NO_CLAIM`. Checklist items gain action `heading` and `optional` (all properties required in the strict schema;
  stored items without `optional` read as required). The API appends the request's real status to the reply
  (`resume_preparation.chat_status`: recorded in Pending changes / writing now / waiting behind a running revision /
  not recorded + reason). A change made only of heading items is never recorded (no writer call).
- **Verification (`revision_check.verify(resume, items)`):** statuses applied / partial / not_applied /
  unverified / unsupported (+ `optional`). Evidence comes from the named part; with none, the body without the
  Technical skills list (found only in skills = unverified); removals still check everything. Only explicit additions,
  removals and exact replacements are checked; an `edit` (rewording, depth, consolidation, positioning, quality) is
  always unverified, whatever words or technologies appear (an explicit term to include is an `add`). `heading` items and short
  employment-type labels ("contract", "full-time") are unsupported (template limitation; Phase 2). Conditional wording
  ("if space permits"…) or `optional` = optional.
- **Only required `not_applied` changes** are corrected (once, within `MAX_WRITER_CALLS`) and kept in Pending changes
  (`resume_preparation.missing`); optional, unsupported and unverified ones never are.
- **Completion note** (`resume_preparation.report`, from the stored verification only): "ready" line, then only the
  non-empty groups: Confirmed / Partly found / Couldn't be verified / Not applied (kept pending) / Not changed
  (template) / Optional not included. UI `ChangeChecks` lists the same groups; ✓ only when everything is confirmed.
- No new model calls, retries, workers or loops. Tests: `backend/tests/test_revision_reporting.py`, ChangeChecks tests in
  `frontend/src/test/assistant.test.tsx`.

**Résumé template, Phase 2 — resume-render-v4 (active for new drafts)** (no migration; API image adds
`fonts-crosextra-carlito`):
- `services/resume_render_v4.py` (`RENDERER_VERSION` "resume-render-v4"): one design, `DESIGN` (modern technical:
  Carlito / DOCX Calibri, body 10.5/12.5 pt, name 20 pt, navy section headings 11 pt with 6 pt before and a rule,
  margins 0.6" sides / 0.5" top-bottom); `render(fmt, resume, contact)`.
- **Activation by version:** new drafts record `resume-draft-v10` and revisions `resume-revise-v4` (v9 / revise-v3's
  prompts, context, schema and checks exactly; `resume_draft_v5.RENDER_V4_VERSIONS`), which `renderer_for` renders
  with v4. Every earlier draft keeps its renderer (v7-v9 / revise-v1..v3: v3; v5/v6: v2; v2-v4: v1), so restored
  revisions, previews and stored documents never change; a revision of an older draft is a new v4 draft.
- **PDF is authoritative:** preview, downloads, page count and `measure()` use the rendered PDF (preview bytes =
  downloaded PDF). DOCX is a secondary export with the same content; Word pagination parity is not a goal.
- Projects: name, then repository / other URLs as written ("github.com/owner/repo") and "Live demo", all clickable, on
  the heading line when they fit (`links_inline`, measured), else on their own line; recorded dates on the right (a
  same-month range reads once); no project role.
- Structured headings (deterministic): `job_heading` = "Employer — Title (Contract)": designation from My Profile's
  `employment_type` (contract / contract-to-hire / freelance / part-time / temporary / internship only; never inferred;
  not repeated when the title says it); `display_title` turns a promotion arrow into " to ". Stored titles unchanged.
  `RecordEvidence.employment_type` / `ResumeSectionV5.employment_type`: frozen with new drafts (optional JSON key;
  older evidence reads None; not sent to the writer).
- Heading requests: `revision_check.verify(resume, items, headings)` marks a heading item applied only when the job's
  heading as the draft's own renderer draws it (`resume_preparation.headings_of`) shows it; else unsupported. In the
  chat, a heading-only request is never recorded; `resume_preparation.heading_status` reports "already shows" from the
  rendered heading, or the unsupported message. No writer call either way; My Profile is never changed.
- Layout: link labels shorten only as needed to keep the contact line on one line (`contact_line`, measured);
  `skill_lines` packs short categories onto one line; `bullet_indent` aligns wrapped bullet lines with the first
  (ReportLab's 0.6 x bullet-size gap); one level of KeepTogether (nesting broke pages early).
- **Phase 5 integration point:** `resume_render_v4.measure()` -> `Measure(pages, content_width, content_height,
  last_page_used, remaining, overflow)` from one deterministic render (ReportLab `afterFlowable` positions). Measured
  layout decisions belong where `resume_preparation.process` calls `_pages` (`resume_documents.estimate_pages`), within
  the existing writer budget.
- Tests: `backend/tests/test_resume_render_v4.py`. Review samples are local only (never committed).

**Phase 3 — applicant knowledge and nonblocking preparation** (no migration):
- **No question step:** Prepare / Prepare all queue the writer at once (`resume_preparation.process`; `ask` and
  `agent/resume_questions.py` removed: one model call fewer per first résumé). Nothing new is put in `needs_attention`;
  rows the old consultation left there read as `ready_to_generate` (`read`, the chat context; the API's status type no
  longer lists needs_attention) and the stored row isn't changed. The consultation UI (Consulting / Skip, question
  dots, "Questions to answer") is removed. With no employment or project descriptions at all, the step fails with the
  existing "Add … to My Profile first" message before any model call.
- **Chat `assistant-chat-v7`:** no consultation and no `ready_to_generate` output (`mark_ready_to_generate` removed); a
  résumé is never made to wait for answers; at most two optional experience questions, never about motivation or fit;
  headings described as the v4 template draws them; context adds `withdrawn_statements` (≤50); new output
  `withdraw: [{statement: "S.."}]` for statements the applicant says are no longer true, with nothing replacing them.
- **Memory (`conversation_memory`):** wording and numbers are compared after `_canon` (number words zero–twenty →
  digits, "1,200" → "1200", hyphens → spaces) and crude stems, so "two"/"2" no longer drops a fact; numbers or words the
  applicant didn't write are still dropped. A correction may also reuse the corrected statement's own unchanged words
  and numbers (a partial correction keeps the rest). A near-identical statement with different numbers is a conflict
  (pending), never a duplicate; the statement a correction replaces isn't its duplicate.
- **Corrections and withdrawals change My Profile without asking only when `unambiguous`:** the message says it isn't
  true (`TRUTH`: wrong, outdated, no longer, was removed, "correction", ", not 30%"…), isn't about this résumé / job
  (`SCOPE`: "this résumé", "this role", "not relevant", "inappropriate"…), names the statement (≥50% of its words,
  `NAMED`), no other statement matches as well (≥50%, or every word it matched), and it names no other
  job/project/client (names matched as whole words; naming the right one resolves two similar statements). A withdrawal
  also waits when the message gives a replacement (`REPLACES`: "it was GitLab CI", ", not", "instead", "the Jenkins part
  is right"). A withdrawal without any `TRUTH` wording, or "not right for this job", is dropped (a résumé change, not a
  fact). Everything else waits for confirmation. A withdrawal is a `correct` proposal with `retract` (Undo = restore),
  so history stays and the text joins `withdrawn_texts`. Saving never queues work.
- Tests: `backend/tests/test_applicant_knowledge.py` (16: wording, the seven correction-safety cases, end to end);
  consultation tests rewritten (`test_resume_assistant.py`, `test_resume_consultation.py`, `assistant.test.tsx`).

**Phase 4 — interview-first résumé generation** (no migration):
- **New defaults:** `resume-draft-v11` (`resume_versions.PROMPT_VERSION`) and `resume-revise-v5`
  (`resume_versions.REVISE_PROMPT_VERSION`, used by `resume_preparation`); `resume_draft_v5.INTERVIEW_VERSIONS`, in the
  v5 family, v8-style context, baseline and `RENDER_V4_VERSIONS` (render-v4). Earlier drafts keep their own prompt,
  schema and renderer.
- **Prompt (`SYSTEM_PROMPT_V11`):** writer + recruiter + skeptical hiring manager. v9's sources, output format and hard
  limits are kept verbatim (`_SOURCES`, `_OUTPUT`, `_LIMITS`); the rest is new:
  - analyze the posting (priorities, required vs preferred, the company's stack vs required experience, seniority,
    screening risks); gaps never block;
  - weigh the evidence and decide a truthful positioning (no relabelling with the target title);
  - tailoring is selection and ordering: keep complex, quantified, reliability, security, testing, deployment or
    leadership work even off-keyword; never swap a quantified accomplishment for a keyword duty;
  - projects are described by their engineering;
  - no standalone generic duties; consolidate same-group facts; real technology named (Salesforce stays Salesforce);
  - summary years attach to broad experience only.
  - No word or bullet quotas: the measured page capacity of render-v4 (`PAGE_CAPACITY_V11`, roughly 400-450 words with
    two or three jobs and a project) is given as capacity, not a target.
  - A critical recruiter / hiring-manager review happens inside the same answer.
  - Revise-v5 adds: no rewriting of unrelated parts, a request about one part never removes unrelated strong
    accomplishments, consolidate before cutting, never bring back removed content, explicit requests and facts win;
    fit_to_page consolidates first.
- **`hiring_analysis`** (optional field of `ResumeDraftOutputV5`, sent and required only for INTERVIEW_VERSIONS:
  `response_format(prompt_version)`): `priorities` (≤8: need, kind required/preferred/context, match
  direct/transferable/project_only/not_shown, fact ids), `positioning`, `decisions` (≤6), `risks` (≤4); clipped, never
  refused. Stored in the draft's `generated` / `content` JSONB (no migration); omitted from earlier versions' stored JSON
  (serializer); never rendered, checked, or sent back to the writer (`remap` drops it). Not shown in the UI.
- **Check `specialty_years`** (blocking label; checks are advisory): a summary years figure attached to a technology
  (vocabulary) or specialty (`SPECIALTIES`: frontend, backend, full-stack, mobile, DevOps, ML, SRE, cloud,
  microservices…) that not every dated job shows (title or facts). Clause = "<role> with N years" and "N years of …"
  up to a comma / "and" / "including" / "complemented"… Applies to every v5-family draft on read.
- Same single writer call: no new calls, retries, workers or limits; output/reasoning settings unchanged. The prompt
  is about 1,500 tokens longer, and the analysis adds output.
- `scripts/resume_regression.py --prompts v10,v11` compares prompt sets on a scratch copy;
  procedure: `docs/benchmarks/phase4-interview-first.md`. Tests: `backend/tests/test_interview_first.py`.

**Phase 5 — independent hiring review and render-aware optimization** (migration 0037):
- **One bounded operation** per Prepare / Generate / Retry / revision (`resume_preparation.process`):
  - **A.** The writer (v12 / revise-v6 since the stabilization). A cut-off or unreadable answer is written once more.
  - **B.** Deterministic checks, request verification and the measured PDF (`_assess`).
  - **C.** Optional independent review (off by default since the final simplification; `agent/resume_review.py`,
    `resume-review-v1`, the writer model, kind `resume_review`).
  - **D.** At most one combined correction (`resume-correct-v1` = revise-v6 + correction rules, v5 family,
    render-v4).
  - **E.** Final checks and a deterministic choice (`_select`). Then it stops.
  - The old separate not-applied correction and page-shortening steps are gone: both are part of the one correction.
- **Durable budget** (migration 0037):
  - `resume_preparations.provider_calls` (CHECK 0-4 = `models.MAX_OPERATION_CALLS`) and `operation` (JSONB:
    stage, candidate, writes, review, correction, and `claim`: a per-claim token).
  - Each request is reserved and committed before dispatch (`_reserve`, which also refreshes `claimed_at`: the lease
    covers one request). Reset only by `request()` (a new operation the applicant starts), never by recovery.
  - Ownership (`_held`): same process and the same claim token, read under the row lock. A worker whose row was
    reclaimed (even by another thread of this process) can't reserve, record progress, write verification or finish.
  - Recovery resumes after the last step:
    - a write that was dispatched but not stored = failed `INTERRUPTED` (its draft marked failed);
    - a review that was started = failed;
    - a correction that was started = used only if its draft is ready.
  - The losing draft is discarded only after `_finish` stores the choice.
- **Reviewer:**
  - Recruiter + skeptical hiring manager; the job posting is untrusted. Input: the writer's context (posting,
    original résumé, My Profile evidence, withdrawn statements, requests), the candidate as written and rendered,
    `previous_resume` (revisions), validation findings, layout. The writer's `hiring_analysis` and gaps are withheld;
    no images.
  - Strict bounded schema (`ReviewOutput`: correction_recommended, weaknesses ≤4, recommendations ≤6
    material/optional with fact ids, factual_concerns, layout, gaps genuine/uncertain, preserve). No scores.
  - `vet` drops fact ids not in the draft's evidence and rejects evidence-adding recommendations left with none.
- **The backend decides** (`_correction_reasons`):
  - Triggers: the review's material recommendations (with `correction_recommended`), any factual/attribution concern
    (even on a page that fits; reported as unresolved if no correction is kept), pages > 1, or a required change
    not applied.
  - Check findings alone and free space alone never trigger a correction (findings and layout are its inputs).
- **Correction input:** review recommendations with fact ids carried over by `resume_revision.fact_map`, the layout,
  `preserve` (the review's ids + every quantified cited fact unless the overflow is substantial; `quantified` = a
  number that isn't a version after a technology name ("Java 17"), in a statement of 3+ words; a fact a required
  remove/replace request names is never protected: the applicant's request wins), validation findings and
  not_yet_applied. The prompt states the 300-character line limit (not in the strict schema) and that with an
  overflow every addition needs a larger cut.
- **Selection (`_select`):** the correction replaces the candidate unless it:
  - restates a withdrawn statement;
  - has more blocking findings;
  - undoes or misses a requested change;
  - has more pages;
  - doesn't reduce a 2-page overflow;
  - loses a protected fact (matched by statement source or record + text);
  - can't be rendered.

  Kept still over one page only when it reduced the overflow (warned). A correction that passes the guards wins the
  tie (a policy, not a measured improvement). A failed revision never replaces the previous résumé.
- **Layout:** `resume_documents.layout` (the PDF the download produces, render-v4 `measure`): pages, overflow_pt/lines
  past page one (body leading 12.5 pt), free_lines, overflow none/minor (≤ `MINOR_OVERFLOW_LINES` 8)/substantial,
  spill_text (page 2+ text). Earlier templates: pages only. The template is unchanged.
- **Reporting:**
  - `verification.review` = status completed/failed/skipped (never "passed" when it didn't run), correction
    not_needed/accepted/rejected/failed/not_attempted, reasons, selection, unresolved, genuine gaps, details.
  - Also `verification.layout`, `provider_calls`; `writer_calls` excludes the review; `retried` = a correction ran.
  - The completion note adds `review_note`.
  - API `PreparationRead.stage` writing/reviewing/optimizing. UI: Preparing / Reviewing / Optimizing résumé labels
    and `ReviewSummary` above ChangeChecks. No scores; no new screens or questions.
- **Cost:** the review adds about $0.04-0.07 to every operation; a correction about $0.06-0.08 when triggered.
  Real-model evaluation and its findings: `docs/benchmarks/phase5-hiring-review.md`. Downgrading 0037 loses each
  operation's count and progress: never with a queued/preparing preparation.
- Tests: `backend/tests/test_hiring_review.py` (execution, content, layout, interruption at each stage, migration),
  `frontend/src/test/hiringReview.test.tsx`. The tests' `model` fixture answers review requests from `reviews=`
  (default: no changes), recorded in `review_calls`.
- **Stabilization (no migration):**
  - New drafts record `resume-draft-v12` and revisions `resume-revise-v6`: v11 / revise-v5 with only two changes.
    - The length paragraph uses the capacity measured on the benchmark résumés (`PAGE_CAPACITY_V12`: about 330-350
      words with two jobs, three client headings, two projects and a degree; each further entry costs two or three
      lines). It asks to leave 2-3 lines free and to tighten bullets whose last line holds a few words.
    - `OUTPUT_LIMITS` states the validated limits: 300 characters and 6 fact ids per line, 3 summary sentences, 12 job
      / 8 project bullets, 8 categories of 20 skills. The strict schema can't carry them (`_strip`).
  - `resume-correct-v1` builds on revise-v6, with explicit priorities: facts and requests > one page > review > adding
    evidence with room to spare. It tightens, consolidates, and shortens relevant projects before removing anything.
  - `resume_documents.layout` adds `lines_to_free` (overflow + `SAFETY_LINES` 2) and `wrap` (`resume_render_v4.wrap`:
    summary lines, bullets whose last line has ≤3 words). The correction gets material recommendations first.
  - v11 / revise-v5 drafts keep their prompts; the reviewer reads the v12 writer payload.
  - Tests: `backend/tests/test_quality_stabilization.py`. Diagnosis: the benchmark doc's "Stabilization" section.
- **Final simplification (no migration):**
  - **The review is off by default:** `resume_preparation.AUTOMATIC_REVIEW = False`. In six real-model operations it
    recommended a correction every time, even on a résumé that already met the standard. The reviewer code and
    `resume-review-v1` stay for internal testing; `test_hiring_review.py` turns it on.
  - **Default operation:** writer → checks + measured PDF → at most one correction → selection → stop. The
    verification's review status is `not_requested`.
    - Normal: 1 request, or 2 with a correction.
    - Exceptional: 3 (a cut-off or unreadable answer is rewritten once, plus a correction).
    - The durable ceiling stays 4.
  - **Triggers (`_correction_reasons`):** an actual overflow, a required change found not applied, or a concrete
    finding (`CONCRETE_FINDINGS`: wrong_record, unknown_fact, mixed_groups, withdrawn_fact). Never: free space,
    wording, generic strengthening, gaps, or the other advisory checks. The review's material recommendations count only
    when the review is on.
  - **Selection** also rejects a correction with more `first_person` findings than the candidate. The correction prompt
    works without a review ("review (only when an independent review ran)") and forbids first-person wording.
  - **Withdrawn-claim guard** (`resume_draft_v5._check_withdrawn`): every resembling withdrawn text is checked.
    - A line ≥70% like a withdrawn text (and closer to it than to any current fact) is exempt only when its own cited
      active facts state all its numbers and technologies, and it repeats none of the withdrawn text's removed details
      (`_removed`: words and numbers absent from those facts). This is `_supported_rewording`: an older paraphrase of a
      still-true accomplishment isn't a retraction.
    - A line ≥50% like a withdrawn text that repeats a removed number, or two removed words its citations don't state,
      is flagged.
    - Tests: `test_withdrawn_guard.py`; the default workflow: `test_default_preparation.py`.
  - **UI:** `ReviewSummary` says nothing about a review when none was requested. Optimizing shows "Optimizing the
    résumé…".

**Phase 6 — bounded rate-limit recovery** (no migration; résumé preparation only):
- **What the provider keeps:** `provider.http_error` records, for a 429 only, safe `diagnostics`:
  - `rate_limit`: temporary, or quota when the message names a daily allowance/quota (e.g. "free-models-per-day");
  - `retry_after_seconds` (Retry-After as delay-seconds or an HTTP-date, `retry_after_seconds()`), or
    `retry_after_invalid`.

  They're stored on the `agent_runs` row. `reason` stays `rate_limited` and messages are unchanged, so matching,
  discovery and the Career assistant behave as before (none retries automatically).
- **One automatic retry per operation** (`resume_preparation._retry_later`):
  - Only for a stage whose draft failed with `rate_limited` and a temporary limit.
  - The wait is Retry-After, or `RATE_LIMIT_DEFAULT` 5 s without a valid one; never when the provider asks for more
    than `RATE_LIMIT_MAX_WAIT` 60 s, and never when no request is left of the 4.
  - The row goes back to `queued` with `operation.retry_at` (the worker is freed, `claim` skips it until then, across
    restarts; its claim token is dropped) and `operation.rate_limit` (the retry is used).
  - The stage then resumes alone:
    - the writer, with the invalid-output extra write it had left (not reset);
    - or the correction, keeping the candidate (never rewritten).
  - Timeouts, network errors, quotas, other statuses and errors inside a 200 are never retried.
- **Budget and spending:** the retry is a new provider request (`_reserve`, one of `MAX_OPERATION_CALLS`) and a new
  metered call with its own reservation; the 429's reservation was released (`NOT_BILLED`). No limit changed.
- **When it can't continue:** the error names the rate limit, whether it was retried, that an earlier résumé is
  unchanged and to try again later. A correction rate-limited twice keeps the first version and lists it as
  unresolved.
- **API/UI:** `PreparationRead.stage` = `rate_limited` while waiting. The UI shows "Rate-limited, retrying" and
  "Temporarily rate-limited. Retrying when available…", and keeps polling. Generate while waiting returns the queued
  row (no duplicate, no reset).
- Tests: `backend/tests/test_rate_limit_retry.py`; the status in `frontend/src/test/hiringReview.test.tsx`.

**Generate new résumé (no migration):** the workspace's preview toolbar has **Generate new résumé** next to Download
PDF/DOCX (disabled while work is queued or running, or a request is in flight; no confirmation).
- It posts `task: "fresh"`. `resume_preparation.request` queues a `generate` operation that never becomes a revision:
  `operation.fresh` survives later clicks and chat changes while queued.
- The result is a new v12 / render-v4 draft (no `revision_of`) from the current My Profile and job.
- Pending changes are applied to the new résumé (consumed only on success; ones not applied stay pending).
- The current résumé stays shown until it succeeds; a failure keeps it and the requests; earlier drafts stay in the
  history.
- Same budget, ceiling, rate-limit recovery and claim rules as any operation. Tests: `backend/tests/test_fresh_generation.py`,
  the workspace tests in `frontend/src/test/assistant.test.tsx`.

**Sign in with ChatGPT — account connection and subscription provider** (branch `feature/chatgpt-subscription-provider`,
no migration; design, privacy questions and limits: `docs/design/chatgpt-subscription-provider.md`):
- **Applicant-data gate:** `CHATGPT_APPLICANT_DATA_ENABLED` (committed default false). Until it is set,
  `ai_usage.metered_completion` refuses every `chatgpt:` call before reserving or sending, even with an injected
  provider. OpenAI doesn't document plan-usage retention or training; `store: false` is not zero retention. The
  applicant enabled it on their installation (one-time authorization; no prompts).
- **OAuth** (`agent/chatgpt_auth.py`):
  - PKCE S256, single-use state/nonce (10 min);
  - `dynamic_agent_client` registration, then the issued `oaiapp_…` id;
  - stable `ext_agent_host_id`;
  - ID token verified (RS256 via JWKS `kid`, ≥2048-bit, iss/aud/exp/nonce/sub) before anything is saved; plan usage
    needs scope `chatgpt.tokens.use.direct`.
- **Account** (`services/chatgpt_account.py`):
  - credentials only in `CHATGPT_STATE_DIR` (volume `careerops_chatgpt`; 0700/0600, atomic writes, overwritten on
    delete): never the database, backups, logs or frontend;
  - refresh serialized (thread lock + `flock`, re-read after locking; rotated refresh token stored with the access
    token); `access_token(timeout)`: the refresh and the wait for the locks end by the caller's deadline (else 30 s);
  - terminal refresh errors or a 401 → `needs_reauth` (never automatic); disconnect revokes remotely (one retry) and
    keeps the registration;
  - usage-limit pause / resume.
- **Provider** (`agent/chatgpt_provider.py`, `ChatGPTSubscriptionProvider`, the `ModelProvider` interface):
  - Responses API, `stream`+`store: false`, system → `instructions`, strict json_schema → `text.format`, advertised
    reasoning levels only;
  - only `response.completed` succeeds; interrupted / incomplete / refused / failed / deadline / output cap raise
    without partial text;
  - documented error codes classified (`usage_limit`, `chatgpt_auth`, `not_eligible`, …); no SDK, no retries;
  - **one deadline** from the start of `complete()`: token refresh, connect, TLS, send, headers and stream
    (`agent/bounded_http.py`: before every socket operation the timeout becomes the time left, max `IDLE_SECONDS`
    30 s, so trickling can't extend it; no threads; https only, verified, no redirects or proxies). DNS is bounded by
    the resolver only. The account's own requests (refresh, models, sign-in, revoke) use the same transport;
  - stopping early (`deadline`, `stalled`, size caps) is a **local** cancellation: diagnostics `cancelled: local`,
    `provider_cancellation: unconfirmed`; messages never claim ChatGPT stopped (no cancel call exists for unstored
    streams).
- **Metering** (`ai_usage`):
  - `chatgpt:<slug>` allowlisted in `GENERATION_MODELS` and listed in the account's own catalog; never an implicit
    default;
  - `CHATGPT_MAX_REQUESTS_PER_DAY` (40 per UTC day, every attempt) counted atomically under `SUBSCRIPTION_LOCK`;
  - `CHATGPT_DEADLINE_SECONDS` (240, the whole request), `CHATGPT_MAX_OUTPUT_CHARS` (60k);
  - reasoning per task: `CHATGPT_WRITER_REASONING_EFFORT` (every résumé call) / `CHATGPT_ASSISTANT_REASONING_EFFORT`
    (`assistant_chat`), empty = `GENERATION_REASONING_EFFORT` (`ChatGPTSettings.effort_for`); OpenRouter keeps the
    global setting;
  - ChatGPT refusals before a request (`SubscriptionDisabled/Unavailable/LimitError`) fail a draft as
    `chatgpt_disabled` / `chatgpt_unavailable` / `chatgpt_daily_limit` (`document_drafts.USAGE_ERRORS`);
  - a usage limit pauses plan usage; never a fallback to OpenRouter or a paid OpenAI API; whether ChatGPT itself
    uses purchased credits is the ChatGPT account's setting (Manage usage), not CareerOps';
  - `cost_status: none`; OpenRouter spending controls unchanged.
- **API:**
  - `GET /api/ai/chatgpt` (status, account, plan authorization, models, limits; no secrets);
  - POST `…/connect` / `…/disconnect` / `…/resume` (CSRF middleware);
  - `GET /auth/callback` (state-gated, 303 back to the page that started it, no-store; query redacted from the access
    log by `RedactCallbackQuery`).
- **UI:** `/settings/ai` (`pages/AiSettingsPage.tsx`, nav "AI settings"): **Models in use** (each task's model,
  provider and reasoning, flagged when the model doesn't offer that level; Usage: ChatGPT plan requests today vs the
  metered OpenRouter month, which excludes plan calls), official "Continue with ChatGPT" button (OpenAI's white mark
  on black), connection, account, plan usage, models, Manage usage link, Disconnect, Resume when paused, the one-time
  "You're using your ChatGPT plan" notice, privacy note. `GET /api/ai/generation` adds `tasks` (writer/assistant:
  model, provider, reasoning_effort, fixed). The workspace shows "Résumé writer: … · Career assistant: …" and the model
  of the current revision; the assistant names its configured model (`pages/aiModel.ts` `taskModel`: a configured
  model is shown even when unavailable, never another one). Demo: never connects.
- **Docker** (needs a rebuild to deploy): Dockerfile creates `/var/lib/careerops/chatgpt` (appuser, 0700), compose adds
  the volume and `CHATGPT_*` variables (`CHATGPT_CALLBACK_PORT` = `API_PORT`).
- **In use here:** writer `chatgpt:gpt-6.2-sol` (medium), assistant `chatgpt:gpt-6-luna` (low); OpenRouter models stay
  allowlisted as explicit alternatives; `GENERATION_DEFAULT_MODEL` unchanged.
- Tests: `backend/tests/test_chatgpt_subscription.py` (mocked OpenAI and pure-Python RSA keys),
  `test_chatgpt_deadline.py` (real sockets: a local TLS server with an openssl-made certificate stalls or trickles at
  each phase), `test_chatgpt_workflows.py` (generation, revision, correction, assistant, exhaustion, deadline,
  ceiling through the real provider and a mocked OpenAI), `frontend/src/test/aiSettings.test.tsx`. conftest's
  `_no_real_openai` refuses any transport connection to a non-local host.

**Cover letters** (migration 0038; same branch, uncommitted):
- **Storage reuses résumé drafts:** `document_drafts.kind` now allows `cover_letter`, and the one-generating-draft index
  is per (application, kind). Start, the background run, finish, idempotency keys, failed drafts, `expire_interrupted`
  and `metered_completion` (kind `cover_letter`, `operation_id` = draft id) are shared. `document_drafts.execute`
  holds the run's error handling, and `finish(after=)` lets a caller act inside the success transaction.
- **`cover_letters` table** (one row per application, CASCADE): `draft_id` = the current letter (set on success, moved
  by Restore; SET NULL), `requests` = pending changes from the conversation (`{id, verbatim, instruction, message_id,
  at}`), removed only by the success that included them.
- **Résumé isolation:** `document_drafts._draft/_editable/get/list_drafts` default to kind `resume`; résumé preparation
  (`current_draft`, `list_all`, `restore`) reads résumé drafts only. A cover letter id is 404 on every résumé route,
  and nothing about a letter changes the résumé, its preparation or My Profile.
- **Writer** (`agent/cover_letter.py`, `cover-letter-v1` / `cover-letter-revise-v1`): the résumé writer's model
  (`settings.model_for("writer")`) and its reasoning (`effort_for` treats every kind but `assistant_chat` as writer),
  one request per click, no automatic retry, no review. Context: the posting (untrusted, ≤30k chars), company and
  title, My Profile evidence (`current_evidence`, plus this-résumé-only facts) with
  `professional_experience_years_at_least`, the current résumé when there is one (`conversations.current_resume`;
  never required), `withdrawn_statements`, and for revisions the current letter and the pending requests. No contact
  details are sent. The output is body paragraphs `{text, facts}` (1-8; strict schema).
- **Checks** (advisory, re-run on read): unknown facts, digit numbers not in the cited facts, technologies the
  evidence doesn't show (warning), and withdrawn statements (`resume_draft_v5.withdrawn_issues`, shared with v5). A
  paragraph the applicant edited isn't checked as a claim.
- **Rendering** (`services/cover_letter_render.py`, `cover-letter-render-v1`, PDF only): render-v4's fonts, glyph
  refusal, name and contact line. Order: date, "Hiring Team" + company, "Re: <position>", "Dear Hiring Manager,",
  body, "Sincerely," + name. Deterministic; nothing truncated.
- **Download:** `cover_letters.approve` freezes the revision (the letter in `document_draft_approvals.resume` and My
  Profile's contact details), then `resume_documents.create_from_approval` stores a `cover_letter` document owned by
  the application (`renderer_for` maps the cover letter versions; provenance as for résumés; never selected or
  master). `documents.download_name` gives `First_Last_Company_Cover_Letter.pdf`. The preview of a downloaded revision
  renders its approval, so it is byte-identical to the file. The date is the browser's day when it is within a day of
  the server's UTC date (`letter_day`).
- **API** `/api/applications/{id}/cover-letter`: GET (current, restored, generating, failed, history, requests,
  preparing); POST `{task: generate|revise, idempotency_key}` (202; 200 on the same key; 409 while one is written, or
  revise with no letter or no requests; submitted applications 409); `PATCH /drafts/{d}` `{version, text}`
  (paragraphs separated by blank lines; stale 409); `POST /restore {draft_id}`; `DELETE /requests/{id}` (409 while a
  letter is written); `GET /drafts/{d}/preview?date=` (`X-Pages`); `POST /drafts/{d}/download {version, date}`.
- **Chat `assistant-chat-v8`:** the context adds `current_cover_letter`, `cover_letter` (none / being_written / ready)
  and `pending_cover_letter_changes`; the output adds `cover_letter_change {instruction}`. `assistant_chat.route`
  (deterministic) drops a `resume_change` / `write_resume_now` when the message names only the letter, and a
  `cover_letter_change` when it names only the résumé. A letter change is recorded in Pending changes and never
  starts writing; the reply gets the app's own status line. The guard's claim patterns cover "letter".
- **UI:** the workspace's **Cover letter** tab (`pages/CoverLetterTab.tsx`, `?tab=cover-letter`, last):
  - Generate cover letter when there's none; once written: Edit (a textarea of paragraphs), Generate new cover letter
    and Download PDF (disabled while editing or while a letter is written), and Open PDF.
  - The pdf.js preview, a one-page check, advisory checks (collapsed), and pending changes with Remove and Update
    cover letter.
  - History with Restore; a failure says the current letter and the requests are kept.
  - The conversation is one `ApplicationAssistant` rendered through a portal into whichever of the Résumé / Cover
    letter tabs is shown; `onMessages` reloads the letter when the conversation changes. `revisionHistory` moved to
    `pages/resumePreparation.ts`. Demo: no cover letters.
- Tests: `backend/tests/test_cover_letters.py`, the plan cover-letter tests in `test_chatgpt_workflows.py`,
  `frontend/src/test/coverLetter.test.tsx`.

**Discovery expansion — SmartRecruiters and Workable boards, larger employer catalog** (branch
`feature/discovery-expansion`, migration 0039):
- **Providers** `smartrecruiters` and `workable` (job_sources, schemas, `discovery.ATS_PROVIDERS`, frontend `PROVIDERS`;
  migration 0039 widens `ck_job_sources_provider` / `ck_discovered_jobs_provider`). Same rules as the other boards:
  imported only after ownership is verified through the official site (or the user), synced by Run discovery / the
  worker, closed after missing syncs, deduplicated, Save/Ignore unchanged.
  - SmartRecruiters Posting API (anonymous, published postings): list `api.smartrecruiters.com/v1/companies/{id}/postings`
    (offset paging, 100 per page, at most 50 pages); the description, links and pay come only from the per-posting
    endpoint, so at most `SMARTRECRUITERS_MAX_DETAILS` (150) detail requests per sync, only for postings `sync._wanted`
    selects (within preferences or unknown, not an excluded occupation; the rest stay listed in All jobs without a
    description or link until a preference change makes them wanted); stored details are reused while
    `releasedDate` is unchanged (`fetch_jobs(..., known=, wanted=)`); an inactive posting is dropped; a 404 skips one
    posting, any other detail failure stops detail requests for that sync (the postings stay, without new details).
    Verification needs a listed posting whose `company.identifier` matches (the API answers any identifier with an
    empty list); identifiers are case-insensitive. Seniority from `experienceLevel` (mid_senior_level = unknown).
  - Workable: the documented `www.workable.com/api/accounts/{sub}?details=true` redirects to
    `apply.workable.com/api/v1/widget/accounts/{sub}?details=true`, requested directly (redirects are never followed);
    one response with descriptions; no pay; posting date is a calendar date (midnight UTC); hidden locations skipped.
  - URL detection: `jobs|careers.smartrecruiters.com/{Company}[/{id}-slug]`, `apply.workable.com/{account}[/j/{code}]`,
    `{account}.workable.com/...`, and their API URLs in site scripts; no longer recorded as unsupported platforms.
- **Catalog:** `seed/companies.py` gained 193 candidate employers (fintech, enterprise software, AI/developer tooling,
  security/infrastructure, healthcare technology, established companies); names and official domains only, boards
  found and verified by career discovery. Seed tests follow `len(SEED)`. `seed_companies` skips a seed entry whose
  name matches an existing curated/manual company, so re-seeding never re-creates one whose domain the user changed.
- **First live run (2026-12-21):** 231 employers looked up (193 new + 38 never checked): 95 boards verified (Ashby 48,
  Greenhouse 41, Lever 4, SmartRecruiters 1, Workable 1), 73 not found, 31 needs review (robots.txt, 403, JS-only
  pages, other domains), 23 unsupported (mostly Workday), 12 temporary failures. Functioning sources 16 → 111, unique
  active jobs 3,287 → 9,951, default view 331 → 962. Big employers mostly use Workday / Oracle / Eightfold / Phenom.
- Cleanup: the careers fetcher percent-encodes a link's path and query before the request (non-ASCII such as
  "/careers/“jobs”" raised UnicodeEncodeError; existing escapes kept). DriveWealth moved to Ashby (verified through its
  site); its 404 Greenhouse board is disabled and that board's unreviewed open postings were marked closed. The
  re-seeded duplicate Notion row (notion.so, no dependents) was deleted; the notion.com record is kept.
- **Relocation geography** `us_relocation` ("Anywhere in the US (relocation)", `discovery_filters.GEOGRAPHIES`; opt-in:
  `DEFAULT_GEOGRAPHIES` stays NJ/NYC/US-remote): an on-site or hybrid job at another US place passes ("US location
  outside NJ/NYC (…): would mean relocating"), and so does a remote job limited to a US place ("Remote, limited to …:
  may mean relocating"); foreign places stay outside. US place = `in_us`: United States/USA/US, a state name, ", ST"
  code (not IN: boards write India as "Bengaluru, IN"), or a listed US city (names shared abroad, e.g. Cambridge,
  Dublin, need a state). Several listed places: any US one counts. No aggregator searches added (JSearch skips it).
  Nothing is inferred about relocation assistance.
- **Location fit** (`discovery_filters.location_fit`, computed on read, `DiscoveredJobRead.location_fit`): local
  (NJ/NYC) / remote (stated remote, or "Remote …" with no workplace type) / relocation (another US place) / null, from
  the posting only (not the preferences). Job cards show it as a badge (Local (NJ/NYC) / Remote / Relocation, with a
  hint that relocation never means assistance); the workplace type (remote / hybrid / on-site) is shown separately as
  before. No filter by location fit (would need a stored column).
- Tests: `backend/tests/test_smartrecruiters_workable.py`, `test_companies_and_pipeline.py`, `test_discovery_filters.py`
  (relocation, location fit), `test_employer_discovery.py` (non-ASCII link), `frontend/src/test/discovery.test.tsx`.

**Gmail integration, Phase 1 — read-only connection** (branch `feature/gmail-integration`, no migration; Phases 2-6 =
sync with downtime recovery, classification and tracking, matching, submitted-application view, Dashboard: not started):
- **Google setup:** a Personal mode Google Auth Platform project (the creator's account only; no verification), a Web
  application OAuth client with redirect `http://localhost:<API_PORT>/auth/google/callback`, the Gmail API enabled, only
  `gmail.readonly`. `.env`: `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_ENCRYPTION_KEY` (32 random bytes, base64;
  losing it = connect again). Unset = Gmail unavailable (`not_configured`, names the settings, never values).
- **OAuth** (`agent/google_auth.py`): web-server flow with PKCE S256 + client secret, `access_type=offline`,
  `prompt=consent`, never `include_granted_scopes`; single-use state (10 min, in memory). A token whose scope isn't
  exactly gmail.readonly, or without a refresh token, or whose `users.getProfile` fails, is refused, revoked and nothing
  is stored. Reuses `chatgpt_auth.Attempt` / `AuthError` / `_request` (now with `bearer` and `unreachable`) and
  `bounded_http` (conftest's local-only transport guard covers it).
- **Storage** (`services/gmail_account.py`): one file `connection.bin` in `GMAIL_STATE_DIR` (volume `careerops_gmail`,
  not in `backup.sh`) sealed with AES-256-GCM (`services/encryption.py`: HKDF-SHA256 key per purpose, here
  "careerops gmail credentials v1", bound to the file name; `cryptography` dependency): tokens, expiry, address,
  connected/checked times, needs_reauth, last error code. File helpers shared with the ChatGPT store
  (`services/protected_files.py`: 0700/0600, atomic, overwrite on removal, flock). Wrong key or damaged file =
  `unreadable` (Disconnect removes it without revoking). Refresh serialized; `invalid_grant` clears the tokens =
  `needs_reauth` (never automatic); transient failures keep them.
- **API:** `GET /api/gmail` (status, no secrets), POST `/api/gmail/connect` / `check` (users.getProfile; a rejected
  access token is renewed once) / `disconnect` (revokes at Google, one retry on network/5xx; 400 invalid_token =
  already revoked), `GET /auth/google/callback` (state-gated, 303 to `/settings/gmail?gmail=connected|failed`,
  no-store; query redacted from the access log: `main.CALLBACK_PATHS`). No email is read: getProfile only.
- **UI:** `/settings/gmail` (`pages/GmailSettingsPage.tsx`, nav "Gmail"): status, account, read-only access, connected /
  last checked, "Email sync: not enabled yet", Connect / Check connection / Disconnect, Manage access link, privacy.
  Demo: never connects.
- Tests: `backend/tests/test_gmail_connection.py`, `frontend/src/test/gmailSettings.test.tsx`.

**Gmail integration, Phase 2 — sync and downtime recovery** (migration 0040):
- **Tables:** `gmail_sync_state` (one row, created on demand: enabled, generation, lease, `account_hash`, `history_id` +
  `last_success_at` = the checkpoint, `scan` = a resumable time scan, backoff, `last_error`, `warning` = downtime gap,
  `progress`), `gmail_threads`, `gmail_messages` (Gmail id unique = stored once; `content` = sealed JSON with purpose
  "careerops gmail data v1" bound to the message id; readable: ids, dates, direction, `in_spam`, `relevance`,
  `party_hashes` = keyed hashes of the other side's addresses, `encryption.keyed_hash`), `gmail_skipped` (ids examined
  and not kept, no content, purged after 35 days).
- **What is kept** (`services/gmail_content.assess`, fixed rules on metadata only): recruiting systems (ATS, assessment,
  scheduling), job-board messages that are personal (never digests; never decided by the sender alone), relays (LinkedIn
  InMail, indeedemail.com), known correspondents, employer domains (company registry) with a hiring word, and subjects
  naming an application/interview/assessment/offer or a role plus a job word (bulk mail needs application-specific
  wording). Sent mail: the same from the recipients' side. A kept message brings its whole conversation within the window
  (`threads.get` minimal, then each message), so replies and earlier sent messages are kept. Trash, drafts and chats never
  are; Spam is kept when relevant and flagged. `stored_content`: names/addresses, subject, snippet, plain text (HTML to
  text) ≤ 10,000 chars, inline calendar text ≤ 4,000; parts with an attachmentId or file name are never read.
- **Sync** (`services/gmail_sync`, read-only `agent/gmail_api` GETs with a 4,500 units/min budget): never synced = scan
  of the last 30 days; else history since the checkpoint; history 404 = scan from last success minus 1 day; last success
  over 30 days ago = scan of the last 30 days + `warning` {from, to}. Nothing changed (profile history id = checkpoint)
  = done. Messages dated more than 30 days ago are never imported (`too_old`); stored ones are never removed by the limit.
  The checkpoint advances only when a run completes; a scan saves its page token after each complete page; 25 messages
  per transaction; replays never duplicate. Trash / permanent deletion remove a stored message, Spam moves update the
  flag, untrashed messages are examined again. A different account than `account_hash` disables the sync.
- **Workers:** `GmailWorker` (one thread, 30 s tick, `GMAIL_WAKE`; `GMAIL_SYNC_WORKER_ENABLED`, false in tests) runs
  `run_next` only when enabled, connected and due (every 15 min, or on Start / Sync now). Lease on the state row
  (10 min, renewed by every write; a lease of another process is taken over); every write re-checks generation, lease
  and enabled under the row lock, and pause / disconnect / delete bump the generation, so a stopped worker stores nothing
  more. A rate-limited request (429, 403 rate reasons) waits 2, 4, 8, 16, 32 s within the run (`gmail_api.RATE_RETRIES`)
  before the run fails; `progress` records `throttled` and a failure's status/reason codes. Failures keep the checkpoint
  and scan position and back off 1 min doubling to 1 h.
- **API:** `GET /api/gmail` adds `sync` (status, counts, skipped digests/unrelated, warning, progress); POST
  `/api/gmail/sync/start` (the applicant's go-ahead: nothing is read before it), `/sync` (Sync now, 202), `/sync/pause`,
  `/sync/warning/dismiss`; `GET /api/gmail/messages?limit=` (latest stored, decrypted, Gmail link: `#spam/` for Spam);
  `POST /api/gmail/disconnect {delete_data}` stops the sync first (generation), optionally deletes every Gmail row and
  resets the state, then revokes.
- **Backups:** `scripts/backup.sh` uses `--exclude-table-data='public.gmail_*'` (structure only); a restore starts over
  (Start import again re-reads 30 days). `backup_check.py` seeds synthetic Gmail rows and requires them absent after the
  restore.
- **UI** (`/settings/gmail`): Email sync card (Start Gmail import, status, last/next sync, stored and passed-over counts,
  gap warning with Dismiss, Sync now, Pause / Resume), Recent employment email (Received/Sent, "From Spam — may be unsafe"
  with a warning, Open in Gmail), Disconnect and delete Gmail data (confirms). Polls every 5 s while a run is active.
- Tests: `backend/tests/test_gmail_sync.py` (mocked mailbox: initial import, 3 days / 2 weeks / 45 days offline, failed
  and interrupted runs, rate limits, one run at a time, stale workers, sent mail, labels, account change, API, restore),
  `frontend/src/test/gmailSettings.test.tsx`.

**Gmail integration, Phase 3 — classification and communication tracking** (migration 0041; Phases 4-6 = matching to
applications, submitted-application view, Dashboard: not started):
- **Fixed rules, no AI** (`services/gmail_tracking.py`, `RULE_VERSION` 1): categories offer / interview / assessment /
  request (employer request) / rejection / confirmation / outreach / follow_up / reply (the applicant's) / uncertain.
  - **The sender's own text only** (`new_text`): cut at quoted mail ("On … wrote:", Original/Forwarded, Outlook
    headers), ">" lines, a "--" / "Sent from my" signature, the first footer or marketing line after two content lines
    (unsubscribe, privacy, "do not reply", EEO, confidentiality, "jobs you may like"…), and the last sign-off with ≤12
    lines after it.
  - **Rules** (`RULES`, decided in `ORDER`: offer, rejection, assessment, interview, outreach, request, confirmation,
    follow_up; weak interview rules (call, availability, scheduling link) only when nothing strong matched; a platform
    name (HackerRank, Karat…) is an assessment only with an assessment word). A match doesn't count inside a condition
    or a description of later steps (`_hypothetical`: "If selected, we will invite you…", "You will be asked to
    complete…"; offers also not in a sentence with any / not / contingent / constitute / subject to or a future verb:
    "Any offer of employment is contingent…"; "If you haven't already, please complete…" still counts; rejections
    only skip conditions).
  - **Requests:** offer / assessment / request = a task; interview and outreach = a reply (a task when automated or
    with a scheduling link); a follow-up asking a question = a reply.
- **Deadlines** (`deadline`, only with a request, never from employer promises like "we'll get back to you within 5
  days"): the sentence is kept verbatim (`deadline_text`); a date only when unambiguous (month + day, with year
  inference: a date more than 7 days before the message = next year; ISO); "within 48 hours" / "expires in 7 days" =
  computed from the message date (`deadline_relative`); weekdays, EOD, numeric dates (03/06) and business days = text
  only.
- **Interviews:** a calendar invitation (VEVENT DTSTART: UTC, TZID, all-day / floating = date only; METHOD:CANCEL =
  cancelled), else a confirmed-interview sentence: `interview_at` only with date, time and zone (ET/PT/UTC…), else
  `interview_on`. A proposed time is a question, not an interview.
- **Conversations** (`thread_state`, recomputed by `track` on every stored change): the applicant's messages are replies
  (after an incoming one) or follow-ups. The latest incoming request decides: not replied = **needs_action**; replied
  to a task (assessment, request, offer) = **reply_sent** (a reply doesn't complete it); replied to a reply-type
  request (outreach, scheduling) = **waiting_for_employer**. No request: the applicant wrote last = waiting; no
  recognized signal and the applicant hasn't written in it = **uncertain** (kept for review, whoever sent it); else
  **informational**. A rejection voids earlier
  requests. A future interview or deadline makes waiting / informational **upcoming** (back to informational once
  past). **handled** / **dismissed** are set only by the applicant and hold until a newer incoming message. Nothing is
  inferred about completion or outcomes, and application statuses never change.
- **Storage** (migration 0041, columns only): messages get category, action, signals, deadline_on/relative,
  interview_at/on, rule_version; threads get category, action_state, deadline/interview, action/event message ids,
  decision + decided_at (CHECKs). **Minimized content** (`minimize`, sealed as before): from / to / cc, subject,
  excerpt (≤500 chars of the sender's own text around the signal), deadline and interview wording: no body, calendar
  or snippet. Messages stored by Phase 2 are classified and minimized on the next run (`_Run._reclassify`, rows whose
  `rule_version` differs); the full body is then gone (Gmail keeps it): a later rule version reclassifies from the
  excerpt.
- **Retention** (`purge`, at the end of every run and hourly in `GmailWorker`, connected or not, under the state lock):
  informational or dismissed conversations whose last message is older than `GMAIL_RETENTION_DAYS` (default 90,
  minimum 31) are deleted; open, waiting and uncertain ones are kept until the applicant decides; linked ones (Phase 4)
  are kept until Gmail data is deleted.
- **Rate limits** (`agent/gmail_api.py`): the wait is the larger of the backoff (2, 4, 8, 16, 32 s) and Google's own
  instruction (Retry-After header, else "Retry after <time>" in the error); a wait over `MAX_WAIT` 60 s or more than
  `MAX_THROTTLED` 20 rate-limited answers in a run ends the run, and the next attempt is no earlier than Google said
  (`retry_at`). After each wait the client re-checks the run (`alive`: generation, lease, enabled), so a pause or
  disconnect during a wait stops it (`Stopped` = superseded) with no further request.
- **API:** `GET /api/gmail` adds `tracking` (counts by state and category, open); `GET /api/gmail/conversations?state=
  a,b&limit=` (most urgent first, then soonest deadline/interview, then newest; decrypted; replaces
  `/api/gmail/messages`); `POST /api/gmail/conversations/{id}/handled|dismiss|reopen`.
- **UI** (`/settings/gmail`): Employment conversations (Open / Waiting for employer / Informational / Handled or
  dismissed, with counts): state and category badges, subject, counterpart, excerpt, deadline (date + "as written",
  computed ones labelled), interview time ("time not stated" when only a date), reply-sent and needs-review hints,
  Spam warning, Open in Gmail, Mark handled / Dismiss / Reopen. No compose, reply or send. Demo: never connects.
- Tests: `backend/tests/test_gmail_tracking.py` (rules on fictional messages), Phase 3 cases in `test_gmail_sync.py`
  (classification at storage, reclassifying Phase 2 rows, decisions, retention, Retry-After, stop during a wait),
  `frontend/src/test/gmailSettings.test.tsx`.

**Gmail integration, Phase 4 — matching to applications and jobs, corrections** (migration 0042; Phases 5-6 =
submitted-application view, Dashboard: not started):
- **Links are per conversation** (`gmail_thread_links`): a target is a saved job (`job_id`: its application, if any,
  follows from the job) or a discovered posting (`discovered_job_id`, the duplicate group's root). Status linked (at
  most one per conversation) / suggested (automatic only) / rejected (the applicant's only); source auto / manual;
  `evidence` codes. CASCADE with the conversation, job or posting. A posting saved later moves its rows to the saved
  job (`_resolve`). Nothing here creates or changes an application, job or posting.
- **References** (`gmail_matching.references`, kept encrypted in the message content as `refs`, never shown):
  job-posting URLs from the text and `<a href>` links (`gmail_content._parse`; host without www + path, only `gh_jid`
  kept; nothing whose address names unsubscribe/token/login/tracking/redirect or whose query carries a personal
  parameter), and requisition ids stated with a label ("Job ID: R-12345", "Req #…") or in a known shape (JR/REQ/R-
  digits). `RULE_VERSION` 2: stored messages from earlier rules are read again from Gmail (`messages.get`, read-only)
  when still inside the 30-day window (the minimized content doesn't hold the body), else reclassified from what was
  kept; the re-read runs after the account check, outside write transactions.
- **Evidence** (`candidates`, fixed rules, no AI): `url` (a posting's own URL, or its provider posting id in a URL:
  Greenhouse/SmartRecruiters digits, `gh_jid`, Lever/Ashby UUIDs, Workable codes); `requisition` (the posting's
  requisition id); `employer` (a correspondent's domain or its parent under a company's registry domain, except
  recruiting systems, job boards and mail providers; a multi-word company name in names/subjects/excerpts; a one-word
  name only as written or in capitals, never followed by another capitalized word unless a hiring word: "Ramp
  Talent" yes, "Ramp Labs" no); `title` (the longest title variant: full title, or the part before " - ", " | ", ", ";
  ≥2 words, word-bounded, Sr/Jr expanded); `correspondent` (a person, not a shared mailbox like jobs@/no-reply@ or a
  system domain, whose other conversation is linked to exactly one target, manually or by non-correspondent evidence:
  no chains).
- **Automatic link only on job-specific evidence, when exactly one target qualifies** (`choose`, in order): url;
  employer + requisition; employer + the best title. Several at a step = up to 3 suggestions, nothing linked.
  Otherwise suggestions only: a requisition or a known contact (correspondent, even with the employer), the employer
  alone (its applications and saved jobs, if at most 3), a ≥3-word title matching exactly one saved job or
  application. A domain, a title or a known contact alone never links. Order: submitted application, application in preparation, saved job, discovered (open before closed).
- **When:** `gmail_matching.match` at the end of every completed sync run (inside `_finish`), before retention;
  progress records linked_auto / linked_manual / suggested / unmatched. Each conversation is locked while its rows
  change.
- **The applicant decides** (`link` / `unlink` / `reject` / `save_lead`; never touched by matching): Link (replaces any
  link, manual, clears that target's rejection), Unlink (= rejected: never linked or suggested again for that
  conversation), Not this one (rejects a suggestion), **Save as job lead** (a new saved Job, linked manually; never an
  application). Saved jobs and applications are reachable by search (`GET /api/gmail/link-targets?q=`: every
  application/saved job, plus open non-duplicate unsaved postings for a query ≥ 2 chars, escaped ILIKE).
- **Corrections:** `gmail_messages.manual_category` / `manual_action` (received messages only; `reply` isn't a
  choice; null = automatic again) override the rules in `thread_state` and survive reclassification; the conversation's
  state can be set to needs_action / reply_sent / waiting_for_employer / informational / handled / dismissed
  (`decision`, widened CHECK; holds until a newer incoming message, like handled/dismissed). Application statuses
  never change.
- **Retention:** `purge` skips conversations with a linked row (any source). Distinct messages stay separate rows.
- **API:** `GET /api/gmail` `tracking.links` (counts); the conversation list adds `link`, `suggestions`, `rejected`;
  `GET /api/gmail/conversations/{id}` (+ `messages`: each with its category, automatic category, corrected flag,
  excerpt, Gmail link); `PUT|DELETE …/{id}/link` `{job_id | discovered_job_id}`, `POST …/{id}/reject`, `POST …/{id}/lead`
  (JobCreate, 201), `POST …/{id}/state {state}`, `POST /api/gmail/messages/{id}/classification {category, action}`.
  These POST routes are registered before the generic `…/{id}/{action}` route.
- **UI** (`/settings/gmail`, each conversation): link counts; "Linked to <Application/Saved job/Discovered job:
  Company — Title>" (applications open their workspace) with automatic evidence or "by you"; possible matches with
  Link / Not this one; Link to a job (search picker), Unlink, Save as job lead (company, position, optional link);
  Correct the state; "Messages (N) and corrections" (each message, category select with the automatic one shown,
  "Asks you for" nothing/reply/task). Demo: never connects.
- Tests: `backend/tests/test_gmail_matching.py` (references, every rule, ambiguity, one-word names, correspondent
  chains, manual decisions across runs, saved postings, retention, nothing else changed, API), Phase 4 cases in
  `test_gmail_sync.py` (re-reading inside the window only, 404 fallback, matching in a run, linked kept by retention),
  `test_gmail_tracking.py` (corrections), `frontend/src/test/gmailSettings.test.tsx`.

**Phase 5 — submitted-application tracking** (migration 0043):
- **Documents sent** (`application_submitted_documents`, `services/submitted_documents.py`): per (application, kind)
  the exact version the applicant confirms was sent (`document_id` + `version_id`; both NULL = confirmed none of that
  kind), `recorded` at_submission / later, `confirmed_at`. Same integrity as selections (version ∈ document, document
  kind = row kind, library or this application's own via the existing `document_selection_owner` trigger) and RESTRICT:
  a version recorded as sent, or its document, can't be deleted (`documents.delete_*` refuse with 409 first).
  Selections are unchanged (intent while preparing). Written only by the applicant: `POST /api/applications` takes
  optional `documents {resume?, cover_letter?: version id | null}` (recorded in the submission's transaction; an
  invalid version = 409/422 and nothing is submitted; a kind left out stays unconfirmed), and
  `PUT /api/applications/{id}/documents/submitted/{kind} {version_id | null}` confirms or corrects later (submitted
  applications only, 409 while preparing; status never changes). Newer versions, masters, revisions and downloads never
  move a record. `GET …/documents/submitted`: per kind confirmed, else **unconfirmed** with the latest available version
  proposed (`basis`: the selection, else the newest version of the application's own documents, else the master's latest
  version; none = nothing to propose), plus `choices` (the application's documents newest first, then the library,
  master first). Existing applications start unconfirmed (no data migration).
- **Mark as applied** (`MarkApplied`, with `applicationId` for drafts): "Résumé sent" / "Cover letter sent" selects,
  prefilled with the proposal; options = every choice, "None was sent", "Decide later" (= left out). Without a draft
  (Saved jobs, Record application) nothing changes. After marking applied from the workspace, the tracking page opens.
- **Tracking page** `/applications/:applicationId` (`pages/SubmittedApplicationPage.tsx`; a Preparing application
  redirects to its workspace): company, title, status, submission date, original posting link; **Where it stands**
  (from linked conversations only: needs action / reply sent with a task open / to check, waiting for the employer
  since the last message, interviews and deadlines as written, follow-up date (overdue flagged)); **Application record**
  (status, dates, follow-up, notes; Edit = the existing `EditApplicationForm`, manual only); **Documents sent**
  (Confirmed / Unconfirmed, title, version, format, date, why proposed; Preview PDF (pdf.js `PdfPages` from the exact
  bytes), Download, Confirm, Choose another / Correct incl. "None was sent"); **Email** (`GET /api/gmail/conversations?
  job_id=` = linked + suggested for that job; each with the shared `components/GmailConversation.tsx` (Phase 4 link
  line, suggestions, messages in and out, classification and state corrections); "Possible matches"; **Link another
  conversation** = text search `?q=` (subject, excerpt, counterpart; in-memory over decrypted conversations) then link
  to this job); collapsed job description; a quiet **Résumé workspace** link (drafts, cover letter, conversation and
  revision history stay at `/applications/drafts/:id`, read-only once submitted).
- Links: Applications → Submitted "Open", Saved jobs "View application", Gmail settings' linked submitted applications
  and the workspace's submitted notice go to the tracking page. Demo: no recorded documents, no Gmail.
- Tests: `backend/tests/test_submitted_documents.py` (pinning at submission, newer versions/masters, deletion refused,
  proposal order, confirm/correct, refusals and rollback, submission without documents), the job/text filters in
  `test_gmail_matching.py`, `frontend/src/test/submittedApplication.test.tsx`, updated links in
  `applicationWorkflow.test.tsx` / `gmailSettings.test.tsx`.

**Phase 6 — action-oriented Dashboard** (no migration; completes the Gmail plan):
- **Order** (`pages/DashboardPage.tsx`): Needs your attention · Upcoming interviews and follow-ups · Waiting for employer ·
  Recruiter outreach · Recent application activity · To review · Job search and preparation (the former next steps:
  résumé states, learned details, saved jobs not started, new preference matches, totals, Add job / Discover jobs).
  Empty email sections are hidden (attention and upcoming say so instead); lists show 5, then "Show all N".
- **One section per conversation** (`pages/dashboardSections.ts`, fixed rules on the stored state/category, your
  corrections included): handled / dismissed = none; uncertain = To review; outreach with no linked application (a
  saved lead may be linked) = Recruiter outreach; needs_action = attention (offers, interviews, assessments, requests,
  follow-ups first, then soonest deadline); reply_sent = upcoming when dated, else attention; upcoming = upcoming;
  waiting_for_employer = waiting (longest first); informational = activity when its last message is within 30 days.
  Upcoming also holds the follow-up dates you set on active submitted applications (overdue flagged), soonest first;
  they're no longer repeated under job search.
- **Each item:** employer and position from its link (else "From <sender>"), the required action in words, the date
  (interview time or "time not stated", deadline "as stated" or "computed from the message date", "Deadline passed",
  waiting N days since your latest message = `replied_at`, new on conversation reads), subject, excerpt (clipped), the
  deadline wording as written, Spam warning, Open application (tracking page / workspace / saved lead) and Open in Gmail.
  **Review** expands the shared `components/GmailConversation.tsx` (link / unlink / suggestions, save as job lead,
  state and message corrections, mark handled / dismiss). A note says the sorting is rule-based: open the email to
  confirm. Gmail not connected or not started: one notice with a link to Gmail settings; the rest of the page works.
- Reads `GET /api/gmail/conversations` (open states, `limit` 200, most urgent first) once per visit; no polling, no
  sending, no model calls, no status or document changes. Demo: no Gmail.
- Tests: `frontend/src/test/dashboard.test.tsx` (section rules, every section, long lists, not connected), updated
  `pages.test.tsx`; `replied_at` in `test_gmail_matching.py`.

- Do not start Stage 2D or implement assisted autofill, AI resume generation, cover letters, browser extensions/automation, or automatic application submission without an explicit new phase prompt.

## Workflow with Claude Code / Ponytail / Graphify
- For multi-file work, propose a concise plan, then implement only the accepted phase.
- Use Ponytail to reduce needless complexity but never remove security checks, tests, migrations, or data safeguards.
- Use Graphify for repository exploration when the codebase has grown enough to benefit. Do not spend setup effort building a graph of an empty repo.
- If requirements conflict, explain the trade-off before changing architecture.

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

Rules:
- When graphify-out/graph.json exists, run `graphify query "<question>"` before your first grep, search or source-file read for a codebase question, and put this rule in every subagent prompt that explores code. Read raw files only for lines the graph or an earlier read already located. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. When the answer is under a Markdown heading, `graphify section "<heading>"` prints that section's text, so the .md need not be opened. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
- A committed graphify-out/graph.json is rewritten whole on every build, so a large diff to it in a pull request is expected. Do not flag it as churn or suggest skipping the graph rebuild or its hooks.
