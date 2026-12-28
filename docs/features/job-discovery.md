# Job Discovery: role eligibility, inbox, catalog runs

> Moved from `CLAUDE.md` on 2026-12-28 with the wording unchanged, except that a few
> installation-specific examples were generalized. Text describes each stage **as built**: "default", "now"
> and "not yet" mean at that stage. For current versions and rules see `CLAUDE.md`, which wins if they differ.

Employer boards, ownership, sync, SmartRecruiters / Workable and the location rules are in `CLAUDE.md`; operating
instructions (CLI, limits, generations) are at the end of this file.

## Role eligibility and the inbox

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

## Catalog runs and cleanup

- **First live run (2026-12-21):** 231 employers looked up (193 new + 38 never checked): 95 boards verified (Ashby 48,
  Greenhouse 41, Lever 4, SmartRecruiters 1, Workable 1), 73 not found, 31 needs review (robots.txt, 403, JS-only
  pages, other domains), 23 unsupported (mostly Workday), 12 temporary failures. Functioning sources 16 → 111, unique
  active jobs 3,287 → 9,951. Big employers mostly use Workday / Oracle / Eightfold / Phenom.
- Cleanup: the careers fetcher percent-encodes a link's path and query before the request (non-ASCII such as
  "/careers/“jobs”" raised UnicodeEncodeError; existing escapes kept). When an employer moves
  to another ATS, the new board is verified through its site, the old board (404) is disabled and that board's
  unreviewed open postings are marked closed. A re-seeded duplicate of a company whose domain had changed was deleted
  (it had no dependents); the record with the current domain is kept.

## Operating job discovery

> Moved from the README on 2026-12-28 and corrected for the providers and interface that exist now.

Job discovery imports postings directly from employers: **verified company website → careers page → ATS board
(Greenhouse, Lever, Lever EU, Ashby,
SmartRecruiters, Workable) → official job API**. It uses no AI.

**Employer career-source discovery.** Under **Details** in the Company directory, **Retry discovery** (or the CLI below)
reads the company's verified website (curated or entered by you) or a careers URL you enter. It follows careers links on
that domain (at most 5 pages, robots.txt honoured, public addresses only, 2 MB per page, redirects only within the domain)
and looks for ATS links. A board counts as the employer's only when a page on its own site links to it, or you paste it;
its official API must then answer. Boards that only appear in a job feed are marked **Needs review** and never imported.
Workday, iCIMS, Jobvite, Taleo and similar are recorded as **Unsupported ATS**. A Workday career site
(host, tenant, site) can be recorded as an ownership-verified board, but its jobs aren't imported until a Workday
adapter exists (`ingestion_supported: false`; no run or task ever requests it).

Detection also reads, as text and never executed, up to 8 of the official site's own scripts (including component
modules), JSON-LD `JobPosting` data and serialized page data, and as a last resort up to 2 job pages from the official
sitemap. Script names mentioning a platform (e.g. `workday-job-listings.js`) mark it as unsupported. Third-party
scripts, proxies and search services are never contacted. A page naming more than 3 boards is treated as a directory,
not as ownership evidence. Discovery collects every board candidate within these limits (a minor board found early
never hides the main one), verifies up to 3 (general boards first), and checks ownership for each board separately. A
board is labelled a **prospect / talent pool** only from evidence: link text such as "join our talent pool", a provider
board name such as "… Prospects", or postings that are all interest forms; otherwise **general** once it has real
openings. **Deep scan** (Company directory, or `--deep` on the CLI for exactly one company) reads up to 10 pages, 80
scripts and 5 sitemap job pages, capped at 150 site requests; the standard scan is capped at 40.

**Ownership** also needs no contradicting identity: the employer name Greenhouse reports for a board, and any JSON-LD
hiring organization on the linking page, must not clearly name someone else. A conflict marks the board **Needs
review** and stops imports; boards you confirmed yourself are kept. Equal names never prove ownership.

**Domain moves and careers on another domain** (e.g. a site that now redirects to a new domain) are recorded as
candidates. The Company directory offers **Use … as official domain** or **Use as careers page**; nothing is trusted
without that click, and the change is recorded.

**Duplicate company records** can be merged after checking the evidence (dry run by default; companies with different
domains are refused):

```bash
docker compose exec api python -m scripts.merge_companies --source <uuid> --target <uuid> --reason "evidence"
```

**Non-vacancies.** Interest forms, talent communities and prospect pools are hidden from Job discovery (counts, pages
and filters) with the reason stored on the posting; they're never deleted, and saved jobs and applications are
unaffected. Only explicit evidence counts: a title such as "Expression of Interest", a statement that the posting isn't
a current opening, or a prospect/talent-pool source label together with a "stay in touch for future opportunities"
text. Words like talent, prospect, general or evergreen alone never exclude a job, and evergreen roles for a specific
job stay. Each sync re-checks the posting text. Re-check stored postings offline with
`docker compose exec api python -m scripts.classify_vacancies` (`--apply` to store). Companies without a
verified domain are **Needs review**: domains are never guessed from a name and no search engine is used.

```bash
# Bounded: only the companies you name; the whole registry is never scanned.
docker compose exec api python -m scripts.career_discovery --company "GitLab" --company "Stripe"
```

