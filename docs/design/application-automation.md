# Application automation

Supervised application runs: CareerOps opens each prepared application, fills it from approved answers and documents, and
stops. The applicant reviews it and clicks Submit. **Status: Phase 0A (feasibility prototype in
`prototypes/application-automation/`, fictional forms only) is complete as of 2026-12-30 and frozen. Nothing here is part of the
application, and production work isn't authorized.**

## Permanent rules
- No submit command exists in the protocol, the API or the extension. Only the applicant submits.
- Nothing is retried once Submit may have been clicked. An unclear outcome is set aside as "Submission uncertain" and the run
  goes on. Applying again needs the applicant to say it wasn't submitted, then to accept a duplicate warning.
- An unfamiliar question, a declaration, a signature or an identity number is never answered. The nearest option is never chosen.
- What the applicant enters or clears is never replaced. If the page or a reload loses it, exactly that is put back.
- **The applicant has the final say over what is submitted.** Validation advises. A warning they decide to go against is settled
  for that answer in that application, and never blocks them.
- An answer that exists, or that the applicant typed, is never called verified for that reason alone.
- Only the application's own prepared documents are attached; there is no fallback to a master résumé.
- No CAPTCHA solving, stealth, proxies or simulated human behavior. No screenshots. Logs carry no answers.

## Workflow (exceptions only)
The applicant reviews the real form once and clicks its Submit once. There is no approval screen in CareerOps.
1. CareerOps opens a form, fills it, reads it back and keeps checking it until Submit: after every step, after each edit, and
   when the site changes something itself.
2. What it can't settle is listed at once. An answer is given either in CareerOps, which types it into the form, or on the form.
   Checking continues by itself. **Resume** only ends a Pause, and only the applicant pauses.
3. The applicant's own entries are never replaced. One that differs from My Profile or a saved answer is a warning with the
   choices under "Validation". My Profile is never changed.
4. A form that was never seen (wrong site, wrong job, unsupported) is opened once, set aside as Blocked, and the run goes on. A
   form lost while in progress (closed tab) waits, and only the applicant opens it again.
5. "Go to application" brings the existing tab forward. It never opens or reloads anything.

| Status | Meaning |
|---|---|
| Working | Being filled or checked |
| Review required | Something is open: a missing answer, a warning to decide about, or a message from the site |
| Ready to submit | Nothing is open. Shown in green only when every required answer is verified, otherwise in blue: "some required answers rest on your word" |
| Blocked, Skipped, Stopped | Not completed; the reason is shown |
| Submitted | The site showed its confirmation, or the applicant said so |
| Submission uncertain | Submit was clicked without a confirmation within 15 s. Its tab is still watched for a late one |

A checklist without open points is the natural condition for a later Level 3 decision; nothing else was built for it.

## Validation
Three questions, answered separately. Fixed rules only; no AI request.

| Layer | Checks now | Left for production |
|---|---|---|
| Structure | required fields, offered options, length, email and web address format, documents present, messages from the site | formats per platform |
| Facts | contact details, current employer, school, years of Python, saved preferences; documents by their contents (SHA-256) | employment history and dates, degrees, confirmed experience, more than one accepted spelling |
| Meaning | obvious placeholders; a written answer that names another employer CareerOps knows from its applications | relevance, tone, unsupported claims: part of generating a written answer, never a separate request |

| Field status | Meaning | Open? |
|---|---|---|
| Verified | the form shows the prepared answer, or the applicant's own agrees with My Profile | no |
| Entered by you | the applicant's answer, with nothing to compare it with; also controls CareerOps can't read | no |
| Confirmed by you | they decided to go against a warning | no |
| Conflicting | differs from My Profile or a saved answer, or is a document prepared for something else | yes |
| Requires attention | placeholder, wrong format, another employer's name, a file CareerOps doesn't know | yes |
| Unverified | filled in by the site itself | only if required |
| Missing, Failed | a required answer or document isn't there; the page didn't take a value | yes |
| Optional, left out / Not applicable | shown, never a warning | no |

