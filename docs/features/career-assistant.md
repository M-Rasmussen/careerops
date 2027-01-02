# Career assistant: conversations, background preparation, memory (Stages 2-4)

> Moved from `CLAUDE.md` on 2026-12-28 with the wording unchanged. Text describes each stage **as built**: "default", "now"
> and "not yet" mean at that stage. For current versions and rules see `CLAUDE.md`, which wins if they differ.

Superseded parts:
- There is no question step any more, and nothing waits for answers (Phase 3).
- Change requests wait in Pending changes instead of starting a revision.
- Cloud confirmations are gone (Phase 1A).
- Corrections can be saved without asking only when unambiguous (Phase 3).
- The chat prompt is now `assistant-chat-v9` (v8 with made-up examples).

## Conversations (Stage 2)

**Career assistant, Stage 2 — application conversations** (migration 0031; Stage 3 memory and Stage 4 résumé revision
not started):
- `conversations` (one per application, unique partial index, CASCADE with the application; `application_id` NULL is
  reserved for general career conversations) and `conversation_messages` (role user/assistant, content, `created_at` set
  by the app; assistant turns record `model_id`, `prompt_version`, `run_id` → agent_runs SET NULL).
- `services/conversations.reply`: saves the applicant's message (conversation row locked), builds the prompt, commits,
  then one `ai_usage.metered_completion` (kind `assistant_chat`, allowlisted model, cost cap, monthly budget, ledger; no
  transaction open), then stores the reply only if that message is still the latest (else another reply answered it).
  A failed reply keeps the message; `content` omitted = answer the latest unanswered message (retry).
- `agent/assistant_chat.py` (`assistant-chat-v1`): advocate/coach instructions (not a screening system; never invent
  experience; job posting untrusted; new experience stays in the conversation: suggest My Profile; can't edit the
  resume or profile; plain text). System message = instructions + context JSON rebuilt every reply: job posting (≤30k
  chars), original résumé (`resume_baseline`, redacted), My Profile (employment with rendered accomplishments, projects
  with links, education, skills, other active statements without a job/project); no contact details or answers. History:
  latest turns within 60k chars, starting with the applicant, consecutive same-role turns merged.
- API `GET /api/applications/{id}/conversation`, `POST …/conversation/messages {model, content?}` (synchronous; 404 /
  409 nothing to answer / 422 refused before any call / 503 prices / 502 call failed, message kept). Reuses the drafts'
  `get_generation_provider` / `get_price_catalog` overrides.
- UI `pages/ApplicationAssistant.tsx` on the Preparation page (above Resume draft): chat log, Enter to send, thinking
  state, errors with Try again (saved message) or the text given back (not saved), model picker when several, cloud
  confirm once per visit with the privacy disclosure. Demo: no assistant. Nothing changes My Profile, drafts or documents.

## Background preparation, memory and revisions (Stages 3-4)

**Career assistant, Stages 3-4 — AI résumé assistant** (migration 0032):
- **Background preparation:** `resume_preparations` (one row per application; no row = not started; statuses
  queued / preparing / needs_attention / ready / failed, separate from the application's status; `task` prepare /
  generate / revise; `draft_id` = the current résumé). `services/resume_preparation`: `request` (never duplicates queued
  or running work), `ResumeWorker` threads in the API process (`RESUME_WORKER_ENABLED`, `RESUME_CONCURRENCY` default 2;
  `RESUME_WAKE` starts them at once) claim with SKIP LOCKED; rows of a gone process or past `LEASE` (20 min) are queued
  again, failed after `MAX_ATTEMPTS` (3); a worker that lost its claim stores nothing. Model = the request's, else
  `GENERATION_DEFAULT_MODEL`, else the first allowlisted. Every call is `metered_completion`.