Work is queued in PostgreSQL (`discovery_tasks`): one active task per company or board, crashed tasks are picked up again,
transient failures retry up to 3 times with backoff, and a finished lookup isn't repeated for 7 days unless you retry.
Each job keeps its official posting URL and, for Lever and Ashby, the provider's own application URL (never built from
an ID; Greenhouse only gives a posting page).

**Generations (reset without deleting).** Job discovery shows only the active generation. To start from an empty page
while keeping every posting, decision, saved-job link and duplicate link for history and deduplication (back up first):

```bash
./scripts/backup.sh
docker compose exec api python -m scripts.archive_discovery --confirm "Label for the new generation"
```

A posting found again keeps its identity and first-seen date and gains a new appearance; a job seen through several
sources is one card and one count. A run that started before an archive can't bring archived jobs back.

**Board synchronization.** A background worker inside the API process (no extra container) works through the
PostgreSQL task queue. **Run discovery** queues every ownership-verified, import-supported board (overdue first, then
least recently synced) except those synced in the last `DISCOVERY_MIN_RESYNC_MINUTES` (shown as deferred), plus the
enabled job feeds, and returns at once; the page shows progress (queued, completed, remaining, new jobs, failures) and
refreshes counts as boards finish. The scheduler queues boards whose next sync is due every
`DISCOVERY_SYNC_INTERVAL_HOURS` (default 24; `DISCOVERY_AUTO_SYNC_ENABLED=false` turns it off, and
`DISCOVERY_WORKER_ENABLED=false` stops processing). `DISCOVERY_SYNC_CONCURRENCY` boards are fetched at once, with
requests to each provider host spaced across workers. A board is never queued twice; a crashed worker's task is picked
up again; a failed board backs off (15 min, doubling, capped at the interval; at least 1 h after HTTP 429) without
holding up the others. Workday boards are never synced. A posting its employer stops listing is closed (hidden, kept)
only after 2 complete, successful syncs without it and at least 12 h since it was last listed; failed or empty syncs
never close anything, it reopens if listed again, and saved jobs and applications are never touched. Each run:

1. Searches **Himalayas** only if `DISCOVERY_HIMALAYAS_ENABLED=true` (off by default; its listings are shown as Himalayas with its apply links), once per selected role family, up to `DISCOVERY_HIMALAYAS_MAX_PAGES` pages each.
2. Searches **JSearch** only if `JSEARCH_ENABLED=true` and `JSEARCH_API_KEY` are set (RapidAPI). Each attempt, retries included, is logged before it is sent and counted against `JSEARCH_MONTHLY_REQUEST_LIMIT` and `JSEARCH_MAX_REQUESTS_PER_RUN`; a query is not repeated within `JSEARCH_CACHE_HOURS`. Without JSearch, on-site/hybrid NJ and NYC jobs come only from monitored employer boards, and the run says so.
3. Syncs every eligible employer ATS board as described above. Curated and discovered employers are treated the same.
4. Resolves each employer: a known ATS board, then an exact domain, then the provider's own company id. A display name alone never links to a curated or verified company; name-only employers are kept as separate "unresolved" records.
5. Detects ATS boards from apply links (exact hosts `boards.greenhouse.io`, `job-boards.greenhouse.io`, `jobs.lever.co`, `jobs.eu.lever.co`, `jobs.ashbyhq.com`, plus the SmartRecruiters and Workable hosts) and verifies up to `DISCOVERY_MAX_VERIFICATIONS_PER_RUN` new ones with one official-API request each. Links are parsed, never fetched; board names are never guessed. A board that answered "not found" isn't re-checked for 30 days.
6. Upserts on provider + posting ID (re-runs update, never duplicate) and flags possible duplicates across providers by canonical URL, ATS posting ID, or requisition ID at the same company. Review decisions, first-seen times, and saved-job links are kept. A failed fetch never deletes or closes anything, and one failing source doesn't stop the others.

Filters are plain rules: role families (backend, SWE II, full-stack, platform, DevOps, production support, SDET), geographies (the built-in options are New Jersey, the New York City area, US-eligible remote and, opt-in, anywhere in the US), excluded words, seniority, minimum annual salary. Close engineering titles and missing data give **Unknown**, never a rejection.

**Company directory.** Import the curated employers in `backend/app/seed/companies.py` (company records only, contacts nothing, safe to re-run; your edits are kept):

```bash
docker compose exec api python -m scripts.seed_companies
```

All employers are treated equally. Watch the ones you care about, and paste a supported board link under **Details** to verify a board for monitoring. Employers found by discovery appear automatically.

**Reviewing jobs.** Each card shows the title, company (links to its directory profile), location, work arrangement, employment type and seniority when the source states them, salary exactly as given, and three separate dates: when the source says it was posted (if it does; an "updated" time is never used), when CareerOps first found it, and when it was last seen (not proof it's still open). **Preference match** comes from your search preferences; AI experience assessments are a separate, optional feature and aren't shown here. Opening the page never calls an AI model. Filters and sort are kept in the page URL.

**Save, Ignore, Later, Restore.** Save puts the job in Saved Jobs: it never records an application. Ignore hides it from the review queue without deleting it. **Remove from saved** on Saved Jobs takes it back out without deleting anything: the lead returns to the review queue marked "Removed from saved", later discovery runs never re-save it, and saving it again reuses the same saved job. A job with a recorded application can't be removed from Saved Jobs.

Himalayas data is shown with attribution, and Apply uses each posting's own link. **Save** copies a lead into Saved jobs (idempotent); nothing ever records an application.
