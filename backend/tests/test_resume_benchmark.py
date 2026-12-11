"""The Stage 2D.3 benchmark script: scratch databases only, the real metered path, a $1 budget. Scripted replies only."""

import json
import os
from collections.abc import Callable
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from app.agent.provider import ModelReply, ScriptedProvider, parse_chat_completion
from app.config import get_settings
from app.models import AgentRun, ApplicantProfile
from scripts import resume_benchmark as bench
from tests.test_ai_usage import CHEAP, SETTINGS, FakeCatalog, factory  # noqa: F401 (fixture)
from tests.conftest import TEST_DB_NAME
from tests.test_resume_generation import reply


@pytest.mark.parametrize("db", ["careerops", "careerops_test", "postgres", "careerops_bench_", "Careerops_bench_x",
                                "careerops_bench_x; DROP", 'careerops_bench_x"', "careerops_bench_\u00e9", "x_careerops_bench_1"])
def test_only_scratch_benchmark_database_names_are_accepted(db: str) -> None:
    for action in (bench._factory, bench.drop):
        with pytest.raises(SystemExit, match="only careerops_bench_"):
            action(db)


def test_misdirected_connection_settings_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    real = get_settings()
    # settings that ignore the requested name (e.g. a DATABASE_URL-style override) would reach another database
    monkeypatch.setattr(bench, "get_settings", lambda: SimpleNamespace(database_url=lambda _db: real.database_url(TEST_DB_NAME)))
    with pytest.raises(SystemExit, match="don't point at the named"):
        bench._factory("careerops_bench_misdirected")
    # the URL names the benchmark database but the server answers as another one (proxy, pooler, mapping)
    monkeypatch.setattr(bench, "get_settings", lambda: real)
    monkeypatch.setattr(bench, "create_engine", lambda _url, **kw: create_engine(real.database_url(TEST_DB_NAME), **kw))
    with pytest.raises(SystemExit, match="different database"):
        bench._factory("careerops_bench_misdirected")


