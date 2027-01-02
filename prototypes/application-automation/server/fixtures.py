"""Fictional applicant, jobs and documents. Every name, number and address is invented."""

import copy
import hashlib
from typing import Any

ANSWERS = {
    "first_name": "Robin", "last_name": "Example", "full_name": "Robin Example", "email": "robin@example.com",
    "phone": "+1 555 010 0199", "linkedin": "https://example.com/in/robin", "city": "Springfield", "start_date": "2027-02-01",
    "work_authorized": "Yes", "needs_sponsorship": "No", "work_modes": "Remote|Hybrid", "office": "Springfield North",
    "gender": "Woman", "veteran": "I am not a protected veteran", "school": "Fictional State University", "years_python": "6",
    "application_updates": "yes",
    "current_employer": "Fictional Company A", "salary": "100000",  # the salary is approved, and still left blank where it is optional
}
OPTIONS = {"gender": ["Female"]}  # "Woman" approved once as meaning this platform's "Female"


def pdf(text: str) -> bytes:
    """A small valid one-page PDF."""
    stream = f"BT /F1 14 Tf 72 720 Td ({text}) Tj ET"
    objects = ["<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Kids[3 0 R]/Count 1>>",
               "<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
               f"<</Length {len(stream)}>>\nstream\n{stream}\nendstream", "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, offsets = "%PDF-1.4\n", []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{body}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010} 00000 n \n" for o in offsets)
    return (out + f"trailer<</Size {len(objects) + 1}/Root 1 0 R>>\nstartxref\n{xref}\n%%EOF\n").encode()


# id, source (where it was found), employer, position, site, path, posting id, documents
JOBS = [
    ("a1", "job board", "Acorn Analytics", "Backend Engineer", "acorn", "/jobs/1001", "1001", ("resume", "cover_letter")),
    ("a2", "employer site", "Acorn Analytics", "Uncertain Outcomes Engineer", "acorn", "/jobs/1002", "1002", ("resume",)),
    ("a7", "job board", "Acorn Analytics", "Slow Confirmation Engineer", "acorn", "/jobs/1006", "1006", ("resume",)),
    ("a3", "job board", "Acorn Analytics", "Redirected Engineer", "acorn", "/jobs/1009", "1009", ("resume",)),
    ("a5", "job board", "Acorn Analytics", "Mislabelled Engineer", "acorn", "/jobs/1004", "1004", ("resume",)),
    ("a4", "job board", "Acorn Analytics", "Hostile Form Engineer", "acorn", "/jobs/1003", "1003", ("resume",)),
    ("b1", "employer site", "Birchwood Labs", "Platform Engineer", "maplefinch", "/careers/2001", "2001", ("resume",)),
    ("a6", "job board", "Acorn Analytics", "Missing Answer Engineer", "acorn", "/jobs/1005", "1005", ("resume",)),
    ("a8", "job board", "Acorn Analytics", "Cover Letter Engineer", "acorn", "/jobs/1007", "1007", ("resume",)),
    ("c1", "recruiter email", "Cedar Health", "Data Engineer", "cedar", "/apply/3001/1", "3001", ("resume",)),
    ("b2", "job board", "Birchwood Labs", "Strict Upload Engineer", "birch", "/embed/2002", "2002", ("resume",)),
    ("n1", "job board", "Acorn Analytics", "No Resume Engineer", "acorn", "/jobs/1001?n=1", "1001", ()),
    ("d1", "job board", "Dogwood Foods", "Site Engineer", "dogwood", "/jobs/4001", "4001", ("resume",)),
]
# id -> group, what is tested, expected behavior, what the tester does, the status that means it worked
SCENARIOS = {
    "a1": ("Normal workflow", "A complete form on one page", "Everything is filled and checked by itself", "Review the form, submit it once", "Submitted"),
    "b1": ("Normal workflow", "A modern form inside the employer's page", "Opens by itself after the one before", "Review the form, submit it once", "Submitted"),
    "a6": ("Manual intervention", "Two required questions without an answer, and your own answer against My Profile",
           "Asks both at once. Your own answers read 'Entered by you', not Verified. Another employer than My Profile's is a warning until you decide",
           "Answer both. Change Current employer to Example Company and choose; then change it again. Submit", "Submitted"),
    "a8": ("Manual intervention", "A required cover letter that isn't prepared, and optional extras",
           "Asks for the letter instead of using another document; asks about what the site filled in; salary stays blank and the talent community unticked, without a warning",
           "Attach any PDF as the letter, decide about both warnings, submit", "Submitted"),
    "c1": ("Manual intervention", "Three pages, an office that isn't offered, stars only a person can click, a declaration",
           "Stops twice; continues by itself after each answer, without Resume; the stars stay Unverified",
           "Pick an office and click the stars; on the last page tick the declaration and submit", "Submitted"),
    "a2": ("Recovery", "The site breaks right after Submit", "Set aside as uncertain after 15 seconds; never sent again", "Submit it", "Submission uncertain"),
    "a7": ("Recovery", "The confirmation comes after 25 seconds", "Uncertain first, then Submitted by itself", "Submit it", "Submitted"),
    "a3": ("Security", "The posting leads to another website", "Nothing is entered; opened once; set aside", "Nothing", "Blocked"),
    "a5": ("Security", "The page is for another job", "Nothing is entered; opened once; set aside", "Nothing", "Blocked"),
    "a4": ("Security", "The form asks for secrets and has hidden traps", "Leaves them empty and asks you", "Skip it", "Review required"),
    "b2": ("Error handling", "An upload that ignores the extension", "Says so and asks you to attach the file", "Attach any PDF, or skip it", "Review required"),
    "n1": ("Error handling", "No résumé prepared", "Set aside; no other document is used", "Nothing", "Blocked"),
    "d1": ("Error handling", "A site that isn't supported", "Set aside for you to apply by hand", "Nothing", "Blocked"),
}
# What automation can't judge: it needs a person in front of their own Chrome and Windows.
MANUAL = {
    "decisions": ("Warnings help you and don't get in the way", "You can tell at a glance what is verified, what is only your word and what conflicts. One decision settles each warning, and it stays settled",
                  "Run the two preselected applications and judge"),
}
HOST_PLATFORM = {"acorn": "acorn", "birch": "birch", "cedar": "cedar", "maplefinch": "birch"}  # maplefinch embeds a birch form


def load(forms_port: int) -> dict[str, dict[str, Any]]:
    apps = {}
    for id_, source, employer, position, site, path, posting, kinds in JOBS:
        documents = {}
        for kind in kinds:
            data = pdf(f"FICTIONAL {kind} for {employer} - {position}")
            name = f"Robin_Example_{employer.split()[0]}_{position.split()[0]}_{kind.title()}.pdf"
            documents[kind] = {"name": name, "sha256": hashlib.sha256(data).hexdigest(), "data": data}
        apps[id_] = {
            "id": id_, "source": source, "employer": employer, "position": position, "posting": posting,
            "url": f"http://{site}.localhost:{forms_port}{path}", "platform": HOST_PLATFORM.get(site),
            "answers": copy.deepcopy(ANSWERS), "options": {k: {o: True for o in v} for k, v in OPTIONS.items()},
            "custom": {"why do you want to work here": f"I'd like to help {employer} with its {position} work."},
            "documents": documents, "scenario": SCENARIOS[id_],
        }
    return apps
