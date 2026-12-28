from types import SimpleNamespace

import pytest

from app.schemas import DiscoveryFilters
from app.services.aggregators import jsearch_queries
from app.services.discovery_filters import evaluate, in_us, location_fit, seniority_levels


def job(**kw: object) -> SimpleNamespace:
    base = dict(title="Backend Engineer", location=None, workplace_type=None,
                salary_min=None, salary_max=None, salary_currency=None, salary_interval=None)
    return SimpleNamespace(**{**base, **kw})


def criteria(**kw: object) -> dict:
    # Role families and geographies default to "all" in the app; these tests opt in explicitly.
    return DiscoveryFilters(**{"role_families": [], "geographies": [], **kw}).model_dump()


def test_no_filters_matches_everything() -> None:
    assert evaluate(job(), criteria()) == ("match", ["No filters configured"])


def test_title_keywords_use_word_boundaries() -> None:
    c = criteria(title_keywords=["Go", "Python"])
    assert evaluate(job(title="Python Developer"), c) == ("match", ['Title matches "Python"'])
    assert evaluate(job(title="Google Ads Specialist"), c)[0] == "rejected"
    assert evaluate(job(title="Go Engineer"), c)[0] == "match"


def test_excluded_keyword_rejects_with_reason() -> None:
    result, reasons = evaluate(job(title="Senior Java Engineer"), criteria(excluded_keywords=["java"]))
    assert result == "rejected"
    assert reasons == ['Title contains excluded keyword "java"']


def test_missing_workplace_and_location_are_unknown_not_rejected() -> None:
    result, reasons = evaluate(job(), criteria(workplace_types=["remote"], locations=["Denver"]))
    assert result == "unknown"
    assert set(reasons) == {"Workplace type not stated", "Location not stated"}


def test_workplace_type_and_location() -> None:
    c = criteria(workplace_types=["remote", "hybrid"], locations=["Denver"])
    assert evaluate(job(workplace_type="onsite", location="Denver, CO"), c)[0] == "rejected"
    assert evaluate(job(workplace_type="hybrid", location="Denver, CO"), c)[0] == "match"
    assert evaluate(job(workplace_type="hybrid", location="Austin, TX"), c)[0] == "rejected"
    # An accepted remote job passes regardless of its listed location.
    assert evaluate(job(workplace_type="remote", location="Remote - Canada"), c)[0] == "match"


def test_seniority() -> None:
    assert seniority_levels("Sr. Software Engineer") == {"senior"}
    assert seniority_levels("Software Engineer, Israel") == set()
    assert seniority_levels("Staff Engineer") == {"staff"}
    c = criteria(seniority=["entry", "senior"])
    assert evaluate(job(title="Senior Backend Engineer"), c)[0] == "match"
    assert evaluate(job(title="Engineering Manager"), c) == ("rejected", ["Seniority is manager"])
    assert evaluate(job(title="Backend Engineer"), c) == ("unknown", ["Seniority not stated"])


@pytest.mark.parametrize(
    ("salary", "expected"),
    [
        (dict(salary_min=100_000, salary_max=140_000, salary_currency="USD", salary_interval="per-year-salary"), "match"),
        (dict(salary_min=70_000, salary_max=90_000, salary_currency="USD", salary_interval="per-year-salary"), "rejected"),
        (dict(), "unknown"),  # not stated
        (dict(salary_min=60, salary_max=80, salary_currency="USD", salary_interval="per-hour-wage"), "unknown"),
        (dict(salary_min=150_000, salary_max=200_000, salary_currency="EUR", salary_interval="per-year-salary"), "unknown"),
    ],
)
def test_salary_minimum_only_uses_comparable_data(salary: dict, expected: str) -> None:
    assert evaluate(job(**salary), criteria(min_salary=120_000))[0] == expected


def test_rejection_lists_all_reasons() -> None:
    result, reasons = evaluate(
        job(title="Java Manager", workplace_type="onsite"),
        criteria(excluded_keywords=["Java"], workplace_types=["remote"], min_salary=1),
    )
    assert result == "rejected"
    assert len(reasons) == 3  # excluded keyword, workplace type, unknown salary


