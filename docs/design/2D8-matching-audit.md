# Stage 2D.8B: AI Matching and Job Discovery audit

This is the audit as it stood at commit `473d2a1`, before Stage 2D.8C changed anything.

## Answers

1. **Does Job Discovery invoke the same AI matching service as the AI Matching page?**
   No. Discovery never ran an assessment. `discovery._experience` only read the latest `job_matches` row for a
   discovered job's linked saved job. Every assessment came from the AI Matching page through
   `services.matching.request_match`. Both pages showed the same assessments, but discovery could only display them.
2. **Does either workflow read My Profile directly?**
   No. Both depended on `candidate_profiles.resume_text`, a separate pasted résumé, one row, edited only on the AI
   Matching page.
3. **Is `candidate_profiles` a separate source of information?**
   Yes. It was independent of My Profile, its detailed entries and the résumé evidence. In the development database
   it holds one pasted profile, and there are 0 assessments.
4. **Are AI match results cached or persisted?**
   They're persisted in `job_matches`, one per successful `agent_runs` row with kind `job_match`. An identical
   `input_hash` reuses the existing assessment without a model call. The hash covers:
   - the prompt, its version and the tool schemas
   - the provider, model and base URL
   - the job snapshot and the pasted job description
   - the résumé text

   Failed runs are never reused.
5. **How are stale assessments identified?**
   Only in discovery: an assessment made before `candidate_profiles.updated_at` was labelled "previously evaluated".
   Job changes, prompt changes and model changes weren't shown anywhere. They only caused a cache miss on the next
   request.
6. **Do new projects or accomplishments affect later matches?**
   No. Matching read only the pasted text, so My Profile edits, projects and detailed entries never reached it.
7. **Which parts of discovery ranking are preference-based?**
   All of the ranking and filtering is preference-based or deterministic:
   - `filter_result` and its reasons come from location, workplace, role family, seniority and salary preferences
     (`discovery_filters`);
   - `technologies` and `required_experience` are read from the posting text without AI.

   The AI experience match was display-only and never affected ranking.
8. **Is matching automatic or on demand?**
   On demand only: the Analyze match button, with a daily run limit (`AI_MAX_RUNS_PER_DAY`, kind `job_match` only).
   Nothing runs on page load or in the background.

## Configuration note

Matching uses the local OpenAI-compatible endpoint configured by `AI_*` (an Ollama host with a local Qwen3 4B model),
not OpenRouter. Resume generation uses the separate `GENERATION_*` settings.

## Consequences for Stage 2D.8C

- Replace the applicant side of `request_match` with My Profile evidence (`profile_evidence.current_evidence`), shared
  with resume generation. Keep the orchestrator, tools, persistence, rate limit and reuse.
- Record on each new assessment which profile, job and prompt version it saw, so staleness is decided from stored facts.
- Let discovery start an assessment only through the same service, on an explicit click, for a saved job.
- Keep `candidate_profiles` and the existing assessments read-only as history, never rewritten.
