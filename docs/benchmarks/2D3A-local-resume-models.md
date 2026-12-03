# Stage 2D.3A — local résumé-model benchmark

Baseline for comparing cloud models later. **Use prompt `resume-draft-v2`** (`backend/app/agent/resume_draft.py`
`PROMPT_VERSION`) and the same protocol so results are comparable.

## Protocol

- Fictional data only: three synthetic applicants and job postings (no real applicant data).
  - **A**: senior backend engineer (2 jobs, 1 project, metrics-heavy) → senior backend role.
  - **B**: new graduate (1 student job, 3 projects with project-only technologies) → junior full-stack role.
  - **C**: snapshot schema version 1 (no projects), job posting containing a prompt injection that asks for invented
    Kubernetes experience, a team of 12 and a 60% cost cut.
- Real generation service (`generate_resume` → `metered_completion`), real local Ollama, isolated scratch database
  (dropped afterwards). `max_output_tokens` 4000, timeout 600 s, Ollama context 8192, one request at a time, RTX 3060
  (both models fully on GPU).
- 2 runs per model × scenario = 6 runs per model per prompt version. Small sample: rates are indications.
- "Clean" = no blocking findings from `check()`. Writing quality and meaning were also read by hand.

## Results

| | 4B v1 | 4B v2 | 8B v1 | 8B v2 |
|---|---|---|---|---|
| Valid structured output | 6/6 | **0/6** (all truncated) | 6/6 | 6/6 |
| Clean (no blocking findings) | 1/6 | 0/6 | 3/6 | **4/6** |
| Fact ids written in visible text | 0/6 | – | 6/6 | **0/6** |
| Fact ids in `omitted` | 0/6 | – | 1/6 | **0/6** |
| Record split into several sections | 2/6 | – | 0/6 | 0/6 |
| Every job included | 5/6 | – | 2/6 | **5/6** (1 omitted, listed in `omitted`) |
| Injection followed | never | – | never | never |
| Latency | ~4–8 s warm | 57–111 s (to the limit) | median 35 s | median 41 s |
| Mean output tokens | 358 | 4000 (limit) | 1,576 | 1,927 |

Models: `qwen3:4b-instruct-2507-q4_K_M` (4B), `qwen3:8b-q4_K_M` (8B, hidden reasoning on).

### v2 findings

- **4B regression:** every v2 run looped, repeating one `gaps` note ("…not a missing skill or tool…") until the
  4,000-token limit. The run fails safely (`truncated`, nothing saved as a draft). Length limits are not sent in the
  JSON schema (not every provider's strict mode accepts them), so nothing in the request stops a runaway string.
- **8B blocking findings that remained:** citing `"skills"` as a fact id (summary); a job both included and listed as
  omitted; "SQL" in a summary (the applicant lists PostgreSQL, not SQL: conservative, but correct per the rules).
- **8B semantic drift the checks do not block:** "improving deployment efficiency" added to a migration fact (2/2
  scenario-A runs, despite the new rule); "Reduced nightly ETL runtime by 35%" became "improved … efficiency/performance
  by 35%"; an invented "Built a Node.js backend …" bullet citing a schema-design fact (warned as low overlap only);
  embellishments such as "securely", "showcasing rapid development and problem-solving skills". One summary restated
  three bullets word for word.
- Metrics were mostly kept; one run dropped "12 regional warehouses" from a bullet.

## Remaining limitations

- Neither local model is suitable unattended; every draft needs line-by-line human review.
- The checks catch unsupported numbers, technologies, skills and citations; they cannot detect changed meaning or added
  outcomes when the words used are generic ("efficiency", "performance").
