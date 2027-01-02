# CareerOps

A private, local-first workspace for running a job search: find openings on employers' own job boards, prepare tailored
résumés and cover letters grounded in your recorded experience, and track every application and employer reply in one place.

It is a full-stack application (React, FastAPI, PostgreSQL) that runs on your own machine with Docker. AI is optional and
bounded: the model drafts wording, while plain code controls facts, spending, retries and every state change.

> **Status:** in active development; used locally by a single user. There is no authentication and no hosted version, so
> it should not be exposed to a network. A static demo with fictional data can be built from this repository.

## What it does

| Area | What you get |
|---|---|
| **Job discovery** | Imports postings from employers' official ATS APIs, only after checking that a board belongs to the employer. Deduplication, closed-posting tracking, plain-rule preference filters, scheduled sync. |
| **Applications** | Saved jobs, drafts in preparation and confirmed submissions are kept distinct. Follow-ups, notes, Excel export, and the exact documents you confirm were sent. |
| **My Profile** | Structured experience, projects, skills and education as individual, correctable statements with history. Local résumé import (PDF/DOCX), with no AI involved. |
| **Résumé writing** | Tailored drafts in which each line cites recorded experience. Automatic checks, editing, revision history, and PDF/DOCX download. |
| **Career assistant** | A conversation per application that can record requested résumé changes and save new experience you describe, with undo. |
| **Cover letters** | Generated from the same evidence, then edited, revised and downloaded as PDF. |
| **Documents** | Versioned résumé and cover letter library stored in PostgreSQL. |
| **Employer email** | Optional read-only Gmail connection: recognizes employment messages with fixed rules, tracks what needs a reply, links conversations to applications. |
| **Dashboard** | What needs attention, upcoming interviews and follow-ups, who you're waiting on, and next steps. |

CareerOps never submits an application, sends email, or marks a job as applied by itself.

## Engineering highlights

- **Grounded generation.** The model returns wording plus the ids of the facts it used. Employers, titles, dates and
  schools come from stored records, never from the model. Deterministic checks flag unsupported numbers, technologies
  and leadership claims, and experience credited to the wrong job.
- **Bounded AI spending.** Models are a server-side allowlist. Metered cloud calls reserve their worst-case cost before
  dispatch, under a per-generation cap and a monthly budget. Résumé preparation is limited to four provider requests per
  operation, and that count survives restarts.
- **Durable background work without a broker.** Discovery sync and résumé preparation use PostgreSQL with
  `SKIP LOCKED` claiming, leases, backoff and crash recovery.
- **Reproducible documents.** Rendering is deterministic per format and template version, with insert-only provenance.
  The PDF preview matches the downloaded file byte for byte.
- **Privacy by default.** Ports bind to localhost, Host and cross-site request checks guard the API, and Gmail
  tokens and stored email content are encrypted at rest (AES-256-GCM).
- **Versioned prompts and templates.** Earlier drafts keep the prompt and renderer version they were created with, so
  improvements never change existing documents.

## Architecture

```
Browser ── React + TypeScript (Vite) ── /api ──► FastAPI ──► PostgreSQL 17 (named volume)
                                                   │
                                                   ├─ background workers: discovery sync, résumé preparation, Gmail sync
                                                   ├─ employer job-board APIs
                                                   ├─ AI provider (optional)
                                                   └─ Gmail API, read-only (optional)
```

| Layer | Technology |
|---|---|
| Backend | Python 3.12, FastAPI, Pydantic 2, SQLAlchemy 2, Alembic, psycopg 3 |
| Database | PostgreSQL 17 |
| Frontend | React 19, TypeScript, React Router 7, Vite, pdf.js |
| Documents | ReportLab (PDF), python-docx (DOCX), pypdf, openpyxl |
| Tests | pytest; Vitest and Testing Library |
| Runtime | Docker Compose, Bash scripts |

### Supported integrations

| Integration | Options | Needed? |
|---|---|---|
| Employer job boards | Greenhouse, Lever (US and EU), Ashby, SmartRecruiters, Workable | Built in, no key |
| Job feeds | Himalayas, JSearch (RapidAPI key) | Optional, off by default |
| AI for résumés, cover letters and the assistant | OpenRouter (API key), Sign in with ChatGPT (plan usage), Ollama (local) | Optional |
| Email | Gmail with the `gmail.readonly` scope, using your own Google OAuth client | Optional |

Workday, iCIMS, Oracle, Phenom, Eightfold and similar platforms are recognized but not imported.

## Getting started

**Requirements:** Bash on Linux, macOS or WSL, and Docker with Compose v2. No local Python is needed. Node.js is only
needed for frontend development, frontend tests and the demo build.

```bash
cp .env.example .env        # then set POSTGRES_PASSWORD
./scripts/start.sh          # builds, starts, waits until healthy
```

