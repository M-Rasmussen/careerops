// Fictional forms in the shapes Greenhouse is known to use. Written from general knowledge, not copied from a real page, so passing
// here says nothing about real postings: the applicant's comparison does. Every "PRIVATE" text stands for something the applicant
// entered; none may ever be in a report.
const page = (title, body) => `<!doctype html><title>${title}</title><style>.vh{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}</style><body>${body}`;
const input = (id, label, required, more = "", type = "text") => `<div class="input-wrapper"><label id="${id}-label" for="${id}">${label}${required ? "<span>*</span>" : ""}</label>
  <input id="${id}" type="${type}" aria-required="${required}" ${more}></div>`;
const list = (id, label, required, chosen = "", section = "") => `<div class="select ${section}"><label id="${id}-label" for="${id}">${label}${required ? "<span>*</span>" : ""}</label>
  <div class="select__control">${chosen ? `<div class="select__single-value">${chosen}</div>` : '<div class="select__placeholder">Select...</div>'}<input id="${id}" class="vh" role="combobox" aria-expanded="false" aria-haspopup="true" aria-labelledby="${id}-label" aria-required="${required}">
  <button type="button" aria-label="Toggle flyout" aria-haspopup="true">v</button></div>${required ? '<input required tabindex="-1" aria-hidden="true" style="opacity:0;position:absolute">' : ""}</div>`;
const upload = (id, label, required, file = "") => `<div role="group" aria-labelledby="up-${id}"><div id="up-${id}">${label}${required ? "<span>*</span>" : ""}</div>
  <button type="button">Attach</button><label class="vh" for="${id}">Attach</label><input id="${id}" class="vh" type="file" accept=".pdf,.doc,.docx">
  <button type="button">Enter manually</button>${file && `<button type="button">${file}</button><p class="file-upload__filename">${file}</p>`}</div>`;

/** The current hosted page. */
export const modern = page("Job Application for Platform Engineer at Quince Orchard", `<img alt="Quince Orchard Logo" src="data:,"><h1>Platform Engineer</h1>
<form id="search"><input type="search" aria-label="Search jobs"></form>
<form id="application-form"><button type="button">Autofill with MyGreenhouse</button>
${input("first_name", "First Name", true, 'maxlength="255" value="PRIVATE-first"')}${input("email", "Email", true, 'value="PRIVATE@example.com"')}
<fieldset><legend>Phone</legend>${list("country", "Country", false, "PRIVATE-country")}${input("phone", "Phone", false, 'value="PRIVATE-phone"', "tel")}</fieldset>
${upload("resume", "Resume/CV", true, "PRIVATE-file.pdf")}${upload("cover_letter", "Cover Letter", false)}
${list("question_1", "Are you authorized to work in the United States?", true, "PRIVATE-choice")}
<div class="field-wrapper"><label for="question_2">Why do you want to join us?<span>*</span></label><textarea id="question_2" aria-required="true" maxlength="1000">PRIVATE-why</textarea></div>
<fieldset class="checkbox" aria-required="true"><legend>Which languages do you use?<span>*</span></legend>${["Python", "Go", "Rust"].map((o, i) => `<div><input type="checkbox" id="l${i}" name="l[]" checked><label for="l${i}">${o}</label></div>`).join("")}</fieldset>
<div id="later"></div>
<fieldset><legend>Have you worked here before?</legend>${["Yes", "No"].map((o, i) => `<input type="radio" name="w" id="w${i}"><label for="w${i}">${o}</label>`).join("")}</fieldset>
<div id="demographic-section">${list("d1", "How would you describe your gender identity?", false, "PRIVATE-gender")}${list("veteran_status", "Veteran Status", false)}</div>
<div><input type="checkbox" id="gdpr" aria-required="true"><label for="gdpr">I have read the privacy notice and agree to it<span>*</span></label></div>
<div><label>Rate your SQL</label><div role="slider" tabindex="0" aria-label="Rate your SQL" aria-valuenow="42" aria-valuetext="PRIVATE-slider">o</div></div>
<div aria-hidden="true" class="vh"><label for="trap">Website</label><input id="trap"></div><input type="hidden" name="token" value="PRIVATE-token">
<button type="submit">Submit application</button></form>`);

