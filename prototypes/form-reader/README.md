# Form reader (Phase 0B)

A read-only Chrome extension that describes the Greenhouse application form **you** opened: questions, required marks, control types,
choices, limits and documents. It answers one question before any production work: can CareerOps read real forms reliably?

**It can't** fill, click, upload or submit; read what you entered, chose or attached; reach a network, CareerOps or any file; or store
anything. Text that may contain an answer isn't repeated. Its only permission is the side panel, and it runs only on `boards.` and
`job-boards.greenhouse.io` (and their `.eu.` hosts), also when an employer embeds such a form. `tests/readonly.mjs` checks this in the source. There is no build step: Chrome loads the
files in `extension/` as they are.

## Install
1. In Chrome open `chrome://extensions` and turn on **Developer mode**. Turn off the Phase 0A prototype if it is still there.
2. **Load unpacked** and choose the `extension` folder. From Windows with WSL: `\\wsl.localhost\<distribution>\...\prototypes\form-reader\extension`.
3. Pin it. Its icon opens the report beside the page.

## Use
1. Open a Greenhouse posting yourself and, if needed, click its Apply button. Click the reader's icon **before you enter anything**: what it sees first
   is what it keeps. The report updates by itself.
2. Go down the form and the list together. Tick **Wrong** where they differ; write down what is missing.
3. Click **Copy report** and paste it into a file of your own before you leave the page. Never put reports into the repository.

Don't submit, and preferably enter nothing. Don't sign in to My Greenhouse in that tab. To see a dropdown's choices, open it while
nothing is typed or chosen in it, and close it again. Every dropdown says what is known about its choices.

**Limits:** if the form already has answers when the reader first sees it, an answer the page wrote into a label, or a list or question
that an answer brought up, looks like part of the form. Sites also fill forms by themselves, sometimes when you enter the first field,
and may attach an older résumé. The reader says that a file is attached, never which one: check it yourself. A question that appears later can hint at the answer before it.

## Tests
`tests/test.sh`: source checks, then browser tests on fictional forms in a container without a network. It uses the test image and
`node_modules` of `../application-automation`. The fictional forms were written from general knowledge, not from real pages.
