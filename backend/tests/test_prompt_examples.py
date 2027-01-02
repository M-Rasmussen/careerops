"""Prompt examples describe made-up applicants, and earlier prompt versions stay exactly as they were. No model calls."""

import hashlib
import re

from app.agent import assistant_chat, cover_letter, orchestrator, resume_review
from app.agent import resume_draft_v5 as v5
from app.agent import resume_versions as versions

# sha256 of each prompt before v13 (v2-v4: test_resume_composition_foundations). A change belongs in a new version.
EARLIER = {
    "resume-draft-v5": "afe25f9ab71057c09e47b590ab4e15cd2a91c731cfc7cac1ab330174767b2900",
    "resume-draft-v6": "9ed4952f775ddaa232805cfcca29781180cf020ce795906e84fe2ffce1ab753b",
    "resume-draft-v7": "f4b9328772c96c742ac67831deadd43ea21c3b9028ec085e89c9b0dc5a435850",
    "resume-revise-v1": "6ad0045c538d842ef89787e503d14466c97410eefb849a721981595603be11b5",
    "resume-draft-v8": "0528516b5e9ee3fcf449a831b692d39fdd8bc473b0371f627b0b15c8e316e1ed",
    "resume-revise-v2": "36fda9b9a9c635c272b322425ff140872016a87e4e834b95d91618e61934e4df",
    "resume-draft-v9": "fc3905616696ddd2b40c2d63210bce01dd476acec59f0becce3fcf5ed63c9512",
    "resume-revise-v3": "920cd1cd8bfb3f79d3b9a84dd075f2d02e0c446f598e164e48b38587ebb16b29",
    "resume-draft-v10": "fc3905616696ddd2b40c2d63210bce01dd476acec59f0becce3fcf5ed63c9512",
    "resume-revise-v4": "920cd1cd8bfb3f79d3b9a84dd075f2d02e0c446f598e164e48b38587ebb16b29",
    "resume-draft-v11": "6f58f488f5432bf7832348ed8f53d90bb131434a748c6b46310c2dcea505c517",
    "resume-revise-v5": "0ec8c1b70f854274b56d599f841deceb76164c4bcc79b521e1e691b03a3f65fc",
    "resume-draft-v12": "c9905fd5149fd183d7e104a25418080691c0785d8969f765d8042defb8813e42",
    "resume-revise-v6": "9bf79e7f1653b5b167438003bfd469002f8e8c6c7b1efa1330085d91fde8e07a",
    "resume-correct-v1": "2593f0d96781b3fa68f36736e0dacb614c1b2f2bd149cdd1255f75379c6da28f",
}
# Examples of earlier versions that resembled one real career: they must not reach what runs now.
REPLACED = re.compile(r"TIAA|AT&T|Salesforce|\bApex\b|Process Builder|50\+ legacy|FastAPI|\b4\+ years|immutable approval|acceptance\s+criteria")


def test_earlier_resume_prompts_are_unchanged() -> None:
    assert {v: hashlib.sha256(versions.SYSTEM_PROMPTS[v].encode()).hexdigest() for v in EARLIER} == EARLIER


def test_the_prompts_in_use_have_only_made_up_examples() -> None:
    current = {v: versions.SYSTEM_PROMPTS[v] for v in (versions.PROMPT_VERSION, versions.REVISE_PROMPT_VERSION,
                                                       versions.CORRECT_PROMPT_VERSION)}
    assert REPLACED.search(v5.SYSTEM_PROMPT_V12) and len(current) == 3 and not current.keys() & EARLIER.keys()
    current |= {"chat": assistant_chat.SYSTEM_PROMPT, "review": resume_review.SYSTEM_PROMPT, "letter": cover_letter.SYSTEM_PROMPT,
                "letter revision": cover_letter.REVISE_PROMPT, "matching": orchestrator.SYSTEM_PROMPT}
    assert {name: REPLACED.findall(text) for name, text in current.items() if REPLACED.search(text)} == {}


def test_only_the_examples_differ_from_the_previous_versions() -> None:
    for new, old, swaps in ((v5.SYSTEM_PROMPT_V13, v5.SYSTEM_PROMPT_V12, v5.FICTIONAL_EXAMPLES),
                            (v5.SYSTEM_PROMPT_REVISE_V7, v5.SYSTEM_PROMPT_REVISE_V6, v5.FICTIONAL_EXAMPLES),
                            (v5.SYSTEM_PROMPT_CORRECT_V2, v5.SYSTEM_PROMPT_CORRECT, (*v5.FICTIONAL_EXAMPLES, *v5.FICTIONAL_CORRECTION))):
        for before, after in swaps:
            assert new.count(after) == 1
            new = new.replace(after, before)
        assert new == old
    for new_version, old_version in (("resume-draft-v13", "resume-draft-v12"), ("resume-revise-v7", "resume-revise-v6"),
                                     ("resume-correct-v2", "resume-correct-v1")):  # same schema, context, checks and renderer
        assert versions.response_format(new_version) == versions.response_format(old_version)
        for group in (v5.INTERVIEW_VERSIONS, v5.RENDER_V4_VERSIONS, v5.V8_VERSIONS, v5.REVISING, v5.FAMILY, v5.BASELINE_VERSIONS,
                      v5.REVISE_VERSIONS):
            assert (new_version in group) == (old_version in group)
