# CareerOps — Claude Code project instructions

## Purpose
CareerOps is a local-first, Dockerized job-application tracker that will progressively add AI-assisted job discovery, matching, and operational monitoring. The full app is private and runs locally; a safe, static React demo using synthetic data will be deployed publicly for portfolio viewers.

## Read first
- `docs/PROJECT_SPEC.md`: goals, scope, architecture, invariants, data model, roadmap.
- `docs/PHASE_01_PROMPT.md`: the original Phase 1 task (completed). The current state is under "Current functionality" below; do not silently implement later phases.
- The documentation index below: read the row for the feature you are about to change, not all of them.

## Documentation index
These are **not** loaded automatically (don't `@`-import them). Read one before working on its area; paths are plain text on purpose.

| Before working on | Read |
|---|---|
| Documents, uploads, versions, selections, application copies, deleting drafts that own documents | `docs/features/documents.md` |
| My Profile, projects, snapshots, "Requirements to Verify", detailed experience entries | `docs/features/applicant-profile.md` |
| Résumé drafts: evidence and fact ids, checks, editor, approval, provenance, renderers v1-v3 | `docs/features/resume-drafts.md` |
| Résumé prompts or generation quality | `docs/history/resume-prompt-history.md`, `docs/benchmarks/phase4-interview-first.md`, `docs/benchmarks/phase5-hiring-review.md` |
| Choosing or benchmarking a model; OpenRouter key setup and routing | `docs/benchmarks/2D3A-local-resume-models.md` |
| Career assistant chat, conversational memory, background preparation | `docs/features/career-assistant.md` |
| Role eligibility, discovery inbox, employer catalog | `docs/features/job-discovery.md` (includes operating instructions) |
| AI matching (legacy, opt-in), its queue | `docs/features/ai-matching.md`, `docs/design/2D8-matching-audit.md`, `docs/design/2D9-discovery-matching-audit.md` |
| Sign in with ChatGPT / plan usage | `docs/design/chatgpt-subscription-provider.md` |
| Revision and section-rewrite ideas (design only, partly overtaken by the assistant's revisions) | `docs/design/2D7-resume-revisions.md` |
| Dashboard, employer email cards, hiding, reply detection, completed or repeated tasks | `docs/features/dashboard-email.md` |
| Application automation (prototype only): rules, validation, overrides, security findings, production requirements | `docs/design/application-automation.md` |
| Core API endpoints | `docs/development/api.md` |
| Setup, commands, backup and restore | `README.md` (public: keep it accurate, professional and free of personal data) |
| Known inconsistencies and deferred fixes | `docs/development/maintenance-backlog.md` |
| What this file used to contain and where it went | `docs/history/claude-md-reorganization.md` |

Cover letters, Gmail, submitted-application tracking and the current résumé preparation are described in this file.

## Documentation maintenance
- This file is the central instruction file: rules, invariants, current state, index. It is not a changelog.
- After a change, **update the relevant feature document** (or create one under `docs/features/` and add it to the index). Don't append implementation reports, phase summaries, test results or run statistics here.
- Change this file only when a rule, an invariant, a default or version, the architecture, the workflow, a known limitation or the index changes. Edit the existing statement in place; don't add a newer one that contradicts it.
- Superseded behavior goes to `docs/history/` when its reasoning still matters; otherwise Git history is enough.
- Keep each fact in one place and link to it. Keep this file under about 120,000 characters (hard limit 150,000); when it grows past that, move feature detail out, not rules.

## Stack and architecture
- Backend: Python 3.12+, FastAPI, Pydantic, SQLAlchemy 2, Alembic, psycopg.
- Database: PostgreSQL 17 in Docker with a named persistent volume.
- Frontend: React + TypeScript + Vite. Share components between live and demo adapters.
- Agents: explicit Python tool loop and an interchangeable OpenAI-compatible LLM provider.
- Operations (later): integrate the existing standalone Node/Express Incident Monitoring System through HTTP; don't copy its code into this repo.
- Dev environment: WSL Linux, Docker Desktop with WSL integration, Bash, Git, VS Code. Do not require PowerShell.

Repository layout:
```
compose.yaml, compose.gpu.yaml   db (postgres:17), api, web, optional ollama (profile local-ai)
scripts/                         start, stop, test, backup, restore, verify_backup, migrate, scratch
backend/app/api/                 route handlers
backend/app/services/            business logic, workers, renderers; resume/ = resume import parser
backend/app/agent/               model providers, prompts, schemas, checks, OAuth clients, Gmail API client
backend/app/seed/                curated employers
backend/app/{config,db,db_guard,main,models,schemas}.py
backend/alembic/versions/        migrations (0001-0044)
backend/scripts/                 maintenance and benchmark commands (python -m scripts.<name>)
backend/tests/                   pytest
frontend/src/                    pages/, components/, api/ (live adapter), demo/ (offline adapter), test/ (Vitest)
docs/                            features/, development/, design/, benchmarks/, history/
```

## Non-negotiable correctness and safety
- Never treat a container filesystem as durable storage; use named Docker volumes for the database.
- Never run `docker compose down -v`, `docker volume prune`, or destructive SQL without explicit user approval.
- **Live schema changes and rehearsals** (`app/db_guard.py`, enforced in `alembic/env.py`):
  - The live schema changes only through `./scripts/start.sh` (→ `scripts/migrate.sh`: verified backup, rehearsal on the restored copy, then the migration), and only when the user has approved the deployment. Never run `alembic upgrade`, `downgrade` or `stamp` on it directly, never set `LIVE_MIGRATION` by hand, never weaken the guard. A live downgrade needs the user's explicit approval.
  - Rehearse migrations and run destructive checks only with `./scripts/scratch.sh create|run|drop careerops_regress_<name>` (or in pytest, on its own scratch databases). Code that writes to a scratch database calls `db_guard.require_scratch` first: the server's `current_database()` decides, never a variable or a URL. Live, unrecognized or mismatched = refused.
  - CareerOps reads `POSTGRES_DB` and ignores `DATABASE_URL`. `docker compose run api <command>` runs the entrypoint first; use `--entrypoint`.
  - Backups leave out Gmail data, so a migration that rewrites or drops `gmail_*` data needs its own safeguard, agreed with the user first.
- Backups are separate from persistence. Include a tested `pg_dump` / restore process before real personal data is imported.
- Persist all application records and, later, agent execution/checkpoint data in PostgreSQL.
- Keep secrets in ignored `.env` or secret stores; commit `.env.example` only.
- An application is marked `applied` only after user-confirmed submission or verifiable confirmation. Discovery, draft generation, and clicking an apply link do not count.
- AI agents may suggest or draft actions but cannot submit applications, send external messages, or delete data without explicit approval and authorization.
- Do not scrape websites in violation of restrictions. Prefer permitted job feeds or official APIs.
- The public demo must not require a real backend or paid LLM API. Only synthetic records and clearly labeled prerecorded traces are public; no personal data, credentials, or production database copies.
- Use deterministic code for deduplication, validation, cost limits, and retries; the LLM must not control those policies.
- No authentication: any program on this computer can read the profile through 127.0.0.1. Every API route refuses Host headers other than `localhost` / `127.0.0.1` (any port) with 400 (`TrustedHostMiddleware` in `app/main.py`, DNS-rebinding protection); the Vite proxy uses `changeOrigin: false` so the browser's Host reaches the API. Every request, reads included, also needs `X-CareerOps-Request: 1` and is refused (403) with a foreign, `null` or malformed Origin or `Sec-Fetch-Site` other than `same-origin` (`CrossSiteRequestMiddleware`; the live adapter's `request()` sends the header, local scripts and curl must too). The only exceptions are GET on `PUBLIC_PATHS` (health, OAuth callbacks; the API's description only with `API_DOCS_ENABLED=true`, a development-only option, off by default because `/docs` and `/redoc` run scripts from an outside server): adding one is a security decision, never for application data. So the frontend never links to an `/api` address; it fetches and uses a blob. WebSockets are refused. This doesn't stop an extension working inside an open CareerOps page, one that rewrites headers, or other local programs. Vite `cors: false` (its default approved other localhost origins). No OCR for scanned PDFs.

## Engineering conventions
- Prefer simple, maintainable solutions over speculative abstractions. Do not add services, caches, queues, or frameworks unless the phase requires them.
- Use Python type hints, Pydantic validation, SQLAlchemy 2 idioms, Alembic migrations, and pytest.
- Separate API handlers, persistence models, schemas, and service logic.
- Use explicit UTC timestamps in persistent records; return unambiguous ISO-8601 values.
- Protect inputs with validation and bound SQL parameters; avoid SQL string concatenation.
- Write meaningful tests for behavior and failure cases. Do not claim tests passed unless executed.
- Show commands run, tests/results, changed files, and a concise handoff after each task.
- Ask before adding any paid service or broadening scope materially.

## Git and approvals
- Create a dedicated `feature/`, `fix/` or `chore/` branch for each new task, with descriptive commits.
- Never commit without the user's explicit approval. Never push or merge without explicit approval; approval of one is not approval of the others.
- Never force push or delete branches without explicit authorization.
- Preserve unrelated uncommitted work.
- Before committing, scan the changes for credentials, personal information and other sensitive data. The GitHub repository is public. `.githooks/pre-commit` (README, "Secret check") does part of this; never bypass it with `--no-verify` without the user's approval.

## Testing
Judge the actual impact of a change, not its size, and test to match:

| Risk | Changes | Run |
|---|---|---|
| Low | Documentation, styling, wording, isolated UI | Relevant focused tests and applicable validation; no full suites |
| Medium | Individual features, isolated backend logic, existing API integrations | Focused tests and the relevant regression suites; frontend type check and production build when applicable |
| High | Authentication, security, privacy, migrations, shared services, AI providers, spending controls, background workers, data integrity | Comprehensive regression testing and the full affected application suites; verify backward compatibility and data preservation |

- Add a meaningful regression test for every bug fixed. Never weaken a test to make a change pass.
- Use mocked providers and fictional data by default. Never make real AI inference calls without explicit authorization.
- During development prefer focused tests; don't run expensive full suites repeatedly.
- Report what was tested and what was not.
- Backend: `./scripts/test.sh [pytest args]` runs pytest in the running API container against the separate `careerops_test` database; the suite refuses the development database's name. Frontend: `cd frontend && npm test`; type check and production build: `npm run build`.
- Tests must never reach outside services or use real credentials: conftest refuses non-local connections through `agent/bounded_http` (OpenAI, Google), clears the developer's AI, ChatGPT and Gmail settings, and turns the background workers off. Other providers are mocked by the tests themselves.
- Restored copies for real-model or migration checks use their own scratch databases (`careerops_bench_*`, `careerops_regress*`, `careerops_backupcheck_*`), never development data. Case files that name real applications stay outside the repository.
- Frontend `testTimeout` is 20 s and `asyncUtilTimeout` 5 s because failures were time limits under CPU load, not wrong behavior.
- Earlier prompts, schemas and renderers are pinned by hash or byte-identical output: change behavior through a new version, never by editing an old one.
- Examples in prompts, and new fixtures, describe made-up people, employers and accomplishments, never the user's own career (`test_prompt_examples.py`).

## Current functionality

Phases 1–4B and application-workflow Stages 1, 2A, 2A.1 and 2B are complete: tracker foundation, applications and Excel export, React dashboard with offline demo, optional AI job matching (local Ollama or an OpenAI-compatible provider), and **Phase 4B employer-sourced job discovery** (migrations up to 0012).
Since then: document library, AI résumé drafts, professional knowledge, Career assistant, cover letters, discovery expansion, ChatGPT plan provider, Gmail (Phases 1-6) and submitted-application tracking (migrations up to 0044).

**Current versions** (what new work records; stored drafts always keep their own version for reading, checks and rendering):

| What | Version |
|---|---|
| Résumé generation / revision / correction | `resume-draft-v13` / `resume-revise-v7` / `resume-correct-v2` (= v12 / revise-v6 / correct-v1 with made-up examples) |
| Résumé renderer | `resume-render-v4` for v10+ and revise-v4+; v7-v9 and revise-v1..v3 use v3; v5/v6 use v2; v2-v4 use v1 |
| Independent résumé review | `resume-review-v1`, off (`AUTOMATIC_REVIEW = False`) |
| Career assistant chat | `assistant-chat-v9` (v8 with made-up examples) |
| Cover letter | `cover-letter-v1` / `cover-letter-revise-v1`, `cover-letter-render-v1` |
| Matching | `job-match-v4`; roles `roles-v1`; requirements `requirements-v1`; Gmail `RULE_VERSION` 3 |

Under "Résumé engine and Career assistant" the sections are in the order they were built: where an earlier one names another version as the default, or describes behavior a later one changes (for example the consultation, removed in Phase 3), the table and the later section win.

### Job discovery

Phase 4B, as built:
- Job discovery imports postings from employers' own ATS boards (Greenhouse, Lever, Lever EU, Ashby; SmartRecruiters and Workable since the discovery expansion) through their official public APIs. A board is imported only after **ownership** is verified: the employer's official site (verified domain or a user-approved careers domain) names it, or the user confirmed it, and the provider's own board name / JSON-LD hiring organization doesn't contradict it.
- Company registry (curated seed + manual + discovered), career-source discovery (homepage → careers page → own scripts, JSON-LD, sitemap; bounded standard and per-company deep scans; SSRF-safe pinned fetches; robots.txt honoured), unsupported platforms recorded (Workday, iCIMS, Oracle, Phenom, Eightfold…), domain/careers-domain changes only on user approval, evidence-based company merges.
- Discovery generations (archive without deleting), deduplication across sources, non-vacancy exclusion (interest forms / talent pools), board roles (general vs talent pool), closed-posting tracking (2 complete syncs + 12 h), Save / Pass / Later / Restore / Unsave (never creates or changes applications).
- Background sync worker in the API process over a PostgreSQL task queue: every eligible board synced on Run discovery and every 24 h (configurable, can be disabled), fair overdue-first order, backoff, per-host rate limits, SKIP LOCKED claiming, restart recovery.
- Himalayas and JSearch remain optional and off by default.

Known limitations / not started:
- **Workday ingestion is not implemented.** A sitemap + schema.org JobPosting approach looks technically feasible, but the applicable terms and permission for automated retrieval must be clarified first. A Workday board can be recorded (ownership verified) with ingestion disabled.
- iCIMS, Oracle Recruiting, Phenom, Eightfold and similar platforms are recorded but not supported; companies with no verified domain need one entered manually (no search provider).

**Role eligibility and review inbox** (details: `docs/features/job-discovery.md`):
- `services/role_eligibility.classify` (deterministic, no AI) answers "is this an occupation you pursue?" as eligible / excluded / unclear. It is separate from preference fit (`filter_result`) and never affected by location, workplace, seniority or salary. Unclear jobs stay visible; nothing is deleted.
- Job Discovery hides excluded occupations by default, before paging, so the list and summary agree. A re-posted job keeps your Save / Ignore / Later decision.
- **Discovery never queues AI matching**: not on Run discovery, scheduled syncs, page loads or startup.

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

### Legacy AI matching (opt-in)

Off by default; how to enable it is under "Frontend simplification". Details: `docs/features/ai-matching.md`. Rules that hold if it is touched:
- It reads My Profile (`profile_evidence.current_evidence`, the same evidence as résumé generation), never a pasted résumé; `PUT /api/profile` is retired (410). No contact details are sent.
- Every evidence quote must appear verbatim in one statement or record; a skill that is only listed is at most a partial match; no years are computed from dates; say "not shown", never "lacks".
- The queue runs local endpoints only (`is_local`), one assessment per posting identity, within the daily limit and lease. The worker processes queued work but never enqueues.
- Old assessments are never converted or deleted: they read as historical or stale. The model never decides the policy: `fit_problems` refuses a contradictory classification but never picks one.

### Applications and My Profile

Application workflow (branch `feature/application-workflow`, migrations 0013–0016), as built:
- **Stage 1 — application drafts:** "Start application" on a saved job creates (or reopens) one `preparing` draft and opens its Preparation page. Drafts have no submission date and never count as Applied; Unsave keeps drafts.
- **Stage 2A — Applicant Profile** (`/profile`, API `/api/applicant-profile`; `/api/profile` was the AI-matching résumé: read-only history now): single-row profile (id = 1) with contact details, links, education, employment, skills and common application questions (tri-state, never defaulted). Completeness indicator (X of 6). The live profile starts empty; nothing is inferred.
- **Stage 2A.1 — resume import:** PDF (pypdf) or DOCX (stdlib zip/XML) parsed locally by a deterministic rule-based parser in an isolated, time/memory-limited child process; no AI, no network, file never stored or logged. Preview returns suggestions with source evidence and "needs review" flags compared against the saved profile; only `POST /resume/import` writes, all-or-nothing, with an idempotency key (`applicant_profile_imports`). Common application questions are never imported. Upload limit `RESUME_MAX_BYTES` (5 MiB). `ResumeParser` is the seam for a future AI-assisted parser.

- **My Profile is the single source** (2B, 2D.0, 2D.6B-2D.8A; details: `docs/features/applicant-profile.md`):
  - Generation captures the latest saved My Profile under the shared profile lock (every profile write takes it exclusively) before the model call. That evidence is frozen with the draft: later profile edits never change existing drafts, approvals or documents.
  - Each application's own copy (`application_applicant_info`, `/applicant-info` API) stays for compatibility and history; nothing in the UI edits it. It is read-only once submitted.
  - Projects carry their own technologies; `repository_url` and `demo_url` are separate from the unlabelled `url`, which is never assumed to be a repository. No automatic project extraction from a résumé.
  - "Requirements to Verify" describe the evidence, never the applicant, and are never written onto a résumé. Durations are lower bounds; a technology's duration is never read from job dates.
  - "Add my experience" stores the text as written (`applicant_evidence_entries`), after a preview and confirmation. The job requirement is metadata, never evidence. Skills are never added automatically.

- `scripts/delete_drafts.py`: deletes named Preparing drafts only (dry run by default; refuses submitted applications).

**Career assistant, Stage 1 — professional knowledge foundation** (branch `feature/professional-knowledge`, migration
0030):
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
  group, derived `skills` = explicit + named in the text).
- **Evidence:** `current_evidence` = snapshot identity fields + `evidence_items` (`build_evidence(..., items=)`): the same
  fact ids/kinds/texts/groups as parsing the rendered text, with `source` "statement:<id>" / "context:<id>". Learning
  and education statements are stored but not resume or matching evidence yet. Stored drafts, approvals, documents and
  application snapshots are unchanged. Migration 0030 parses descriptions with the same rules (the first migration that
  imports app code: `parse`, `split_statements`, `render_items`), adds entry statements at the end of their group
  (exact duplicates skipped), and was checked on a restored copy and live: evidence and matching fingerprint identical,
  downgrade/upgrade round trip identical.

**Mark as applied (no backend change):** `pages/MarkApplied.tsx` on Preparing drafts in Saved Jobs and on the
Preparation page: an inline confirmation (`role="dialog"`) with the application date (today by default; not in the
future) calls the existing confirmed submission `POST /api/applications {job_id, submission_confirmed: true,
applied_date}`, which turns the draft row into the Applied record (same id; résumé drafts, conversation, preparation,
documents kept and read-only; a second submission is 409). No résumé or AI step is required.

### Documents (details: `docs/features/documents.md`)

- File bytes are in PostgreSQL (`document_files`, by SHA-256), so they are in every database backup. Versions are immutable, numbers are never reused, and a document always keeps its current version. Uploads are PDF/DOCX, validated by the server, within `DOCUMENT_MAX_BYTES` and the library quota.
- Lock order: master lock → application → document → versions → files (→ quota lock). The storage service never commits; callers own the transaction.
- One master per kind, library documents only. Selections are pinned to an exact version (at most one résumé and one cover letter per application), record **intent** only, and are never made, moved or cleared automatically.
- Deletion is refused for a master, a selected version or document, or one recorded as sent. Shared bytes go only when nothing uses them.
- Only Preparing drafts can be deleted; submitted applications are a record (409, status checked under the row lock). If a draft owns documents, the caller must choose `documents=keep|delete`.
- Documents of a submitted application can't be renamed, versioned or deleted. An application's copies never change their library source, and other applications' documents are never used.
- `backup.sh` checks the archive before renaming it (mode 600). `restore.sh` refuses existing or system scratch targets, restores in one transaction and always restarts the API after a live restore. `verify_backup.sh` proves the round trip with synthetic data only.

### AI providers and spending

- **2D.1 — AI provider and cost foundation (backend only):** generation models are a server-side allowlist (`GENERATION_MODELS` = `ollama:<model>` / `openrouter:<vendor/model>`; clients pick by id only; base URLs fixed: `GENERATION_OLLAMA_BASE_URL`, `https://openrouter.ai/api/v1`); no paid model is ever the implicit default. `OPENROUTER_API_KEY` is optional (local-only works without it) and never logged or returned. The existing `OpenAICompatibleProvider` gained optional tools, `response_format`, server-chosen extra fields, `usage.cost` / `finish_reason` / `id` parsing, errors inside 200 responses, and HTTP-error `reason`s (auth, credits, spending_limit via `metadata.limit_source` on 402 or 403, rate_limited, no_provider, timeout); matching keeps `kind="provider_http_error"`. Prices come from OpenRouter's public `/models` (`agent/pricing.py`, cached 1 h, missing/invalid price → refused). `services/ai_usage.metered_completion` is the only way to call a generation model: reserve (advisory lock `BUDGET_LOCK`, worst case = prompt estimate at 2 bytes/token + every `max_tokens` output token, incl. reasoning; per-generation cap across an `operation_id`; monthly UTC budget) → call (no DB connection; OpenRouter `provider: {data_collection: deny, require_parameters: true, max_price, zdr?}`, no model fallback) → settle (reported cost replaces the reservation; uncertain outcomes stay charged at the estimate; only pre-inference refusals 400/401/402/403/404/413/422/429/503 release it; stale reservations swept after 1 h). Ledger = `agent_runs` (migration 0019: `operation_id`, `cost_status` none/reserved/reported/assumed, `estimated_cost_usd`, `reported_cost_usd`, `provider_request_id`, consistency CHECKs). Matching's daily limit counts `kind = 'job_match'` only. `GET /api/ai/generation`: models, budget (estimates), privacy disclosure; no secrets. The only hard spending cap is the OpenRouter key's own limit.

### Résumé engine and Career assistant

**Drafts, evidence and checks** (details: `docs/features/resume-drafts.md`, `docs/history/resume-prompt-history.md`):
- The model returns wording with cited fact ids only. Employers, titles, dates and schools always come from the recorded evidence (`agent/resume_facts`), never from the model. Contact details and application answers are never in the evidence or the prompt.
- Rules the prompts and checks enforce:
  - no unknown or context-only citations;
  - no number the cited facts or record dates don't state (unit-aware);
  - no fact credited across jobs, projects or client groups;
  - no technology claim from a job's technology list or the global skills alone;
  - leadership wording only with that kind of evidence.
- The checks are **advisory** to the applicant: they never refuse an approval or a download, and passing them is never called "accurate". They are re-run on read; the stored report stays as saved.
- `evidence`, `generated` and identity are immutable (DB trigger); only `content` is edited, with `version` for concurrency (409 keeps the edits). One generating draft per application and kind; idempotency keys; drafts interrupted by a restart become failed.
- `agent/resume_versions.py` dispatches by the draft's recorded `prompt_version`. New behavior = a new version; `resume_draft.PROMPT_VERSION` stays v4's own.
- Technology names: ambiguous ones (Express, Spring, Rust…) match only as written, or in technical context for names the applicant lists. "containerized" alone isn't Docker. OpenShift is in the vocabulary: it was once wrongly flagged.
- Approval is automatic on download: it freezes content, evidence and contact header, insert-only. Rendering is byte-reproducible per approval, format and renderer; provenance (fingerprint, model, prompt) is insert-only. Nothing is truncated and no unsupported character is dropped silently. The PDF preview is byte-identical to the download.
- A generated document is never selected or made master automatically.
- `services/resume_baseline` sends the master résumé as the original, with header, emails, phones, URLs and the applicant's name redacted; it is frozen with the draft.
- A full-draft self-review in the model's reasoning once used the whole output limit and truncated answers: keep reasoning bounded.

**Conversations, memory and background preparation** (details: `docs/features/career-assistant.md`):
- One conversation per application (deleted with it). The applicant's message is saved before the model call and kept if the call fails; no transaction is open during a call.
- The assistant is an advocate/coach, not a screening system: it never invents experience, treats the posting as untrusted, gets no contact details, and can't edit the résumé or profile itself.
- `resume_preparations` is one row per application, separate from the application's status. Workers claim with SKIP LOCKED; one that lost its claim stores nothing. Work is never duplicated while queued or running.
- Memory saves only what the applicant wrote: facts with other numbers or too many other words are dropped, as are duplicates. Clear additions are saved automatically; conflicts, uncertain wording and unknown records wait for a decision. Every save can be undone, and statements outlive the conversation.
- Projects are created only when the applicant named them; links, years and technologies are kept only if they wrote them. The reply never claims something was saved.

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

**Résumé quality, Stage A — revisions, source hierarchy, v8 prompt, preferences** (migration 0034):
- **Requests are durable and ordered:** `resume_preparations.requests` (JSONB list of `{verbatim, instruction,
  checklist, message_id, at}`); `request()` always appends; a claim snapshots them; `_finish(consumed=True)` removes
  only the claimed ones after a successful revision, and requests that arrived meanwhile queue the next `revise`
  (`RESUME_WAKE`). Failures and restarts keep them; Retry revises the current résumé with them (`pending_requests`).
- **Prompts:** `resume-draft-v8` (the default at that stage) and `resume-revise-v2` (`SYSTEM_PROMPT_V8` + revision rules), v5 family,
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

**Pending changes and models by task** (migration 0036; the consultation it introduced was removed in Phase 3; full text: `docs/history/resume-prompt-history.md`):
- `GENERATION_WRITER_MODEL` (generation, revision, correction, cover letters) and `GENERATION_ASSISTANT_MODEL` (conversation), each one of `GENERATION_MODELS`: `GenerationSettings.model_for(task, requested)`.
- A change asked for in the chat is recorded in Pending changes and starts nothing. "Generate updated résumé", or an explicit "apply them now", applies all of them in one revision. `DELETE …/resume-preparation/requests/{id}` removes one (409 while a running revision applies it).
- Manual edits re-render the preview and page count; they never call a model.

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
- **Activation by version:** from this phase drafts recorded `resume-draft-v10` and revisions `resume-revise-v4` (later versions keep this renderer) (v9 / revise-v3's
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
- **New defaults** (until Phase 5's v12 / revise-v6)**:** `resume-draft-v11` (`resume_versions.PROMPT_VERSION`) and `resume-revise-v5`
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
  - no standalone generic duties; consolidate same-group facts; real technology named (a platform is never relabelled to
    match the posting);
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

### ChatGPT plan provider

**Sign in with ChatGPT — account connection and subscription provider** (branch `feature/chatgpt-subscription-provider`,
no migration; design, privacy questions and limits: `docs/design/chatgpt-subscription-provider.md`):
- **Applicant-data gate:** `CHATGPT_APPLICANT_DATA_ENABLED` (committed default false). Until it is set,
  `ai_usage.metered_completion` refuses every `chatgpt:` call before reserving or sending, even with an injected
  provider. OpenAI doesn't document plan-usage retention or training; `store: false` is not zero retention. Turning it on is
  the operator's one-time authorization: never add per-request prompts.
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
- **Reference configuration** (an example, not a committed default): writer `chatgpt:gpt-6.2-sol` (medium), assistant `chatgpt:gpt-6-luna` (low); OpenRouter models stay
  allowlisted as explicit alternatives; `GENERATION_DEFAULT_MODEL` unchanged.
- Tests: `backend/tests/test_chatgpt_subscription.py` (mocked OpenAI and pure-Python RSA keys),
  `test_chatgpt_deadline.py` (real sockets: a local TLS server with an openssl-made certificate stalls or trickles at
  each phase), `test_chatgpt_workflows.py` (generation, revision, correction, assistant, exhaustion, deadline,
  ceiling through the real provider and a mocked OpenAI), `frontend/src/test/aiSettings.test.tsx`. conftest's
  `_no_real_openai` refuses any transport connection to a non-local host.

### Cover letters

**Cover letters** (migration 0038):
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

### Gmail, submitted applications and Dashboard

**Gmail integration, Phase 1 — read-only connection** (branch `feature/gmail-integration`, no migration):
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

**Gmail integration, Phase 3 — classification and communication tracking** (migration 0041):
- **Fixed rules, no AI** (`services/gmail_tracking.py`, `RULE_VERSION`; version 3's additions: `docs/features/dashboard-email.md`): categories offer / interview / assessment /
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
  request (outreach, scheduling) = **waiting_for_employer**. No request: the applicant wrote last = waiting only
  if they asked something or wrote first; no recognized signal and the applicant hasn't written in it = **uncertain** (kept for review, whoever sent it); else
  **informational**. A rejection voids earlier
  requests. A future interview or deadline makes waiting / informational **upcoming** (back to informational once
  past). **handled** / **dismissed** are set only by the applicant and hold until a newer incoming message. An
  assessment counts as completed only on an explicit confirmation; application statuses never change.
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

**Gmail integration, Phase 4 — matching to applications and jobs, corrections** (migration 0042):
- **Links are per conversation** (`gmail_thread_links`): a target is a saved job (`job_id`: its application, if any,
  follows from the job) or a discovered posting (`discovered_job_id`, the duplicate group's root). Status linked (at
  most one per conversation) / suggested (automatic only) / rejected (the applicant's only); source auto / manual;
  `evidence` codes. CASCADE with the conversation, job or posting. A posting saved later moves its rows to the saved
  job (`_resolve`). Nothing here creates or changes an application, job or posting.
- **References** (`gmail_matching.references`, kept encrypted in the message content as `refs`, never shown):
  job-posting URLs from the text and `<a href>` links (`gmail_content._parse`; host without www + path, only `gh_jid`
  kept; nothing whose address names unsubscribe/token/login/tracking/redirect or whose query carries a personal
  parameter), and requisition ids stated with a label ("Job ID: R-12345", "Req #…") or in a known shape (JR/REQ/R-
  digits). When the rules change, stored messages are reclassified from what was kept (these references included),
  never read from Gmail again.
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
  `test_gmail_sync.py` (matching in a run, linked kept by retention),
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

**Dashboard and employer email** (migration 0044; details: `docs/features/dashboard-email.md`). Rules that hold:
- Employer email first, then the job search. Each conversation is in at most one section, with direct actions on its card
  (Open in Gmail, link / save as lead or view, Hide). Handling, dismissing and corrections stay in Gmail settings and on
  the submitted-application page.
- **Hide** affects only the Dashboard (never state, links, retention or Gmail) until a newer incoming message.
- The Dashboard never starts a Gmail sync; it re-reads CareerOps' own data when a sync has finished or the tab is
  returned to.
- Requests are completed or merged only on strong evidence (`services/gmail_tasks`: a stated posting id, the linked job);
  an employer, sender or Gmail conversation in common is never enough. Uncertain cases stay open with a hint.
- Dates: use `frontend/src/dates.ts` only (calendar dates are never shifted; invalid = "Date unavailable").

## Outstanding priorities and boundaries
- Not implemented: Workday ingestion (terms and permission must be clarified first); iCIMS, Oracle, Phenom, Eightfold and similar platforms; OCR for scanned PDFs; authentication; public deployment of the demo; incident-monitor integration; section rewriting (`docs/design/2D7-resume-revisions.md`).
- **Not authorized:** automatic application submission, and browser automation, extensions or autofill in the application itself. Each needs the user's separate, explicit authorization before any implementation. New phases also start only on an explicit request. `prototypes/` holds isolated feasibility work: never connect it to CareerOps' API, database or personal data, and don't develop it further without a request.
- API reads are protected (Phase 1A), but no extension is connected to CareerOps: that needs its own restricted routes and credentials (Phase 2B in `docs/design/application-automation.md`).
- Maintenance backlog (known inconsistencies, not yet fixed): `docs/development/maintenance-backlog.md`.

## Workflow with Claude Code / Ponytail / Graphify
- For multi-file work, propose a concise plan, then implement only the accepted phase.
- Use Ponytail to reduce needless complexity but never remove security checks, tests, migrations, or data safeguards.
- Use Graphify for repository exploration when the codebase has grown enough to benefit. Do not spend setup effort building a graph of an empty repo.
- If requirements conflict, explain the trade-off before changing architecture.

## graphify

Graphify is an optional local tool (README, "Graphify"); its skill and hooks are not in the repository. Where it is set up, graphify-out/ holds a knowledge graph with god nodes, community structure, and cross-file relationships.

Rules:
- When graphify-out/graph.json exists, run `graphify query "<question>"` before your first grep, search or source-file read for a codebase question, and put this rule in every subagent prompt that explores code. Read raw files only for lines the graph or an earlier read already located. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. When the answer is under a Markdown heading, `graphify section "<heading>"` prints that section's text, so the .md need not be opened. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
- `graphify-out/` is local output: Git ignores it and nothing in it is committed. A fresh clone has no graph until one is built (`/graphify`); without one, explore the code directly.