A group is as bad as its worst field. No status means that the employer accepts the answer.

**Decisions**
- "Use the prepared answer", "Keep the application answer", and for facts "Keep mine for this whole run". The last one is the only
  way a discrepancy reaches another application. An answer to something CareerOps didn't know at all is reused in the run by itself.
- A decision is bound to a fingerprint of the question, the answer (for a file, its contents), what it was compared with and the
  reason. When any of them changes, it ends and the question comes back. An unchanged answer isn't asked about again, also after a reload.
- Decisions are made on the CareerOps page only. The extension can show a warning but has no way to settle one.
- They can't settle what isn't advice: a wrong email format, a missing required field, the site's own messages, a declaration, a
  wrong site or posting, or an uncertain submission.
- The applicant can click the form's own Submit at any time. What was open or confirmed then, and the name and SHA-256 of each
  document, are kept with the attempt.
- Demographic answers of their own are never compared, stored or shown.

**Documents**
| Cover letter on the form | Prepared | Not prepared |
|---|---|---|
| required | attached | Missing: attach one, or leave the application |
| optional | attached | left out, and said so; no warning |
| not taken | not sent, and said so | nothing |
| not known yet (form not read to the end) | "Not known until the whole form was read" | the same |

A file the applicant attaches is recognized by its contents: the prepared one is verified, another application's or the wrong
kind conflicts, any other is a warning. Only its SHA-256 leaves the page, never the file. Nothing is ever substituted.

**Optional questions.** Prepared professional answers are entered. Salary, references, marketing and talent community stay empty,
and a box the site ticked for them is unticked, whatever is prepared; a required one is an ordinary question.

### Requirements for production (not built)
- **Application Preferences**: the optional-field defaults above, demographics, salary and cover letters ("include when optional"),
  set once, without a confirmation per application.
- **Cover letters are written during preparation**, never in the middle of a run: when required, or optional and wanted, within the
  AI budget. That needs the requirement in advance: from the platform's own question list where it has one, otherwise "unknown"
  until the form is opened. If unknown or the budget is used up, an optional one is left out and a required one is flagged.
- "Update My Profile" as an explicit fourth choice for a discrepancy.
- Comparing against My Profile's records (employment, education, statements) with their fact ids. A years figure only against one the
  applicant confirmed; never computed from dates.
- The exact versions sent are recorded through the existing submitted-documents record, a file from outside CareerOps as such.
- Decisions stored per application and encrypted, as the answers themselves.
- **For a later Level 3**: any open point stops it; a decision counts only for the approved digest it is part of, never for another
  application; required answers resting on the applicant's word need approval per application. No submit command exists.

### Notifications in production (decided, not built)
| Event | Notification |
|---|---|
| Application started, filled, ready to submit, submitted; next one started | silent: progress shows in the Dashboard and the extension |
| Missing information or an error that needs the applicant | yes |
| The whole batch is finished | one summary |