/** The older hosted page: labels around their controls, native lists, no ARIA. */
export const legacy = page("Job Application for Data Engineer at Tern Island", `<h1 class="app-title">Senior Data Engineer</h1><span class="company-name">at Tern Island</span>
<form id="application_form"><div class="field"><label>First Name <span class="asterisk">*</span><br><input name="job_application[first_name]" value="PRIVATE-first"></label></div>
<div class="field"><label>Email <span class="asterisk">*</span><input name="job_application[email]" type="email" value="PRIVATE"></label></div>
<fieldset id="resume_fieldset"><label>Resume/CV</label><p><button type="button">Attach</button><input type="file" name="job_application[resume]"></p></fieldset>
<div class="field"><label>Notes<textarea name="q0">PRIVATE-notes</textarea></label></div>
<div class="field"><label>Highest degree (optional)<select name="q1"><option value="">--</option><option value="1">Bachelor</option><option value="2" selected>PhD</option></select></label></div>
<div class="field"><label>Desired salary (optional) *<input name="q2"></label></div>
<div class="field"><div class="label">Shift preference</div><input name="q3"></div><div class="field"><p>PRIVATE-echo</p><input name="q4"></div>
<div class="field"><label for="nowhere">Portfolio files</label></div>
<iframe src="https://www.google.com/recaptcha/api2/anchor" width="10"></iframe></form>`);

/** Nothing is marked as required anywhere. */
export const unmarked = page("Careers", `<h1>Beekeeper</h1><form><div><label for="n">Name</label><input id="n"></div><div><label for="email">Email</label><input id="email"></div><div><label for="cv">Your CV</label><input id="cv" type="file"></div></form>`);
export const employer = page("Careers at Quince Orchard", `<h1>Join us</h1><form><input type="file"><input type="email" value="PRIVATE"></form><iframe id="grnhse_iframe" width="900" height="900"
  src="https://job-boards.greenhouse.io/embed/job_app?for=quince&token=4501&gh_src=PRIVATE-source"></iframe>`);
export const board = page("Jobs at Quince Orchard", "<h1>Open jobs</h1><form><input type=search aria-label=Search></form><a href=/quince/jobs/4501>Platform Engineer</a>");

const search = (id, label, required = true) => list(id, label, required).replace("select__control", "select__control css-1tag9");
/** Questions like those on ten real forms: words that once hid a dropdown, stars, explanations, education, messages. */
export const varied = page("Job Application for Data Analyst at Plum Harbor", `<h1>Data Analyst</h1><form>
${input("email", "Email", true, "", "email")}${list("candidate-location", "Location", true)}${search("a1", "Are you authorized to work in the country where the job is located?")}
${search("a2", "Race/Ethnicity", false)}${search("school--0", "School", false)}${search("degree--0", "Degree", false)}${search("a3", "Which office do you prefer?", false)}
<div class="field-wrapper"><label for="f1">Do you require sponsorship* for a visa?</label><input id="f1" aria-describedby="f1-d"><div id="f1-d"><p>*Sponsorship includes transfers.</p></div></div>
<div class="field-wrapper"><label for="f2">Do you need a permit*<span class="required">*</span></label><input id="f2"></div>
<div class="field-wrapper"><label for="f3">Notice period<sup>*</sup></label><input id="f3"></div>
<div class="field-wrapper"><label for="f4">Salary*</label><input id="f4" aria-describedby="f4-d"><p id="f4-d">* Yearly, before tax</p></div>
<div class="field-wrapper"><label for="f5">Nickname<span class="required">*</span></label><input id="f5" aria-required="false"></div>
<div class="field-wrapper"><label for="f6">Acknowledge, confirm and agree to the following statements<span>*</span></label><select id="f6"><option value="">Select</option><option>Yes</option><option>No</option></select><div class="question-description">1. The notice was read.</div></div>
<div class="field-wrapper"><label for="f7">I consent to receive recruiting SMS messages</label><input id="f7" type="checkbox"></div>
<div class="field-wrapper"><label for="f8">I consent to my demographic data being processed (gender, race)</label><input id="f8" type="checkbox"></div>
<div class="field-wrapper"><label for="f9">Region</label><select id="f9"></select></div>
<div class="field-wrapper"><label for="f10">Other Links</label><textarea id="f10"></textarea></div>
<div class="field-wrapper"><input id="f11" aria-label="Shade, PRIVATE-shade selected"></div>
${upload("resume", "Resume/CV", true)}<label for="resume_text">Enter manually</label><label for="cover_letter_text">Enter manually</label>
<button type="button">Add another</button><input type="email" aria-hidden="true" class="vh"></form>`);

