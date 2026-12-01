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
- **Stage 2B — application-specific applicant information:** Start Application creates the draft and its own copy of My Profile in one transaction (`application_applicant_info`, one row per application: JSONB `snapshot` = `schemas.ApplicantSnapshot` schema_version 1, `version` for optimistic concurrency). Edited on the Preparation page via `/api/applications/{id}/applicant-info` (GET, PATCH, GET `/compare`, POST `/refresh`). Edits never touch My Profile or other applications; My Profile changes reach an application only through a selective, confirmed refresh (records matched by `source_id`; nothing removed automatically). Read-only once the application is submitted. Saves on the Preparation page are queued (one at a time, each with the latest version), so only a genuine change from another tab gets a 409. This snapshot is the input contract for later document generation and autofill.
- `scripts/delete_drafts.py`: deletes named Preparing drafts only (dry run by default; refuses submitted applications).
- No authentication: the profile is readable by anyone who can reach 127.0.0.1. Every API route refuses Host headers other than `localhost` / `127.0.0.1` (any port) with 400 (`TrustedHostMiddleware` in `app/main.py`, DNS-rebinding protection); the Vite proxy uses `changeOrigin: false` so the browser's Host reaches the API. Every POST/PUT/PATCH/DELETE also needs `X-CareerOps-Request: 1` and is refused (403) with a foreign, `null` or malformed Origin or `Sec-Fetch-Site` other than `same-origin` (`CrossSiteRequestMiddleware`, CSRF protection; the live adapter's `request()` sends the header, local scripts and curl must too). Vite `cors: false` (its default approved other localhost origins). No OCR for scanned PDFs.

Stage 2C — Document Library (in progress on `feature/document-library`): migration 0017 (`document_files` bytes in PostgreSQL addressed by SHA-256, `documents`, immutable `document_versions`, `application_document_selections`; constraints and triggers documented in `models.py`) and the internal storage service `app/services/document_storage.py` (store / read / delete_if_unreferenced / purge_unreferenced; never commits, callers own the transaction; inputs must already be validated), validation `app/services/document_validation.py` (reuses `resume/files.py` checks; `DOCUMENT_MAX_BYTES`, default 5 MiB) and the library quota `document_storage.store_within_quota` (`DOCUMENT_LIBRARY_MAX_BYTES`, default 250 MiB of unique stored bytes; concurrent uploads serialized by a transaction-level advisory lock; only stored files used by a version count). API `/api/documents` (2C.5A): POST upload (raw body, `?kind=`, percent-encoded `X-Document-Title` / `X-Document-Filename` headers so names never reach the access log), GET list, GET `/{id}`, GET `/versions/{id}/content` (attachment, nosniff, no-store, hash-checked). 2C.5B: POST `/{id}/versions` (same raw-body upload; next version number under the document's row lock; 409 if identical to the current version; earlier bytes may return as a new version) and PATCH `/{id}` JSON `{title?, is_master?}` (master: library documents only, replaces the previous master of that kind; master changes serialized by advisory lock `documents.MASTER_LOCK`, the partial unique index is the backstop). 2C.5C: DELETE `/{id}` (library documents only; refused while master or selected by an application; versions cascade; only that document's unshared bytes are removed via `delete_if_unreferenced`) and DELETE `/versions/{id}` (earlier versions only: the current one can't be deleted, so a document always has a version and numbers are never reused; refused if selected). Documents of a submitted (non-Preparing) application can't be renamed, versioned or deleted. Lock order: master lock → application → document → versions → files (→ quota lock); document changes read the owner unlocked first (ownership can only be cleared). Uploads require a binary content type. No application-document management or UI yet.
- **2C.6A — deleting an application:** only Preparing drafts can be deleted; submitted applications are a record and are refused (409, `SubmittedApplicationProtected`, status read under the row lock so a concurrent submission can't race it; the drafts script refuses them too). A draft that owns documents: `DELETE /api/applications/{id}?documents=delete|keep` (and `scripts/delete_drafts.py --documents delete|keep`); without a choice it's refused (409 / `DraftDeletionRefused`) and nothing changes. `delete` removes the application's selections, its own documents and their unshared bytes; `keep` detaches them into the library (never masters). One transaction (`documents.release_application_documents`). Applications without documents delete as before.
- **2C.6B.1 — document selection:** `GET /api/applications/{id}/documents` (selections + the application's own documents, metadata only), `PUT …/documents/selection/{kind}` `{version_id}` and `DELETE …/documents/selection/{kind}` (`app/services/application_documents.py`). At most one resume and one cover letter per application, pinned to an exact version of a library document or the application's own (never another application's; kind must match); master changes and newer versions never move a selection. Preparing only (409 once submitted; submission keeps the selection). Locks: application FOR UPDATE → the version's document FOR SHARE. A selection records the intended document, not what an employer received.
- **2C.6B.2 — application copies:** `POST /api/applications/{id}/documents` `{source_version_id}` copies an exact **library** version into a new document owned by that Preparing application (version 1, `source='copied'`, `copied_from_version_id`, same stored bytes: no new storage or quota). Never a master, never auto-selected; source untouched (copies of copies and other applications' documents refused, 409). Further versions use `/api/documents/{id}/versions` while Preparing. Deleting the source later clears `copied_from_version_id` (ON DELETE SET NULL); the copy's bytes stay.
- **2C.7 — backups:** document bytes are in PostgreSQL, so `scripts/backup.sh` (now: optional source db, `*.partial` then rename, archive read-back check, mode 600) already covers them. `scripts/restore.sh` refuses existing/system scratch targets, checks the archive first, restores with `--single-transaction --exit-on-error`, and always restarts the API after a live restore. `scripts/verify_backup.sh` (+ `backend/scripts/backup_check.py`, only `careerops_backupcheck_*` databases) verifies a full synthetic round trip.
- **2C.8A — Documents page** (`/documents`, `pages/DocumentsPage.tsx`): library list (title, kind, master badge, latest version, format, updated), per-document versions (number, format/size, file name, date, source) and exact-version downloads (server file name, object URL revoked); upload form (kind, title, PDF/DOCX ≤ 5 MB checked client-side, server authoritative; one upload at a time; never sets master). Live adapter sends the raw file with percent-encoded `X-Document-Title`/`X-Document-Filename` headers. Demo (`demo/documents.ts`): fictional metadata in memory, uploads never read the file, downloads are a text placeholder.
- **2C.8B — document management UI:** each row has Manage / Download; the Manage panel offers make/clear master (one per kind; shows which master it replaces), rename (title in the PATCH body), upload new version, the version history with Download and Delete (never for the current version), and a separate Delete document (disabled for the master until cleared; confirms first). The API stays authoritative: its 409s (selected by an application, identical version, master) are shown as-is. The demo simulates the same rules (a fictional application has selected the master resume's v1). No UI for application documents yet.

Later: AI-assisted resume and cover-letter drafting (Stage 2D).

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
