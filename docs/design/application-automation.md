# Application automation

Supervised application runs: CareerOps opens each prepared application, fills it from approved answers and documents, and
stops. The applicant reviews it and clicks Submit. **Status: Phase 0A (feasibility prototype in
`prototypes/application-automation/`, fictional forms only) is complete as of 2026-12-30 and frozen. Phase 0B (reading real forms) has met
its objectives. Of the production roadmap only Phase 1A, read protection for the API, is implemented; nothing that fills or submits
applications is part of CareerOps.**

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
Measured with CareerOps' real middleware, the frontend's real proxy and a real extension (`tests/careerops/run.sh`, which fails when a
result changes). The same on both ports:

| Request | Sec-Fetch-Site | Before Phase 1A | Since Phase 1A |
|---|---|---|---|
| Extension in the background, GET | `none` | **allowed, any route** | refused, also with the header |
| Extension in the background, POST | `none` | refused | refused |
| Another local site | `same-site` | blocked by the browser | blocked by the browser |
| An API address opened in a tab | `none` | **shown** | refused |
| CareerOps' own page | `same-origin` | allowed | allowed |

- **Phase 1A, implemented**: the check that changes always needed applies to every request, on every present and future route. Exceptions,
  GET only and without application data: health, the API's description, the two sign-in callbacks. No login, no secret: it tells where a
  request comes from, not who sends it.
- **Still possible**: an extension that is allowed on `127.0.0.1` and works inside an open CareerOps page, where its requests look like the
  page's own (measured: it can read); one that rewrites request headers; any other program on the computer. No login-free local
  application can stop these. Such extensions have to be limited in Chrome ("Site access").
- **Phase 2B, not implemented**: CareerOps' own extension gets routes of its own with its exact origin, a paired token and one attempt's
  data. Chrome's host permissions ignore paths, so "only `/ext`" can't be expressed there; the server has to enforce it. Phase 1A gives
  no extension any access.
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
- Filling any real employer platform. Fictional forms were written by the same hand as the code that fills them.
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
| `tests/careerops/run.sh`: CareerOps' own request protection | as described under "Security findings"; then, reads by an extension were still possible |

## Kept and discarded
- **Keep, after review**: the protocol, the planner's rules and their tests, `src/page/`, the content script's loop, the worker's
  tab, claim and timer handling, the fictional forms and the browser tests.
- **Rewrite against the real application**: the API's state rules (the tests describe them), pairing, the side panel, the run page.
- **Discard once production replaces them**: the JSON state file, `run.html` and its scenario table, fixed key and ports. Until then
  everything stays, so the prototype can be reproduced from the repository.

## Phase 0B: reading real forms
**Status: objectives met, closed on 2026-12-30.** The applicant read ten real Greenhouse forms with version 0.1.0 and three of them again
with 0.2.0. **Version 0.3.0 (`prototypes/form-reader/`) corrects what that showed. It passed its tests on fictional forms and has not been
verified on a real form yet.**

**Boundaries**
- Separate extension, sharing no code with the prototype that fills forms. One permission (side panel), four Greenhouse hosts, no
  network (its content policy forbids connections), no storage, no CareerOps address. It reads the Greenhouse frame inside an employer's
  page, not the employer's page. From the address only the board and the posting number are kept.
- A source check fails on code that could read an entry, touch a page or reach a network.

**Privacy.** Version 0.1.0 repeated a chosen demographic value from a button's caption ("Remove ..."). The cause was general: it listed
what to leave out. Since 0.2.0 it repeats only text from places that name questions, as it was before anything was answered.
- Captions come from a fixed list. Messages, chosen values, file names and accessibility labels are never repeated.
- A list that opens is read only while nothing is typed or chosen in it, because a filtered or shortened list shows the answer. Only a
  question's first choices are kept. Location and school searches are never read.
- A "required" mark that disappears with the answer is remembered. Voluntary questions that appear or go away after an answer aren't
  reported, as which one follows can show the answer.
- A test compares the report before and after a form is answered; removing any one of six protections makes it fail.
- **Limits**: an answer written as plain text into a label, and lists or voluntary questions an answer had already changed, can't be told
  apart when the reader first sees the form afterwards. Open it before entering anything. Another question that appears later is listed,
  and can hint at the answer before it; the report says so.

