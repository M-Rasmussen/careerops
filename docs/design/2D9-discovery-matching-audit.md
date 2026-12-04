# Stage 2D.9A: Job Discovery and AI matching audit (automatic matching)

State at commit `805f5d7`, before any 2D.9 change.

## Architecture found

- **Discovery runs.** `POST /api/discovery/runs` → `sync.start_run` only *queues* work: one `discovery_tasks` row
  (kind `sync`) per verified board and one `feeds` task. It returns at once. `SyncWorker` (threads in the API
  process, `services/worker.py`) claims tasks with `FOR UPDATE SKIP LOCKED` and recovers crashed tasks after
  `STALE_TASK`. When a run's last task finishes, `sync.finish_if_done` closes the run. A scheduler tick queues
  `scheduled` runs every 24 h.
- **Job identity and dedup.** `discovered_jobs` has one row per (provider, source_posting_id). `duplicate_of_id`
  points to the earliest posting with the same canonical URL, so `coalesce(duplicate_of_id, id)` is the identity, and
  `_first_appearance()` picks one active row per identity. The visible inbox is the active generation, not
  non-vacancy and not closed.
- **Saved jobs.** `save_job` creates or reuses a `jobs` row (`discovered_jobs.saved_job_id`). Saving never creates
  an application.
- **AI matching.** `services/matching.request_match(job_id = jobs.id, description)` runs in three phases:
  1. A short transaction: My Profile evidence captured under the shared profile lock, reuse by `input_hash`, the
     one-running-per-job check, and the daily limit (`AI_MAX_RUNS_PER_DAY`, default 20, kind `job_match`).
  2. The tool loop, with no database access.
  3. A short transaction writes `agent_runs` + `job_matches`.

  The prompt is `job-match-v3`, and `save_match_assessment` enforces verbatim quotes. The configured provider is a
  local Ollama, used through the OpenAI-compatible endpoint (`AI_*`).
- **Freshness.** `matching.freshness` compares stored `profile_fingerprint`, `job_fingerprint` (saved job +
  description), `prompt_version` and the run's provider/model with the current values. It reports
  current, stale (with reasons) or historical (pasted profile).
- **Discovery's experience fit.** `discovery._experience` reads the latest `job_matches` row of the linked *saved*
  job, plus the latest `agent_runs` attempt. Job details offer "Assess experience fit" for saved jobs, which
  calls `POST /api/matches` synchronously in the HTTP request.

## Answers

1. **Eligible jobs:** in practice only saved jobs. `job_matches.job_id` and `agent_runs.job_id` reference `jobs`,
   so an unsaved discovered job couldn't be assessed at all.
2. **Unsaved discovered jobs:** no. A model change is needed: an additive `discovered_job_id` reference.
3. **Where results are stored:** `job_matches`, one per successful `agent_runs` row.
4. **How Discovery reads them:** `_experience`, through `saved_job_id` only. Unsaved jobs always showed
   "not evaluated".
5. **How changes are detected:** profile, job, prompt and model changes are detected on read (`freshness`).
   Nothing reacts to them.
6. **Reusable queue/worker:** the `discovery_tasks` pattern (a durable table, SKIP LOCKED claims, a lease via
   `locked_at`, an ownership token, bounded retries with backoff) and the `SyncWorker` thread model. The task table
   itself is specific to board sync (a CHECK on kind/target, joined to discovery runs), so matching gets its own table
   with the same pattern.
7. **Preference fit vs experience fit:** independent. Preference fit (`filter_result`, deterministic, from
   location / workplace / role family / seniority / salary) is the only thing filtering and sorting use. Experience
   fit was display-only.
8. **Run discovery:** it queues board syncs and feeds and wakes the worker. No AI is involved.

## Consequences

- Assess discovered jobs directly: add `discovered_job_id` to `job_matches` and `agent_runs` (additive, nullable)
  and make `job_matches.job_id` nullable, with exactly one of the two set.
- Add a durable `match_tasks` queue, one active task per job identity, and a separate worker thread with concurrency 1.
- Run discovery (manual) enqueues the backlog at start and new jobs when the run finishes. Scheduled runs don't.
- Reassess with My Profile enqueues missing or stale jobs only, without contacting any source.
