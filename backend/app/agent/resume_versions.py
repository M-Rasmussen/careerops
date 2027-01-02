"""Prompt-version dispatch for resume drafts. A draft is always read, checked, edited, approved and assembled with the
version it records, never the current default. PROMPT_VERSION here is the default for new generations (resume-draft-v6:
v5's schema, checks and rendering with one-page, tailoring instructions); earlier versions stay available for existing drafts and the benchmark's --prompt."""

from typing import Any

from app.agent import resume_draft as v4
from app.agent import resume_draft_v5 as v5
from app.agent.resume_facts import ResumeEvidence

PROMPT_VERSION = v5.PROMPT_VERSION_V13  # new generations; earlier drafts keep their own recorded version
REVISE_PROMPT_VERSION = v5.PROMPT_VERSION_REVISE_V7  # new revisions (of any v5-family draft)
CORRECT_PROMPT_VERSION = v5.PROMPT_VERSION_CORRECT_V2  # Phase 5: the one combined correction after review
SYSTEM_PROMPTS = {**v4.SYSTEM_PROMPTS, **v5.SYSTEM_PROMPTS}
Output = v4.ResumeDraftOutput | v5.ResumeDraftOutputV5
Generated = v4.GeneratedResume | v5.GeneratedResumeV5


def output_model(prompt_version: str) -> type[v4.ResumeDraftOutput] | type[v5.ResumeDraftOutputV5]:
    if prompt_version in v5.FAMILY:
        return v5.ResumeDraftOutputV5
    if prompt_version in v4.SYSTEM_PROMPTS:
        return v4.ResumeDraftOutput
    raise KeyError(prompt_version)  # an unknown version is a programming error, never guessed


def parse(prompt_version: str, data: Any) -> Output:
    return output_model(prompt_version).model_validate(data)


def response_format(prompt_version: str) -> dict[str, Any]:
    return v5.response_format(prompt_version) if prompt_version in v5.FAMILY else v4.response_format()


def build_messages(evidence: ResumeEvidence, company: str, title: str, description: str | None,
                   prompt_version: str, revision: dict[str, Any] | None = None) -> list[dict[str, str]]:
    if prompt_version in v5.FAMILY:
        return v5.build_messages(evidence, company, title, description, prompt_version, revision)
    return v4.build_messages(evidence, company, title, description, prompt_version)


def check(evidence: ResumeEvidence, output: Output) -> v4.ValidationReport:
    return v5.check(evidence, output) if isinstance(output, v5.ResumeDraftOutputV5) else v4.check(evidence, output)


def assemble(evidence: ResumeEvidence, output: Output, original: Output | None, prompt_version: str) -> Generated:
    if not isinstance(output, output_model(prompt_version)):
        raise TypeError(f"{type(output).__name__} isn't the output of {prompt_version}")
    if isinstance(output, v5.ResumeDraftOutputV5):
        return v5.assemble(evidence, output, original, prompt_version)  # type: ignore[arg-type]
    return v4.assemble(evidence, output, original, prompt_version)  # type: ignore[arg-type]


def review(evidence: ResumeEvidence, content: Output, generated: Output | None,
           earlier: tuple[set[str], set[str]] = (set(), set())) -> v4.ValidationReport:
    """The advisory checks of saved content: v5-family lines and skills the applicant wrote (here or in an earlier
    revision, `earlier`) are theirs (no claim checks)."""
    report = check(evidence, content)
    if isinstance(content, v5.ResumeDraftOutputV5) and isinstance(generated, v5.ResumeDraftOutputV5):
        return v5.user_authored(report, content, generated, earlier)
    return report
