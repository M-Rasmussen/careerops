# Phase 4: interview-first résumés, real-model comparison procedure

The automated tests (`backend/tests/test_interview_first.py`) prove prompt construction, versioning, the schema, the
specialty-years check and execution limits with scripted models. They do not show that a real model writes a more
competitive résumé. This procedure compares `resume-draft-v10` / `resume-revise-v4` (before) with `resume-draft-v11` /
`resume-revise-v5` (Phase 4) on the same inputs. It makes paid model calls, so run it only with approval.

## Isolation

- Work only on a restored scratch copy whose name starts with `careerops_regress`. The script checks
  `current_database()` before it writes anything, holds an advisory lock (one run at a time), and refuses while any
  preparation is queued or running.
- Keep the cases file outside the repository: it names real applications.
- The live database, its applications, drafts and documents are never touched.

## Steps

1. Back up, then restore the backup into a new scratch database:

       scripts/backup.sh
       scripts/restore.sh backups/careerops_<timestamp>.dump careerops_regress_phase4

2. Write a cases file outside the repository, for example `~/careerops-private/phase4-cases.json`. Use one generation
   case per application (the two real applications) and one revision case, for example a request to make a project
   description more technical, which must not remove unrelated accomplishments:

       [{"name": "A-gen", "application_id": "<application A>", "task": "generate"},
        {"name": "B-gen", "application_id": "<application B>", "task": "generate"},
        {"name": "B-rev", "application_id": "<application B>", "task": "revise", "base_draft_id": "<B's current draft>",
         "requests": [{"message_id": "<the request's message>", "checklist": [...]}]}]

3. Run both prompt sets with the configured writer model, against the scratch copy (`app.db_guard`
   checks the database really connected to; CareerOps ignores `DATABASE_URL`, so never use it to choose one):

       docker compose run --rm --no-deps -e POSTGRES_DB=careerops_regress_phase4 -v ~/careerops-private:/cases:ro \
         -v <output folder>:/out --entrypoint python api -m app.db_guard careerops_regress_phase4 \
         python -m scripts.resume_regression /cases/phase4-cases.json /out/phase4.jsonl \
         --models <GENERATION_WRITER_MODEL> --prompts v10,v11

   Each case is one preparation step, with the existing limits: at most `MAX_WRITER_CALLS` (4) writer calls, the
   spending caps, the monthly budget and the provider privacy settings. Each JSON line records the prompt version, the
   calls and their cost, pages, words, findings, verification, the rendered résumé lines and, for v11, the writer's
   `hiring_analysis`.

4. Compare each pair side by side against these questions:
   - Would a recruiter screening this posting advance it? Is the strongest relevant evidence visible at once?
   - Are the summary's years attached only to broad experience (no `specialty_years` finding, no "N years of
     <specialty>")?
   - Are the valuable quantified accomplishments kept, especially those that don't match a posting keyword?
   - Are generic standalone duties gone, and do the bullets say what was built, how, and with what result?
   - Are the projects described by their engineering rather than their purpose?
   - Is the page full but still one page? Report overflow as measured, from `pages`.
   - Revision case: did the requested change apply without removing unrelated strong accomplishments?
   - Cost and calls per case: is there no increase beyond the longer v11 prompt (about 1,500 more input tokens) and
     the `hiring_analysis` output?

5. Drop the scratch database when finished:

       scripts/scratch.sh drop careerops_regress_phase4

## Result (2026-12-17)

One run of this procedure, on two application cases (one frontend, one backend role) in a scratch copy, with the
configured writer.
Limits were enforced before every provider request by a benchmark-only wrapper around the generation provider, kept
outside the repository: 12 requests and $3.00 of reservations at most.
- 8 operations completed (4 initial generations, 4 revisions); 12 provider requests, all successful; about $0.67
  reported cost ($2.09 reserved). Previous strategy: 5 requests; interview-first: 7.
- A blind human review of the A/B PDFs found the interview-first résumés stronger in all four comparisons:
  positioning, technical specificity, accomplishment preservation and revision preservation.
- Two of the four interview-first documents (both for the frontend role) ran two or three lines onto a second page; the
  existing single shortening attempt wasn't shorter and was discarded. The previous strategy's documents all fit one
  page, one of them with 12% of the page empty while leaving out quantified results.
- One sample per case: consistency and model variance are not established.
- Review artifacts (PDFs, text, mapping) are kept outside the repository.
