# Application automation prototype (Phase 0A, complete and frozen)

Disposable feasibility prototype. Fictional employers, applicant and documents only; not part of CareerOps, never connected
to its API, database or profile. Findings and architecture: `docs/design/application-automation.md`.

| Folder | What |
|---|---|
| `server/planner.py` | What goes into a form and how far each answer can be trusted: pure functions, no browser |
| `server/api.py`, `run.html` | Stand-in API (queue, pairing, documents, outcomes) and the run page |
| `src/protocol.ts` | Messages between the API and an executor |
| `src/page/` | Reads and fills a page; no extension API |
| `src/extension/` | Service worker, content script, side panel |
| `forms/` | Fictional employer sites |
| `tests/` | Browser tests; `tests/careerops/` checks CareerOps' real request protection |

- Tests: `npm ci`, then `tests/test.sh` (Docker, containers without a network) and `tests/careerops/run.sh`.
- `tests/background.sh`: three forms hidden for ten minutes each, with Chrome's timer slowdown measured.
- By hand in Chrome: `./start.sh`, then the steps in the design document.