def test_scratch_database_lifecycle_and_real_data_guard() -> None:
    db = f"careerops_bench_pytest_{os.getpid()}"
    admin = create_engine(get_settings().database_url("postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{db}"'))
        factory = bench._factory(db)  # empty -> migrated
        with factory() as session:
            assert session.scalar(select(func.count()).select_from(AgentRun)) == 0
            session.add(ApplicantProfile(id=1, first_name="Fictional"))  # looks like a copy of real data
            session.commit()
        with pytest.raises(SystemExit, match="contains applicant_profiles rows"):
            bench._factory(db)
        factory.kw["bind"].dispose()
        bench.drop(db)
        with admin.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM pg_database WHERE datname = :d"), {"d": db}).scalar() == 0
            assert conn.execute(text("SELECT count(*) FROM pg_database WHERE datname = :d"), {"d": TEST_DB_NAME}).scalar() == 1
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)'))
        admin.dispose()


def test_an_unmigrated_database_with_tables_is_refused() -> None:
    db = f"careerops_bench_pytest_other_{os.getpid()}"
    admin = create_engine(get_settings().database_url("postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{db}"'))
        other = create_engine(get_settings().database_url(db))
        with other.begin() as conn:
            conn.execute(text("CREATE TABLE something_else (id int)"))
        other.dispose()
        with pytest.raises(SystemExit, match="isn't a CareerOps database"):
            bench._factory(db)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)'))
        admin.dispose()


def test_the_benchmark_budget_is_capped_at_one_dollar(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GENERATION_MONTHLY_BUDGET_USD", "5.00")
    assert bench.benchmark_settings().monthly_budget_usd == Decimal("1.00")
    monkeypatch.setenv("GENERATION_MONTHLY_BUDGET_USD", "0.40")
    assert bench.benchmark_settings().monthly_budget_usd == Decimal("0.40")


def test_plan_prices_every_scenario_like_a_real_call() -> None:
    rows = bench.plan([CHEAP.id], SETTINGS, FakeCatalog())
    assert [r["scenario"] for r in rows] == ["A", "B", "C"]
    assert all(r["within_cap"] and r["structured_outputs"] and Decimal(r["worst_case_usd"]) > 0 for r in rows)


def test_a_run_records_model_prompt_version_cost_and_findings(factory: Callable[[], Session]) -> None:  # noqa: F811
    good = {"summary": [], "experience": [
        {"ref": "X1", "bullets": [{"text": "Built Spring Boot services for shipment tracking used by 12 regional warehouses",
                                   "facts": ["X1.1"]}]},
        {"ref": "X2", "bullets": [{"text": "Maintained the PHP storefront and fixed checkout bugs", "facts": ["X2.1"]}]}],
        "projects": [], "skills": ["Java"], "education": ["E1"], "omitted": [], "gaps": []}
    answered = ModelReply(**{**vars(reply(good, cost="0.0042")), "served_by": "Anthropic"})
    row = bench.run_one(factory, SETTINGS, CHEAP.id, "C", 1, ScriptedProvider([answered]), FakeCatalog(),
                        prompt_version="resume-draft-v4")  # a v4-shaped reply
    assert row["ok"] and row["model"] == CHEAP.id and row["prompt_version"] == "resume-draft-v4"
    assert row["served_by"] == "Anthropic" and (row["input_tokens"], row["output_tokens"]) == (900, 300)
    assert row["cost_status"] == ["reported"] and row["reported_cost_usd"] == ["0.004200"]
    assert not [i for i in row["issues"] if i["severity"] == "blocking"] and row["raw_tail"] is None
    json.dumps(row)  # one JSON line

    looped = reply('{"gaps": [{"note": "' + "not a missing skill. " * 50, finish="length")
    row = bench.run_one(factory, SETTINGS, CHEAP.id, "B", 1, ScriptedProvider([looped]), FakeCatalog())
    assert not row["ok"] and row["error"] == "truncated" and row["raw_tail"].endswith("not a missing skill. ")
    assert row["cost_status"] == ["reported"]  # billed even though unusable, and counted in the budget


def test_the_serving_provider_is_read_from_the_response() -> None:
    body = {"id": "gen-1", "provider": "Google", "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0001}}
    assert parse_chat_completion(json.dumps(body).encode()).served_by == "Google"
    assert parse_chat_completion(json.dumps({**body, "provider": {"x": 1}}).encode()).served_by is None


def test_an_earlier_prompt_version_can_be_benchmarked(factory: Callable[[], Session]) -> None:  # noqa: F811
    from app.agent.resume_draft import SYSTEM_PROMPTS
    provider = ScriptedProvider([reply('{"oops": 1}')])  # the content doesn't matter here: what was sent and recorded
    row = bench.run_one(factory, SETTINGS, CHEAP.id, "A", 1, provider, FakeCatalog(), prompt_version="resume-draft-v2")
    assert row["prompt_version"] == "resume-draft-v2" and not row["ok"] and row["error"] == "invalid_response"
    assert provider.calls[0][0]["content"] == SYSTEM_PROMPTS["resume-draft-v2"]
    assert [r["scenario"] for r in bench.plan([CHEAP.id], SETTINGS, FakeCatalog(), "resume-draft-v2")] == ["A", "B", "C"]


def test_v5_runs_through_the_benchmark_on_scenario_e(factory: Callable[[], Session]) -> None:  # noqa: F811
    """Only when asked for (--prompt resume-draft-v5 --scenarios E): the defaults keep v4 and A, B, C."""
    from app.agent.resume_draft_v5 import SYSTEM_PROMPT, response_format
    from tests.test_resume_v5 import EXAMPLE
    provider = ScriptedProvider([reply(EXAMPLE, cost="0.0030")])
    row = bench.run_one(factory, SETTINGS, CHEAP.id, "E", 1, provider, FakeCatalog(), prompt_version="resume-draft-v5")
    assert row["ok"] and row["prompt_version"] == "resume-draft-v5" and row["issues"] == []
    assert provider.calls[0][0]["content"] == SYSTEM_PROMPT and provider.requests[0]["response_format"] == response_format()
    assert [s["name"] for s in row["resume"]["experience"]][0] == "Example Labs"  # newest first
    assert [g["heading"] for g in row["resume"]["experience"][1]["groups"]][1:] == [
        "Client: Northwind Telecom", "Client: Harbor Retirement", "Client: Juniper Cosmetics"]
    [planned] = bench.plan([CHEAP.id], SETTINGS, FakeCatalog(), "resume-draft-v5", ("E",))
    assert planned["within_cap"] and bench.DEFAULT_SCENARIOS == ("A", "B", "C")
