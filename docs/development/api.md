# API reference: core endpoints

Moved from the README on 2026-12-28 and corrected. This covers jobs, applications, companies, discovery and matching.
The newer areas are described in their feature documents (see the index in `CLAUDE.md`). The complete, always current
description can be printed without opening anything:

```bash
docker compose exec -T api python -c "import json; from app.main import app; print(json.dumps(app.openapi(), indent=1))"
```

The interactive pages `/docs` and `/redoc` (and `/openapi.json`) are off: they run scripts from an outside server, which could read
everything the app can. For development with fictional data, set `API_DOCS_ENABLED=true` in `.env` and run `docker compose up -d api`. "Try it
out" doesn't work there, as it doesn't send the header below.

| Method | Path | Notes |
|---|---|---|
| GET | `/health` | App and DB connectivity |
| POST | `/api/jobs` | Create a job **lead**. `company`, `title` required; `posting_url` must be http(s). Returns 201. |
| GET | `/api/jobs` | Newest first; `limit` (1–200, default 50), `offset` |
| GET | `/api/jobs/{id}` | 404 if not found, 422 if the ID isn't a UUID. `GET /api/jobs` lists active saved jobs only. |
| POST | `/api/jobs/{id}/unsave` | Remove from Saved Jobs. Not a delete: the row, its discovery link, AI assessments, and history stay, and saving it again reuses it. Idempotent. 409 if an application is recorded for the job (applications are never touched). |
| POST | `/api/applications` | Record a **confirmed** submission. Requires `job_id`, `applied_date`, and `"submission_confirmed": true`. Optional `status` (default `applied`), `follow_up_date`, `notes`. 201; 404 if the job doesn't exist; 409 if that job already has an application. |
| GET | `/api/applications` | Newest `applied_date` first. Filters: `status`, `company` (case-insensitive substring), `applied_from`, `applied_to` (inclusive `YYYY-MM-DD`). `limit` (1–200, default 50), `offset`. Each item includes its `job`. |
| GET | `/api/applications/{id}` | 404 if not found |
| PATCH | `/api/applications/{id}` | Partial update of `status`, `applied_date`, `follow_up_date`, `notes`. `job_id` can't change. Send `null` to clear `follow_up_date`/`notes`. |
| DELETE | `/api/applications/{id}` | Deletes a **Preparing draft** (204; the saved job is kept). Submitted applications are a record and can't be deleted (409). A draft that owns documents needs `?documents=delete` or `?documents=keep` (409 otherwise). |
| GET | `/api/applications/export.xlsx` | Excel download of all applications matching the same filters (no pagination). Columns: Company, Job Title, Application Date, Status, Posting URL, Follow-up Date, Notes. |
| GET | `/api/ai/status` | Whether an AI provider is configured (provider/model names only; never the key or URL) |
| GET | `/api/profile` | The former pasted résumé text (history only). `PUT` is retired (410): matching reads My Profile. |
| POST | `/api/matches` | `{"job_id", "job_description", "force": false}` runs the AI match agent. 201 new; 200 when an assessment for identical inputs is reused (no AI call); 503 no provider; 409 nothing in My Profile to match; 429 daily limit; 502/504 agent or provider failure (the run is still recorded). |
| GET | `/api/matches`, `/api/matches/{id}` | Previous assessments, newest first (optional `job_id`, `limit`, `offset`), each with its agent run trace |
| GET | `/api/companies` | Company registry. Filters: `q` (name/domain), `ats_status` (`verified`, `unverified`, `failed`, `none`), `origin`, `watchlist`; `sort` (`name`, `useful`, `jobs`, `last_seen`); `limit`, `offset`. There is no ranking: every employer is treated the same. Each row includes its ATS boards and discovered-job count. |
| POST | `/api/companies` | Add an employer manually (`name`, optional `domain`, `watchlist`, notes, focus, geography). 409 if the domain exists. |
| GET / PATCH | `/api/companies/{id}` | Details with boards; edit watchlist, notes, domain, focus, geography. |
| POST | `/api/companies/{id}/verify` | `{"url": ...}` Job or board link of a supported ATS: the board name is parsed from the URL (never fetched) and checked with one read-only request to the provider's official API. 422 for any other URL. |
| GET / POST | `/api/discovery/sources` | Employer ATS board directory (`greenhouse`, `lever`, `lever_eu`, `ashby`, `smartrecruiters`, `workable`). Prefer the company verify endpoint. |
| PATCH / DELETE | `/api/discovery/sources/{id}` | Enable/disable monitoring; delete keeps jobs already discovered |
| GET / PUT | `/api/discovery/filters` | Search preferences (role families, geographies, keywords, seniority, salary); PUT re-checks every discovered job |
| GET | `/api/discovery/coverage` | Which providers the next run can use and request budgets. Contacts nothing; never returns keys. |
| POST | `/api/discovery/runs` | Queue a run (every eligible employer board + enabled feeds); returns at once with `status: running` and progress (`tasks_total`, `tasks_done`, `tasks_failed`, `tasks_remaining`). Poll `GET /api/discovery/runs/{id}`. 409 if one is running or no source is available. |
| GET | `/api/discovery/runs`, `/api/discovery/runs/{id}` | Run history: per-provider requests, retrieved/unique/new/updated counts, possible duplicates, matches, errors, skipped providers, warnings |
| GET | `/api/discovery/jobs` | Compact cards (no description). Filters: `q`, `role_family`, `location`, `workplace` (`remote`, `hybrid`, `onsite`, `unknown`), `seniority`, `min_salary` (+`salary_currency`, default USD), `posted_within_days`, `filter_result`, `review_status`, `provider`, `saved_state` (`saved`, `unsaved`, `never`), `company_id`, `hide_duplicates`; `sort` (`discovered`, `posted`, `salary`, `title`, `company`); `limit`, `offset`. Missing salary, posting date, or seniority never hides a job; salaries are only compared when annual in the chosen currency. Each card includes technologies named in the description, the best posting link (`employer` or `aggregator`), the company's website only if its identity is verified, and the experience-match state read from saved AI assessments. |
| GET | `/api/discovery/jobs/summary` | Same filters: `total` (distinct jobs in the active generation), `matching` (jobs matching the filters), `by_result` (preference results), `by_source` (distinct active jobs per provider), `archived` (postings kept from earlier generations). Counts come from the whole table, not a page. |
| POST | `/api/companies/{id}/discover` | Retry career-source discovery for one company (bounded) and import jobs from boards whose employer ownership is verified. |
| GET | `/api/discovery/jobs/{id}` | Full description, review history, and requirements read conservatively from the text (requirement/preferred lists only when the posting has those headings; years-of-experience lines; technologies). Never starts an AI evaluation. |
| PATCH | `/api/discovery/jobs/{id}` | `{"review_status": "new" \| "skipped" \| "later"}`; 409 once saved |
| POST | `/api/discovery/jobs/{id}/save` | Adds the lead to Saved jobs (links an existing saved job with the same posting URL). Idempotent; never creates an application. |