- **Prepare** asks at most two questions once (`agent/resume_questions.py`, `resume-questions-v1`, v7's context + the
  conversation; usually none), posted as an assistant note (`conversations.post_assistant`, prompt_version
  `resume-preparation-v1`) with status needs_attention; else it generates with `document_drafts.start/run` (v7). An answer
  in the chat, "write it now" or Skip (`task: generate`) continues; missing qualifications never block.
- **Chat replies are structured** (`assistant-chat-v2`: `reply`, `remember`, `resume_change`, `write_resume_now`; the
  context adds statement refs X/P/E/S, `current_resume` (`resume_revision.readable`) and the preparation status).
  Replies are stored only if no chat reply already answered that message (worker notes don't count). After commit, a
  change request queues `revise`; "write now" or an answer to the questions queues `generate`.
- **Memory** (`services/conversation_memory.py`, `profile_proposals`): `assess` drops facts whose numbers or ≥30% of
  content words aren't in the applicant's message, and exact/near (≥0.9) duplicates; auto-saves clear additions;
  corrections, conflicts (similar statement, other numbers), uncertain wording, unknown record/client group wait for
  confirmation. Saved = `profile_statements` source `conversation` (`source_detail`: conversation/message/application
  ids, `nature` experience/project/familiarity/learning, `quote`); familiarity/learning = kind `learning` (general or
  education). Confirm / dismiss / undo (`POST …/conversation/learned/{id}/{action}`; undo retracts, or restores the
  corrected statement). Statements outlive the conversation and application.
  **Projects (migration 0033, `assistant-chat-v3`):** the reply also lists `projects` the applicant described (key N..,
  name, ref, role, dates, links, technologies); facts may use the key as `about`, and carry `technologies`.
  `assess_project`: dropped unless ≥60% of the name's words are in the applicant's messages; matched by ref, repository
  link or name (ratio ≥0.85), else a new project with a planned id; links, years and technologies kept only if the
  applicant wrote them. A `project` proposal creates the project (or adds empty links/dates and new technologies to an
  existing one, `before` kept for undo). A personal-project fact without a project goes to the message's single
  project, else the one the message names, else the one mentioned last in the conversation; otherwise
  `needs_record`. Facts of a waiting project wait too. `POST …/learned/messages/{message_id} {action, project_id? |
  new_project?}` confirms (one project choice for the whole message), dismisses or undoes a message's group (a new
  project is deleted if nothing else was added to it). Earlier pending details with no owner read as `needs_record`.
  UI: one "✓ Saved to My Profile: new project “X” · N details · technologies" line (Details, Undo) and one pending
  card per message (project picker incl. "New project…", Save / Not now). The reply never claims something was saved.
- **Revisions:** `resume-revise-v1` (v5 family, baseline version, render-v3): v7's prompt + current résumé + request +
  recent conversation, written against the current My Profile; `resume_revision.remap` carries citations onto the new
  evidence (statement source, else record + text). New draft with `document_drafts.revision_of` / `instruction`.
  `POST …/resume-preparation/restore {draft_id}` makes an earlier ready draft current (nothing deleted).
- **API:** `GET /api/resume-preparations`, `GET|POST /api/applications/{id}/resume-preparation {task, model?}` (202),
  `…/restore`; the conversation response adds `learned` and `preparation`.
- **UI:** Applications → Preparing: per-row Prepare résumé / Queued / Preparing / ! Needs your attention / Résumé ready
  (links to `/applications/drafts/{id}#workspace`) / Failed + Retry, Prepare all, polls every 5 s while work runs; one
  cloud confirmation per browser session (`pages/resumePreparation.ts`). Preparation page: `ResumeWorkspace` (chat
  full width, PDF preview full width below at one page's aspect ratio, viewer hints `#navpanes=0&view=FitH&zoom=page-width`,
  Open full screen; downloads, page count and revision history with Restore above the preview; preview follows the current
  revision; manual editing stays in Resume draft below). Learned items under the applicant's message (Undo / Save / Not
  now). Demo: no preparation.