- Application: http://127.0.0.1:5173
- API reference: `docs/development/api.md` (the interactive pages are off by default)
- Health check: http://127.0.0.1:8000/health

Ports are bound to localhost; change `WEB_PORT` or `API_PORT` in `.env` if they're taken. A new database gets its schema
when the API starts; see [Schema changes](#schema-changes) for existing ones. To load the curated employer list (names and domains only, safe to re-run):

```bash
docker compose exec api python -m scripts.seed_companies
```

### Optional features

Everything else works without these. Each setting is explained in [`.env.example`](.env.example); keep real values in
`.env`, which Git ignores.

- **AI writing:** list the allowed models in `GENERATION_MODELS`, then set `OPENROUTER_API_KEY`, or connect an account on
  the AI settings page, or run a local model. Set a spending limit on the OpenRouter key itself: CareerOps'
  budget is based on estimates, and the key's limit is the only hard cap.
- **ChatGPT plan usage:** stays blocked until you set `CHATGPT_APPLICANT_DATA_ENABLED=true`. Read the
  [design and privacy notes](docs/design/chatgpt-subscription-provider.md) first.
- **Gmail:** create your own Google OAuth client, set the `GMAIL_*` values, and connect on the Gmail page. Nothing is
  imported until you start it.
- **Local models:** `docker compose --profile local-ai up -d` starts Ollama; `compose.gpu.yaml` adds NVIDIA GPU support.
- **AI job matching:** an older, opt-in feature; see [AI matching](docs/features/ai-matching.md).

## Commands

| Task | Command |
|---|---|
| Start or rebuild | `./scripts/start.sh` |
| Stop (keeps data) | `./scripts/stop.sh` |
| Backend tests | `./scripts/test.sh` (arguments go to pytest) |
| Frontend tests | `cd frontend && npm ci && npm test` |
| Frontend type check and build | `cd frontend && npm run build` |
| Frontend dev server | `cd frontend && API_PROXY_TARGET=http://127.0.0.1:8000 npm run dev` (stop the `web` container first, or it holds port 5173) |
| Static demo build | `cd frontend && npm run build:demo` → `frontend/dist-demo/` |
| Logs | `docker compose logs -f api` |
| Database shell | `docker compose exec db psql -U careerops -d careerops` |
| Back up | `./scripts/backup.sh` |
| Restore | `./scripts/restore.sh backups/<file>.dump [new_database]` |
| Prove backups work | `./scripts/verify_backup.sh` (synthetic data only) |

### Secret check

For anyone who commits: `./scripts/setup-hooks.sh` turns on a check of the staged changes before each commit. It downloads a pinned
[Gitleaks](https://github.com/gitleaks/gitleaks) into `.tools/`, for this clone only (Linux and WSL, x86-64), and nothing leaves the computer.

- **Your own terms** (phone number, address): one per line in `~/.config/careerops/private-terms.txt`, outside the repository. A commit that
  adds one is refused. Without the file only secrets are checked.
- **False alarm:** add the exact test value to `.gitleaks.toml`.
- **Whole history:** `.tools/gitleaks git --log-opts="--all -m" --redact=100 .`
- **Update or turn off:** see the top of `scripts/setup-hooks.sh`.

### Graphify (optional)

[Graphify](https://github.com/Graphify-Labs/graphify) builds a local knowledge graph of the code that Claude Code can query. CareerOps
doesn't need it, and nothing of it is in this repository. To use it: `uv tool install graphifyy`, then `graphify install` (adds the
`/graphify` skill to your own Claude Code settings), then `/graphify .` in Claude Code. Its output, `graphify-out/`, is ignored by Git.
Keep any Graphify hooks in `.claude/settings.local.json`, not in the shared `.claude/settings.json`.

## Data safety

### Persistence

PostgreSQL data lives in the Docker **named volume** `careerops_pgdata`, not in the container filesystem. It survives:

- `docker compose stop` / `./scripts/stop.sh`
- `docker compose down` (containers removed, volume kept)
- image rebuilds and computer reboots

Containers use `restart: unless-stopped`, so after a reboot they come back once Docker Desktop starts, unless you stopped them.

> ⚠️ **Never run `docker compose down -v` or `docker volume prune`.** They delete the database volume. No script in this repo does either.

#### Verify persistence yourself

```bash
./scripts/start.sh
curl -s -X POST http://127.0.0.1:8000/api/jobs -H 'X-CareerOps-Request: 1' -H 'Content-Type: application/json' \
  -d '{"company":"Persistence Check","title":"Test"}'
docker compose stop && docker compose up -d --wait
curl -s http://127.0.0.1:8000/api/jobs -H 'X-CareerOps-Request: 1'     # the job is still listed
```

### Backup and restore

Persistence is not a backup: a deleted volume or a corrupted database needs a separate copy.

- `./scripts/backup.sh` writes `backups/careerops_<UTC timestamp>.dump` (`pg_dump` custom format) with **the whole database, including document files** (they're stored in PostgreSQL). Two things are left out on purpose: synced Gmail data (only the empty tables are kept; it can be imported again) and the ChatGPT and Gmail sign-in credentials, which live in their own Docker volumes. The dump is written as `*.partial`, checked to read back, then renamed; a failed backup leaves nothing. Dumps are created readable by you only (mode 600) because they contain personal data. `backups/` is git-ignored. A dump on the same disk doesn't protect against disk loss: copy dumps somewhere off the machine.
- `./scripts/restore.sh <dump> <scratch_db>` restores into a **new** database (it refuses an existing one, so e.g. `careerops_test` can't be overwritten, and refuses system databases). Use this to check that a backup is good without touching live data.
- `./scripts/restore.sh <dump>` restores into the **live** database. You must type the database name to confirm. The script stops the API during the restore and always starts it again afterwards.
- Every restore first checks the archive is readable and then runs as a single transaction: if it fails, the target is left exactly as it was (a new scratch database is dropped again).
- `./scripts/verify_backup.sh` proves the round trip with synthetic data only: it fills a scratch database (document versions, a master, an application copy, selections, a submitted application, deduplicated files), backs it up and restores it with the two scripts above into a second scratch database, then compares every document, version, file (bytes re-hashed), selection, constraint and trigger, downloads every version, and checks the restored library still works and enforces its rules. Both scratch databases (`careerops_backupcheck_*`) and the dump are always removed; development and test data are never touched.

### Schema changes

- **Deploying:** `./scripts/start.sh` runs `./scripts/migrate.sh` before starting the new version. When migrations are
  pending, it stops the API, takes a backup, restores it into a scratch database and compares every table (except Gmail
  data, which backups leave out), rehearses the migration there, and only then migrates the live database. A failure at
  any step leaves the live schema as it was.
- Any other way of migrating an existing database is refused, including `alembic upgrade` by hand and
  `docker compose up` with a new image: the API then stops with a message until `./scripts/start.sh` is run.
- **Rehearsing:** `./scripts/scratch.sh create careerops_regress_<name>`, then
  `./scripts/scratch.sh run careerops_regress_<name> alembic upgrade head`, then `./scripts/scratch.sh drop …`. It asks
  the server which database it is connected to first. The copy holds your personal data, so drop it when done.

## Tests

- **Backend:** pytest runs inside the API container against a separate database (`careerops_test`), migrated with Alembic.
  The suite refuses to run against the development database. AI providers, Google and employer APIs are
  mocked, and test data is fictional.
- **Frontend:** Vitest and Testing Library drive whole pages against mocked adapters.

## Demo mode

`npm run build:demo` builds the same React application with a browser-only adapter in place of the API client. It uses
fictional data, saves changes in the browser, labels every page as a demo and makes no API calls. AI writing, the
assistant and Gmail aren't simulated. Its Excel download is a pre-generated sample
(`frontend/public/demo/sample-applications.xlsx`, regenerated with `frontend/scripts/demo_workbook.py`). The output is a
static site; no public deployment exists yet.

## Project structure

```
compose.yaml          PostgreSQL, API, web, optional Ollama
scripts/              start, stop, test, backup, restore
backend/
  app/api/            HTTP routes
  app/services/       business logic, background workers, document rendering
  app/agent/          AI providers, prompts, schemas and checks
  alembic/versions/   database migrations
  scripts/            maintenance commands
  tests/
frontend/src/
  pages/, components/ user interface
  api/, demo/         live and offline data adapters
  test/
docs/                 design notes, feature documentation, benchmarks, history
```

## Documentation

- [Product and architecture specification](docs/PROJECT_SPEC.md) (the initial blueprint)
- [API reference: core endpoints](docs/development/api.md)
- Features: [job discovery](docs/features/job-discovery.md), [My Profile](docs/features/applicant-profile.md),
  [résumé drafts](docs/features/resume-drafts.md), [career assistant](docs/features/career-assistant.md),
  [documents](docs/features/documents.md), [AI matching](docs/features/ai-matching.md)
- Evaluations: [local models](docs/benchmarks/2D3A-local-resume-models.md),
  [interview-first prompts](docs/benchmarks/phase4-interview-first.md),
  [hiring review](docs/benchmarks/phase5-hiring-review.md)
- [CLAUDE.md](CLAUDE.md): engineering rules and current behavior in detail, used with Claude Code

## Limitations

- Single user, no authentication: run it on your own machine only.
- Scanned PDFs can't be imported (no OCR).
- Excel is export only.
- No continuous integration is set up; tests run locally.