An event that stays unresolved is never announced again. (The prototype also announces "Ready to submit"; production won't.)

### Compensation preferences (decided, separate future sprint)
- Settings: minimum acceptable salary, target salary, the point within an advertised range (default 75%), rounding (initially $5,000).
- Desired salary = minimum + point x (maximum - minimum) of the **base salary** range that applies to the applicant's location, then
  rounded. Example: $140,000-$180,000 at 75% = $170,000.
- Base salary and total compensation are never mixed. With several location bands, only the applicable one counts.
- Optional salary questions stay empty. For a required one: ask the applicant when the range is missing or ambiguous (currency,
  period, location, base or total), or the result is below the minimum.
- A fixed calculation, no AI request. Open: rounding direction, and how the target salary and the calculated value combine.

## Architecture
```
CareerOps page (127.0.0.1) ── start / pause / resume / skip / stop ──► API ◄── database (prototype: one JSON file)
        │                                                        queue, planner, documents,
        └─ "wake" (no data) ─┐                                   checks, outcomes   
                             ▼                                        ▲
Chrome extension    service worker ── HTTP, own origin + token ───────┘
                      │        ▲            claim → page → plan → results → outcome
                      ▼        │ messages (no token, no addresses)
                    content script: reads and fills this page only      side panel: status and controls
```
- **Source** (where a job was found), **platform** (the form's software) and **executor** (what fills it) are independent.
- The API decides everything. The executor reports what a page contains and carries out a plan, so multi-page forms are the
  same loop again and another executor can use the same API and plan.
- `src/page/` holds one shared handler per control type and a table of selectors per platform, without extension APIs.
- Before planning, the API checks the frame's address (from Chrome, not from the page), posting id, employer and position.
- Attempt states: queued → working ⇄ needs you → ready → submit clicked → submitted / unknown; also skipped, stopped, and
  blocked and not submitted. At most one attempt is active; a claim token prevents two browsers from working on it.
- Documents go first and alone; the executor waits until the site has finished reading them, then the page is read again.
- An approval is a digest of the answers, document contents and every page as it stands, so any change ends it.

## Security findings
Measured with CareerOps' real middleware and a real extension (`tests/careerops/run.sh`):

| Request | Origin | Sec-Fetch-Site | CareerOps today |
|---|---|---|---|
| Extension, GET | absent | `none` | **allowed, any route** |
| Extension, POST | (refused first) | (refused first) | refused |
| Another local site | | | GET unreadable, POST refused |

- **Any installed extension with permission for `127.0.0.1` can read the whole existing API today**: profile, documents,
  email excerpts. Chrome's host permissions ignore paths, so "only `/ext`" can't be expressed there. This doesn't need the
  automation feature to matter.
- Proposed fix (Phase 1, no login): apply the existing check to reads too, refusing any `Sec-Fetch-Site` other than
  `same-origin` except for page navigations, and give the extension its own routes with exact origin, token and one attempt's
  data. The prototype does this. Links that open a document directly need checking first.
- That stops web pages and ordinary extensions. It doesn't stop other programs on the computer, or an extension that can
  rewrite request headers; no login-free local application can.
- Extension storage is readable by content scripts by default. `setAccessLevel(TRUSTED_CONTEXTS)` closes this and is tested.
- Unresolved: an extension is as trustworthy as its folder (it is loaded unpacked), a filled form's data is visible to that
  site before Submit, and the prototype keeps form contents unencrypted in its state file (production needs encryption).

## Form findings (fictional forms)
| Result | Controls |
|---|---|
| Reliable | text, email, phone, date, text area, radio, checkboxes, standard dropdown, React inputs, conditional and late-drawn questions, multi-page, embedded frames, character limits (never cut) |
| Needs per-platform care | searchable dropdowns (how a choice is shown), uploads (how the site shows a file and when it has finished reading it) |
| Applicant | custom widgets that need real clicks, uploads that ignore script-made events, declarations, no exact option |

Behavior that the design has to include, each found by a failing test:
- After a refused submission a site may parse the résumé again and overwrite a correction the applicant just made.
- An upload is visible only after the site has processed it, so an applicant's own attachment is noticed late.
- A script's click on a radio button produces *trusted* events: "trusted" alone doesn't identify the applicant.
- A page read a moment after a keystroke shows the applicant's own text as if the site had put it there; edits still being noted are
  waited for.
- Two files can have the same name: contents decide, also for noticing that a file was replaced.
- When a prepared answer isn't among a form's options, the applicant is asked once; their choice isn't a second warning.
- Edits can happen before the API first answers or while it is away; they are kept and sent later, as is a click on Submit.
- Chrome slows a page's timers to one a minute once it has been hidden for some minutes. The content script borrows the service
  worker's timers while hidden, and a silent page is asked before it counts as gone.
- Chrome refuses a notification with an unreadable icon. The first version's icon was broken, so **none** ever appeared; its test
  counted requests. Only accepted notifications count now, and a refusal is shown. Whether Windows displays an accepted one can't
  be known: the applicant confirms it.
- A site may keep changing a value back: after three tries the field is left to the applicant.

## Extension or Playwright
| | Extension | Playwright |
|---|---|---|
| Browser | the applicant's own, with their sign-ins | a separate one, `navigator.webdriver` is true |
| Shared page code | fills both | fills both |
| Stubborn controls | script events only; hands over | real input: strict upload and star rating worked |
| Applicant takes over | natural | possible, in a separate window |
| Upkeep | service-worker lifecycle, messages, pairing | browser versions, a desktop session outside Docker |
| Known risk | sites may distrust extensions too | Ashby reportedly rejects such sessions as spam |

The extension stays the first executor; Playwright stays the test tool.

## Not proven
- Any real employer platform. Fictional forms were written by the same hand as the code that fills them.
- The applicant's normal Windows Chrome was tested by hand only (below); automated tests used Chromium on Linux.
- A plausible but wrong answer with nothing to compare it with ("fun" as how you heard about a job) isn't detected. It reads
  "Entered by you", and nothing more is claimed.
- Hidden pages were tested in that Chromium with `tests/background.sh`: ten minutes behind another tab, timers measured at one a
  minute, also with the service worker stopped midway. A sleeping computer and Chrome's own tab freezing were not.
- The browser started with automation flags, so nothing is known about how a site rates an extension-filled form.

## Manual tests in Chrome (Windows)
**Reported by the applicant on 2026-12-30, version 0.0.2, fictional forms: all passed.** Installing and pairing; opening and
working through applications in order; filling, including embedded forms, dropdowns, checkboxes, radio buttons and demographics;
attaching résumés and cover letters; recovery after a refresh; manual edits being kept and validated again; detecting and recording a
submission; Windows notifications (after the icon fix and a Windows setting); Go to application; working in the background; and the
remaining acceptance scenarios. This shows feasibility on fictional forms, not compatibility with any employer's site.

**Version 0.0.3, the same day: passed as well**, including the added check whether the warnings (verified, entered or confirmed by the
applicant, conflicting) are clear and one decision settles each. No manual test is open.

To run it again: `cd prototypes/application-automation && ./start.sh`, load the printed folder in `chrome://extensions` (Developer mode,
**Load unpacked**), then pair it on `http://127.0.0.1:8411/`.

## Automated test results (final, version 0.0.3)
| Check | Result |
|---|---|
| `tests/test.sh`: type check, planner and API rules, browser tests | 30 of 30 and 31 of 31 passed |
| `tests/background.sh 10`: forms hidden for ten minutes with timers slowed to one a minute | 3 of 3 passed |
| `tests/careerops/run.sh`: CareerOps' own request protection | as described under "Security findings": changes refused, reads by an extension still possible |

## Kept and discarded
- **Keep, after review**: the protocol, the planner's rules and their tests, `src/page/`, the content script's loop, the worker's
  tab, claim and timer handling, the fictional forms and the browser tests.
- **Rewrite against the real application**: the API's state rules (the tests describe them), pairing, the side panel, the run page.
- **Discard once production replaces them**: the JSON state file, `run.html` and its scenario table, fixed key and ports. Until then
  everything stays, so the prototype can be reproduced from the repository.

## Phase 0B (read-only look at real forms)
The applicant opens about ten real Greenhouse postings from several employers in their own Chrome, and
a separate reader reports the question labels, control types, options, required marks and document fields it recognizes. It fills,
uploads, clicks and submits nothing, reads no values and stores no page content.
- It answers: do the reader and platform table hold; how often is a cover letter required, optional or absent; which questions repeat;
  which would CareerOps have to ask.
- Go on if nearly all standard controls are recognized with the right "required" mark; otherwise fix the reader first.
- Before it: read the platform's and employers' terms on automated access; a separate build without any code that fills or clicks,
  limited to Greenhouse's form addresses; no connection to CareerOps or its data; the applicant chooses every page.
- A first supervised real application is a separate decision. Before that also: read protection for the CareerOps API, encrypted
  storage, comparison with the real My Profile, and exact document versions.
