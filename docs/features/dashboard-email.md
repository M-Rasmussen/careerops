# Dashboard and employer email

What the Dashboard shows from Gmail, and the rules behind it. The Gmail connection, sync, classification basics and
job matching are described in `CLAUDE.md` ("Gmail, submitted applications and Dashboard"). Fixed rules only: no AI, and
Gmail is strictly read-only.

## Dashboard (`frontend/src/pages/DashboardPage.tsx`, `dashboardSections.ts`)

- **Order:** Needs your attention · Upcoming interviews and follow-ups · Waiting for employer · Recruiter outreach ·
  Recent application activity · Conversations requiring review · Job search and preparation. Empty email sections are
  hidden (attention and upcoming say so instead); lists show 5, then "Show all N".
- **One section per conversation at most** (`sectionOf`): hidden, handled, dismissed, repeated, resolved and marketing
  conversations have none; uncertain = review; outreach without a linked application = outreach; needs_action =
  attention; reply_sent = upcoming when dated, else attention; waiting_for_employer = waiting (longest first);
  informational = activity for 30 days. Upcoming also holds the follow-up dates set on active applications.
- **A card** shows one message (`shown_at`: the open request, else the latest received): company and position when linked
  (else the sender), Received / Sent date and time, status, subject, cleaned excerpt, interview or deadline as stated,
  reply information, the Spam warning, and its actions. Not linked: Open in Gmail, Link to job, Save as job lead, Hide.
  Linked: Open in Gmail, View application / View saved job (`/jobs?job=`) / View job, Hide.
- **No second inbox:** Mark handled, Dismiss, state and message corrections are only in Gmail settings and on the
  submitted-application page (the shared `components/GmailConversation.tsx`).
- **Refresh:** once a minute, while the tab is visible, it reads `GET /api/gmail` (CareerOps' own status, never Gmail)
  and loads the conversations again only if a sync has finished since. Returning to the tab reloads the page's data.
  Nothing reloads while a card's form is open; a failed refresh keeps what is shown.

## Hiding

- `gmail_threads.hidden_through` = the latest message the applicant had seen. `POST /api/gmail/conversations/{id}/hide
  {seen}` / `/unhide`; `GET …/conversations?hidden=true|false`; count in `tracking.hidden`. `seen` is the card's
  `last_message_at`: a message synced meanwhile isn't hidden unseen (the answer is then `hidden: false`).
- Only an incoming message newer than `hidden_through` shows the conversation again (`track`). Syncing, reclassifying
  or relabelling a known message, or the applicant's own message, doesn't.
- Hiding changes nothing else: state, links and messages stay, retention is exactly what it would have been (unlike
  Dismiss, which lets a conversation expire), and nothing changes in Gmail.
- Undo for 10 seconds; later from Gmail settings → "Hidden from the Dashboard".

## Dates (`frontend/src/dates.ts`)

- `formatDate` takes a calendar date (shown as written, never shifted) or a timestamp (its local day);
  `formatDateTime` = "Dec 21, 2026 · 10:30 AM"; `formatMoment` = "Dec 21 at 2:15 PM". All in the browser's time zone;
  an invalid value reads "Date unavailable".

## Replies

- A reply is a sent message in the same Gmail conversation, or one in another conversation whose In-Reply-To names a
  message of this one (`message_ref` / `reply_ref`, keyed hashes; only for messages stored since migration 0044). A
  shared sender or employer never counts.
- Conversation reads carry `replied_at`, `you_replied`, `employer_responded_at`, `asks`. "No reply sent" appears only
  when the open request asks for a reply.
- **Waiting for employer** only when an answer is due: a requested reply was sent, or the applicant asked something or
  wrote first; not after declining, and not once the employer has answered. Replying to an assessment, request or
  offer never completes it.

## Classification additions (`gmail_tracking`, `RULE_VERSION` 3)

- **Completed assessments** (`completed.*`): "received your completed assessment", "you have completed…", "thank you for
  completing…". Category assessment, asks for nothing, `completed` on reads. Not when conditional, negated or an
  instruction, or when the message asks for another assessment. An interview request in the same message wins.
- **Interview wording that invites nobody** is ignored: advice and advertising (`PROMO`) anywhere except next to a
  confirmed interview; in an application confirmation, any sentence that doesn't address an invitation (`DIRECT`).
- **Advertising:** outreach from an automated sender without first-person wording, and several job-advertising phrases
  from a shared mailbox with no other signal, are `marketing.*`: informational, not on the Dashboard.
- **When the rules change**, stored messages are classified again from the kept excerpt; nothing is read from Gmail.
  Signals, deadlines and interview times found earlier in text that wasn't kept stay, unless the rules now refuse
  them in the text that was. Manual corrections stay.

## Same task (`services/gmail_tasks.settle`, after matching and after each link or correction)

- Strong evidence only: the same stated posting id; the same linked job, when the conversation is about one posting;
  or, for a confirmation, the same Gmail conversation about one posting. Different ids or different kinds of
  assessment (coding, personality…) never match. The employer, the sender or the Gmail conversation alone proves nothing:
  Gmail groups equal subjects, even for two applications.
- A confirmation completes earlier assessment requests (`gmail_messages.completed_by`; `resolved` on reads).
- A request repeated in a newer conversation (`gmail_threads.repeated_by`) is represented by the newest one. It applies only
  when every open task of the older conversation is asked again there; without a shared id the subject must match too.
- A confirmation that names the employer but no posting only leaves `completion_hint_at`: the card says so and stays open.
- Every message is kept. Retention also keeps a confirmation that another conversation's request rests on.
- Lock order: the sync state, then conversations (the API's link and correction routes take it first, as the sync does).

## Limits

- Excerpts hold at most 500 characters, so messages stored before a rule change may stay uncertain.
- Position titles are shown only from a link; they aren't guessed from the email.
- A reply sent outside Gmail (a portal, a phone call) can't be seen.

Tests: `backend/tests/test_gmail_tracking.py`, `test_gmail_sync.py`; `frontend/src/test/dashboard.test.tsx`, `dates.test.ts`,
`gmailSettings.test.tsx`.