**Ten real forms** (half of them embedded; the figures are the reader's)
- 228 questions, every control recognized. One question was seen to appear only after an answer.
- Compared once, on 2026-12-30, with the questions the public Job Board API lists for the same postings (208): **the number of
  questions fits for all ten, and required and optional fit as far as the API states them.** For one form it doesn't say which of six
  education fields are required; on two forms it leaves voluntary questions unstated. The 20 the API doesn't list are the phone's
  country list (10), education fields (8), a consent box for demographic data, and the separate Hispanic/Latino question of the US form. The comparison used the reader's counts
  and the applicant's notes, not each label, and what the 20 are is partly inferred from the numbers.
- Three "optional" résumés were right: the API says optional as well.
- Every dropdown missing from both of the reader's lists contained "country", "location", "city" (also in "ethnicity") or "school".
- Settled on the second visit: a form can ask for degree and discipline without a school, and the API's flag for demographic consent
  doesn't mean that a consent box is shown.

**Autofill on real forms (second visit)**
- *Observed*: the applicant was signed in to My Greenhouse. Entering the first field filled the form, and on two forms a résumé written for
  another employer was attached without any upload. The reader then lost the résumé on one form and reported "not asked for" on another.
  Six lists on one form stayed "not read" although the applicant had opened them.
- *Confirmed on fictional forms only*: a page that removes its upload control once a file is attached produced both résumé reports (all
  versions before 0.3.0 looked for that control). A list open for less than the 1.5 s between two looks was missed.
- *Suspected*: the platform account did the filling; the real pages remove their control in this way; the six lists were open too
  briefly, or already had an answer, in which case they are left unread on purpose.
- *Unexplained*: one form with an attached résumé was reported correctly even before the correction.
- *Corrected in 0.3.0*: an upload place is also found by its name or by signs of a file. Reported apart: whether a document was found,
  required or optional, whether a file is attached (yes, none seen, can't be seen, unknown), and that its identity can't be verified. A list
  that opens is noticed at once. Questions are recognized again when a form is redrawn.
- *Limits*: the reader can't tell who filled a field, and the fictional autofill is a reconstruction.

**What the API can and can't tell.** It gives label, required, type, every fixed choice, one or several answers, explanations, voluntary
questions and whether education is asked for. It doesn't give: which education fields and which of them are required, the phone's country
list, a limit such as "up to 2" (only in the words), which question depends on which, or anything about how the page behaves. For some
voluntary questions "required" is empty. **Decision for production: the API's list is read during preparation; the page is still read in
the run, and a difference needs the applicant.**

**Terms, read on 2026-12-30** (not legal advice)
- [My Greenhouse User Agreement](https://my.greenhouse.io/users/agreement) (effective January 29, 2025), section 3: no "automated means,
  including spiders, robots, crawlers, or similar means or processes to access or use the Services". It defines the Services as My
  Greenhouse. The reader doesn't run there, and the applicant shouldn't sign in to it while testing.
- [Greenhouse's legal page](https://www.greenhouse.com/legal) links no separate terms for hosted postings or acceptable use. Nothing found
  forbids reading a posting one opened. An employer's own site may have terms; the applicant should skip a posting that forbids it.
- This covers reading only. **Filling is a new question**: whether "automated means" would reach the "Autofill with MyGreenhouse" path,
  and what employers' terms say, has to be answered before any supervised real application.

A first supervised real application is a separate decision.

## Production roadmap (approved in principle; each phase starts only on an explicit request)
| Phase | Content |
|---|---|
| 1A | Read protection for the API (implemented, see "Security findings") |
| 1B | Job identity; an application's destination that can be edited and is validated |
| 1C | A posting's questions before applying, from Greenhouse's public API, read-only |
| 2A | Approved answers and preferences |
| 2B | Restricted connection for the extension, application attempts, reliable submission record |
| 2C | Supervised filling, including autofill by others as below, fictional forms first, then one real application with separate approval |

Later, each separately: compensation preferences, Gmail reconciliation, Ashby and Lever, jobs captured or added by hand, applications
submitted outside CareerOps, further platforms, and an assessment of automatic submission where it is permitted and possible. All ten
forms loaded a CAPTCHA component, so nothing may rely on that.

### Living with autofill (required, not built)
The platform, the browser or a saved profile can fill a form before, during and after CareerOps does. The order of a run:
1. Read the form as it is, with what is already in it.
2. Enter the first field, so that an autofill tied to it happens now and not later. Then wait until the form stops changing. No fixed
   time proves that it has finished, so every later step assumes it may still come.
3. Compare everything there with the approved answers. Fill what is missing and settle conflicts as the applicant's preferences say.
4. Attach the exact documents, then read the whole form back.
5. Keep checking until Submit. A change that comes later is found and takes "Ready to submit" away until it is settled.

**Documents**
- An attachment that was already there is never taken as right, and never because of its name: the page doesn't give its contents.
- It is replaced when the applicant has allowed that once as a preference: take the old one out, attach the exact version (SHA-256 of what
  was handed over), see that the page took it and the old one is gone. If that can't be shown, it is flagged for review.
- The upload area is watched afterwards. An older document that comes back is replaced once more, then flagged.

**Answers**
- Changes have three sources: CareerOps, the applicant, anything else. A change counts as the applicant's only when it follows their own
  typing or choice in that field; if that is unclear, it is shown and not replaced. The prototype doesn't do this yet: it takes every
  change that isn't its own for the applicant's, which would protect a wrong autofill.
- A field that something else changes again is corrected once. After that it is a warning, so two programs never fill against each other.
- The applicant's own changes are kept. Demographic answers, declarations and consent are never replaced silently, whoever filled them.
- None of this adds a confirmation: only what stays unclear is shown, in the one review before the one manual Submit.

**Requirements from the real forms**, in addition to those above:
- Source, platform and executor stay separate. An employer's name, its board's name and its domain can all differ. A job added by hand
  gets the same treatment as a discovered one.
- Résumé and tailored cover letter are prepared whenever the form accepts them. A missing optional document never blocks.
- Work authorization, sponsorship now, sponsorship later, visa status and citizenship are separate answers; none is inferred from
  another. So are residence, relocation and office days, and professional, academic and personal project experience.
- "No record of an earlier application" is never answered as "never applied".
- A required consent question isn't a consent. Privacy notice, recruiting messages, marketing and demographic processing are separate.
- One or several answers, limits, "prefer not to answer" and choices that exclude each other are known per question, or "unknown".
- When an answer makes questions appear or go away, the form is read again, dependent answers are checked again, and the applicant's
  own corrections stay where they still apply.
- Education and employment repeat, one group of fields per record, filled from My Profile.
- Sensitive answers only as the applicant approved them, for exactly that question. An answer or correction is entered once.
- One review, one manual Submit; notifications as decided above.