const chip = (text) => `<div class="select__multi-value"><div class="select__multi-value__label">${text}</div><div role="button" class="select__multi-value__remove" aria-label="Remove ${text}">x</div></div>`;
/** One form, empty or answered. An answer shows up in every way a page is known to show one. */
export const answered = (full) => { const f = (text) => full ? text : ""; return page("Job Application for Tester at Plum Harbor", `<h1>Tester</h1><form>
<div class="field-wrapper ${f("field-error")}"><label for="email" class="${f("label--error")}">Email<span>*</span>${f('<span class="error-message">PRIVATE-mail is not valid</span>')}</label><input id="email" type="email" aria-describedby="email-error" ${f('aria-invalid="true" value="PRIVATE-mail"')}>
  <p id="email-error" class="helper-text helper-text--error" aria-live="polite">${f("PRIVATE-mail is not valid")}</p></div>
<div class="field-wrapper"><label for="nick">Nickname ${f("PRIVATE-floating")}</label><input id="nick"></div>
<div class="select"><label for="one">Which shift?</label><div class="select__control">${full ? '<div class="select__single-value">PRIVATE-shift</div>' : '<div class="select__placeholder">Select...</div>'}<input id="one" class="vh" role="combobox" ${f('aria-label="Which shift, PRIVATE-shift selected"')}></div>
  ${full ? "" : '<input required tabindex="-1" aria-hidden="true" style="opacity:0;position:absolute">'}<div aria-live="polite">${f("option PRIVATE-shift, selected")}</div></div>
<div class="select"><label for="many">Which colors? (up to 2)</label><div class="select__control">${full ? chip("PRIVATE-red") + chip("PRIVATE-blue") : '<div class="select__placeholder">Select...</div>'}<input id="many" class="vh" role="combobox"></div></div>
<div class="box"><div class="select__control">${full ? chip("PRIVATE-green") : '<div class="select__placeholder">Select...</div>'}<input id="nameless" class="vh" role="combobox"></div></div>
<div class="field-wrapper"><span id="menu-value-label">${f("PRIVATE-menu")}</span><input id="menu" role="combobox" aria-labelledby="menu-value-label"></div>
${upload("resume", "Resume/CV", true, f("PRIVATE resume.pdf"))}
<div class="box"><label for="extra">${full ? "PRIVATE extra.docx" : "Portfolio"}</label><input id="extra" type="file">${f('<p>PRIVATE extra.docx</p><a role="button">Remove PRIVATE extra.docx</a>')}</div>
<fieldset><legend>Tools*</legend>${["Hammer", "Saw"].map((o, i) => `<div class="${i ? "" : f("option--selected")}"><input type="checkbox" id="t${i}" ${i ? "" : f("checked")}><label for="t${i}" class="${i ? "" : f("selected")}"><span class="${i ? "" : f("selected-value")}">${o}</span></label></div>`).join("")}</fieldset>
<div class="field-wrapper"><label for="state">State</label><select id="state">${full ? '<option value="1">PRIVATE-state</option>' : '<option value="1">North</option><option value="2">South</option>'}</select></div>
<div id="eeoc_fields"><div class="field"><label for="hl">Are you Hispanic or Latino?</label><select id="hl"><option>Yes</option><option>No</option></select></div>
  ${full ? '<div class="field"><label for="race">Please identify your race</label><select id="race"><option>PRIVATE-race</option></select></div>' : '<div class="field"><label for="vet">Veteran status</label><select id="vet"><option>Yes</option><option>No</option></select></div>'}</div>
<label for="gone">${f("PRIVATE-stray")}</label><button type="button">${full ? "Edit PRIVATE-button" : "Attach"}</button>${f('<button type="button" aria-label="Clear PRIVATE-clear">x</button><span role="button">PRIVATE-token ×</span>')}</form>`); };

/** An upload once a file is in it: the control is gone, the name and a Remove button are there. */
const attached = (id, label, required, file) => `<div role="group" aria-labelledby="upload-label-${id}" class="file-upload"><div id="upload-label-${id}" class="label upload-label">${label}${required ? '<span class="required">*</span>' : ""}</div>
  <div class="file-upload__filename"><p>${file}</p><button type="button" aria-label="Remove file">x</button></div></div>`;
const empty = (id, label, required) => attached(id, label, required, "").replace(/<div class="file-upload__filename">.*<\/div>(?=<\/div>)/s,
  `<button type="button">Attach</button><label class="vh" for="${id}">Attach</label><input id="${id}" class="vh" type="file" accept=".pdf"><button type="button">Enter manually</button>`);
const fields = (full) => `${input("first_name", "First Name", true, full ? 'value="PRIVATE-first"' : "")}${input("email", "Email", true, full ? 'value="PRIVATE@example.com"' : "", "email")}
${full ? attached("resume", "Resume/CV", true, "PRIVATE other employer.pdf") : empty("resume", "Resume/CV", true)}${empty("cover_letter", "Cover Letter", false)}
${list("degree--0", "Degree", false, full ? "PRIVATE-degree" : "")}${list("q1", "Are you willing to relocate?", true)}`;
/** A form that a site fills by itself, late, once the applicant enters the first field; then it draws everything again. */
export const autofill = (full) => page("Job Application for Tester at Plum Harbor", `<h1>Tester</h1><form>${fields(full)}</form><script>
  document.querySelector("form").addEventListener("focusin", () => { setTimeout(() => { document.querySelector("form").innerHTML = ${JSON.stringify(fields(true)).replace(/<\//g, "<\\/")}; document.title += " "; }, 2500); }, { once: true });</script>`);