def test_geographies() -> None:
    c = criteria(geographies=["nj", "nyc", "remote_us"])
    assert evaluate(job(location="Jersey City, NJ", workplace_type="hybrid"), c)[0] == "match"
    assert evaluate(job(location="Brooklyn, NY"), c)[0] == "match"
    assert evaluate(job(location="Albany, NY"), c)[0] == "rejected"  # New York State, not the NYC area
    assert evaluate(job(location="Remote - United States", workplace_type="remote"), c)[0] == "match"
    assert evaluate(job(location="Remote - Canada", workplace_type="remote"), c)[0] == "rejected"
    assert evaluate(job(location=None, workplace_type="remote"), c)[0] == "unknown"  # eligibility not stated
    assert evaluate(job(location=None), c)[0] == "unknown"
    only_nj = criteria(geographies=["nj"])
    assert evaluate(job(location="Remote - United States", workplace_type="remote"), only_nj)[0] == "rejected"


def test_relocation_includes_other_us_locations_only_when_chosen() -> None:
    local_remote = criteria(geographies=["nj", "nyc", "remote_us"])
    relocate = criteria(geographies=["nj", "nyc", "remote_us", "us_relocation"])
    for loc, workplace in (("San Francisco", "hybrid"), ("Austin, TX", "onsite"), ("US-CA-Menlo Park", None),
                           ("Seattle Office", None), ("Albany, NY", None), ("London, UK; San Francisco, CA", None)):
        assert evaluate(job(location=loc, workplace_type=workplace), local_remote)[0] == "rejected"
        result, reasons = evaluate(job(location=loc, workplace_type=workplace), relocate)
        assert result == "match" and "would mean relocating" in reasons[0]
    # Foreign places, an India "IN" code, and places that aren't places stay outside.
    for loc in ("London, UK", "Bengaluru, IN", "Toronto, Ontario, Canada", "Tel Aviv, Israel", "Hybrid", "EMEA"):
        assert evaluate(job(location=loc, workplace_type="hybrid"), relocate)[0] == "rejected", loc
    # Remote: US-wide as before; limited to another US place only with relocation; never a foreign one.
    assert evaluate(job(location="Remote - California", workplace_type="remote"), local_remote)[0] == "rejected"
    assert evaluate(job(location="Remote - California", workplace_type="remote"), relocate)[0] == "match"
    assert evaluate(job(location="Remote - Canada", workplace_type="remote"), relocate)[0] == "rejected"
    assert evaluate(job(location=None), relocate)[0] == "unknown"  # missing data is never a rejection
    assert DiscoveryFilters().geographies == ["nj", "nyc", "remote_us"]  # relocation is opt-in
    assert jsearch_queries(["software engineer"], ["us_relocation"]) == []  # no extra aggregator searches


def test_location_fit_states_what_the_posting_says() -> None:
    assert location_fit(job(location="Hoboken, NJ", workplace_type="onsite")) == "local"
    assert location_fit(job(location="New York, NY; Austin, TX", workplace_type="hybrid")) == "local"
    assert location_fit(job(location="Remote - United States", workplace_type="remote")) == "remote"
    assert location_fit(job(location="Remote - US", workplace_type=None)) == "remote"
    assert location_fit(job(location="Chicago, IL", workplace_type="hybrid")) == "relocation"
    assert location_fit(job(location="Paris, France", workplace_type="onsite")) is None
    assert location_fit(job(location=None, workplace_type=None)) is None
    assert in_us("Washington, D.C.") and in_us("New Mexico") and not in_us("Mexico City, Mexico")


def test_role_families_are_flexible() -> None:
    c = criteria(role_families=["backend", "sdet"])
    assert evaluate(job(title="Back-End Developer"), c)[0] == "match"
    assert evaluate(job(title="Software Development Engineer in Test"), c)[0] == "match"
    # Close-but-different engineering titles are unknown, not rejected.
    assert evaluate(job(title="Data Engineer"), c) == ("unknown", ["Engineering title outside your role families"])
    assert evaluate(job(title="Account Executive"), c)[0] == "rejected"
    # Provider-stated seniority counts; a missing one is unknown, never guessed.
    s = criteria(seniority=["mid"])
    assert evaluate(job(title="Software Engineer II"), s)[0] == "match"
    assert evaluate(job(title="Backend Engineer", seniority="mid"), s)[0] == "match"
    assert evaluate(job(title="Backend Engineer"), s)[0] == "unknown"