A saved job is a lead, **not** a submitted application. Saving a job never creates an application. An application row exists only when you explicitly confirm the submission (`submission_confirmed: true`).

Statuses: `preparing` (a draft, not a submission), `applied`, `interviewing`, `offer`, `rejected`, `withdrawn`. Rules: `applied_date` can't be in the future (one day of slack for time zones), and `follow_up_date` can't be before `applied_date`. Both rules are also enforced by database CHECK constraints. Errors use FastAPI's standard `{"detail": ...}` body: 404 not found, 409 conflict, 422 validation.

**Every request, reads included, must send `X-CareerOps-Request: 1`**, and is refused with 403 without it, from another site or a browser extension's own requests (`Origin` / `Sec-Fetch-Site`), or with a `null` or malformed Origin. Only `localhost` / `127.0.0.1` Host names are accepted (400 otherwise). The React app and the examples below send the header; it is not a password. Open without it, for GET only: `/health` and the two sign-in callbacks (`PUBLIC_PATHS` in `app/main.py`); none returns application data. So an `/api/...` address can't be opened in the browser. A new route is protected without doing anything.

Timestamps are UTC ISO-8601; `applied_date`/`follow_up_date` are calendar dates (`YYYY-MM-DD`).

```bash
curl -X POST http://127.0.0.1:8000/api/jobs -H 'X-CareerOps-Request: 1' -H 'Content-Type: application/json' \
  -d '{"company":"Example Corp","title":"Backend Engineer","posting_url":"https://example.com/jobs/1"}'
curl http://127.0.0.1:8000/api/jobs -H 'X-CareerOps-Request: 1'
curl -X POST http://127.0.0.1:8000/api/applications -H 'X-CareerOps-Request: 1' -H 'Content-Type: application/json' \
  -d '{"job_id":"<job id>","submission_confirmed":true,"applied_date":"2026-11-20"}'
curl -o applications.xlsx -H 'X-CareerOps-Request: 1' 'http://127.0.0.1:8000/api/applications/export.xlsx?status=interviewing'
```

Exported text cells are always written as plain text, so a value like `=1+1` in notes is never run as a spreadsheet formula.
