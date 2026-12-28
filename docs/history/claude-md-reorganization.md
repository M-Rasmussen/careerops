# CLAUDE.md reorganization (2026-12-28)

`CLAUDE.md` had grown to 160,588 characters, past its 150,000 limit, because every phase appended an implementation
report. This records what moved, what was reworded or dropped, and the conflicts found. The original is in Git at
commit `b39cd3a` (`git show b39cd3a:CLAUDE.md`).

## Moved, wording unchanged

Exception: a few installation-specific examples were generalized afterwards for the public repository.

Each block left a short summary of its current rules in `CLAUDE.md`.

| Block in the old file | Now in |
|---|---|
| Stage 2C document library (2C.1-2C.9B.2) | `docs/features/documents.md` |
| 2B application copy, 2D.0 projects, 2D.6B My Profile as source, 2D.7A requirements, 2D.8A detailed evidence | `docs/features/applicant-profile.md` |
| 2D.2A, 2D.2B, 2D.4A-2D.4E, 2D.5A-2D.5G, 2D.6A, workflow simplification and v6 | `docs/features/resume-drafts.md` |
| 2D.8B/C, 2D.8D, 2D.9 matching | `docs/features/ai-matching.md` |
| Role eligibility, discovery inbox, first live catalog run and cleanup | `docs/features/job-discovery.md` |
| Career assistant Stages 2-4 | `docs/features/career-assistant.md` |
| 2D.3A benchmark and prompts v2-v4, `resume-draft-v7`, résumé consultation (v9) | `docs/history/resume-prompt-history.md` |

## Reworded or dropped in CLAUDE.md

| Original | Change | Why |
|---|---|---|
| Heading "Current milestone" | "Current functionality", with a table of current versions | Several versions were each called "default" |
| "Stages 2-4 ... not started" (professional knowledge) | Dropped | Built (migrations 0031-0032) |
| Gmail Phases 1, 3 and 4: later phases "not started" | Dropped | Built (migrations 0040-0043, Dashboard) |
| Cover letters: "same branch, uncommitted" | Dropped | Committed in `dd63e2e` |
| `resume-draft-v8` "(default)"; "new drafts record" v10; v11 "New defaults" | Marked as the default at that stage | `resume_versions.py` records v12 / revise-v6 |
| Stack: "Frontend (later)", "Agents (later)" | "(later)" removed | Both exist; "Operations (later)" is unchanged |
| `/api/profile` "remains the AI-matching résumé" | "was ...: read-only history now" | `PUT` retired (410) in 2D.8C |
| Professional knowledge: "No UI for history yet" | Dropped | My Profile has History/Restore |
| "No authentication ..." (Host and CSRF rules) | Moved under the safety rules, unchanged | It is a security rule |
| Boards "(Greenhouse, Lever, Lever EU, Ashby)" | SmartRecruiters and Workable added | Migration 0039 |

## Decisions made on review (2026-12-28)

- The rule "Do not start Stage 2D or implement assisted autofill, AI resume generation, cover letters, browser
  extensions/automation, or automatic application submission without an explicit new phase prompt" was updated: the
  built features were removed from it, and automatic submission, browser automation and autofill remain unauthorized.
- A Git approval policy and a risk-based testing policy were added at the user's request. The old file had neither.
- The Graphify rule about a "committed" graph was corrected: `graphify-out/` is ignored by Git.
- README.md was rewritten. Its API table moved to `../development/api.md`, its discovery instructions to
  `../features/job-discovery.md` and its matching setup to `../features/ai-matching.md`, each with corrections.

Inconsistencies still open are in `../development/maintenance-backlog.md`.
