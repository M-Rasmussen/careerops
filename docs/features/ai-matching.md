# AI job matching (legacy, opt-in)

> Moved from `CLAUDE.md` on 2026-12-28 with the wording unchanged. Text describes each stage **as built**: "default", "now"
> and "not yet" mean at that stage. For current versions and rules see `CLAUDE.md`, which wins if they differ.

Matching left the main workflow: its worker is off by default and nothing in Job Discovery queues it (`CLAUDE.md`,
"Legacy AI matching is opt-in"; `job-discovery.md`, "Discovery inbox simplification"). Audits:
`../design/2D8-matching-audit.md`, `../design/2D9-discovery-matching-audit.md`.

## Matching reads My Profile (2D.8)

- **2D.8B/C — AI matching reads My Profile** (audit: `docs/design/2D8-matching-audit.md`; before this, matching read only the pasted `candidate_profiles.resume_text` and discovery only displayed existing assessments). `agent/matching_profile.py` builds the applicant side from `profile_evidence.current_evidence` (the same evidence as resume generation, captured once per run under the shared profile lock): professional_experience (newest first, statements with `client_or_context`, headings not statements), projects (not employment), listed_skills (familiarity only), education; no contact details. Prompt `job-match-v3` (orchestrator): verbatim quotes from one statement/record line/skill/education entry (`matching_profile.locate`, enforced by `save_match_assessment`), professional vs project said in notes, list-only skills at most partial, no years from dates, "not shown" never "lacks". Migration 0026 adds nullable `job_matches.profile_source` ('my_profile'; NULL = old pasted profile), `profile_fingerprint`, `job_fingerprint`, `profile_snapshot`, `prompt_version` (CHECK all set for 'my_profile'). `matching.freshness` (read-only): historical (pasted profile) / stale (My Profile fingerprint, saved job + description, prompt version, or configured model differ; reasons listed) / current; `evidence_sources` maps each quote to its source (kind, record, client). `JobMatchRead` adds `profile_source`, `freshness`, `stale_reasons`, `evidence_sources`. One assessment per job at a time (409 while a `running` job_match run younger than `max_steps × timeout + 60 s` exists; older ones are crash leftovers); reuse by `input_hash` and the daily limit unchanged. `PUT /api/profile` is retired (410); `GET /api/profile` stays (history; the demo's recorded traces quote it). `GET /api/ai/matching-profile`: counts of what matching reads. Discovery's `experience_match` (experience fit) statuses: not_evaluated / running / current / stale / historical / failed (+ `stale_reasons`); listing never assesses; job details offer "Assess experience fit" (saved jobs, the posting's description, same service) on an explicit click. UI: AI matching shows "Your experience comes from My Profile" (no pasted-profile form), freshness notices, evidence sources, "Not shown in your profile" with a link to My Profile; discovery says "Preference fit" vs "Experience fit (AI)".
- **2D.8D — integrated check:** `tests/test_integrated_evidence_matching.py` runs the whole loop on one fictional profile (requirement → detailed entry → unchanged earlier draft → new draft and matching use it → earlier assessment stale → preference fit untouched → nothing approved/selected/submitted). Assessments set `created_at` explicitly (now() ties within one transaction made "latest" ambiguous). Migrations 0025/0026 were checked on a restored copy of the development database (data fingerprint identical; copy dropped).

## Durable queue and classification (2D.9)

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

## Setup and limits

> Moved from the README on 2026-12-28 and corrected.

Disabled by default; the tracker works without it. To enable, set in `.env` and run `./scripts/start.sh` (then open `/matching`; queued work also needs
`MATCHING_WORKER_ENABLED=true` and a local model):

```bash
AI_PROVIDER=openai                       # any OpenAI-compatible /chat/completions API
AI_MODEL=<model name>
AI_BASE_URL=https://api.openai.com/v1    # or http://ollama:11434/v1 for the bundled local Ollama (free, no key)
AI_API_KEY=<key, if the provider needs one>
```

**Local model (no paid calls):** `docker compose --profile local-ai up -d ollama`, then `docker compose exec ollama ollama pull qwen3:4b-instruct-2507-q4_K_M` and set `AI_MODEL` to that tag. Models persist in the `careerops_ollama` volume; Ollama isn't published to the host and doesn't start without the profile. CPU inference is slow, so set `AI_TIMEOUT_SECONDS=300`. Smoke test with fictional data in an isolated `careerops_smoke` database: `docker compose exec api python -m scripts.smoke_ai`.

**Optional NVIDIA GPU:** add the override when starting Ollama: `docker compose -f compose.yaml -f compose.gpu.yaml --profile local-ai up -d ollama`. It reuses the same model volume; without it Ollama stays on CPU. Check with `docker compose exec ollama ollama ps` (`PROCESSOR` should read `100% GPU`). On an RTX 3060 12 GB, the 4B model's warm smoke test takes ~14 s (CPU: ~170 s) and uses ~4 GB VRAM; the first request after startup adds ~40 s to load the model.

Limits (also in `.env`): `AI_MAX_OUTPUT_TOKENS` (2000; sent as `AI_TOKEN_PARAM`, either `max_tokens` (default) or `max_completion_tokens` for newer OpenAI models), `AI_MAX_STEPS` (6 model calls per analysis), `AI_TIMEOUT_SECONDS` (60 per call), `AI_MAX_RUNS_PER_DAY` (20). Paid providers bill per token. Analysis runs only when you click **Analyze match**, and identical inputs reuse the earlier assessment.

The agent is a small explicit loop (`backend/app/agent/`) with three allowlisted tools: `get_saved_job` (only the job being analyzed), `get_candidate_profile` (read-only), and `save_match_assessment` (Pydantic-validated; refused unless both inputs were read and every evidence quote appears verbatim in your profile). Each run is stored in `agent_runs` with status, tool calls, errors, and token usage. Profile text isn't logged in the run trace.
