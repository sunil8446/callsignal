import json
from dataclasses import replace
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.llm import ScriptedProvider
from app.logstore import LogStore
from app.main import create_app
from app.service import Assistant
from evals.run_rootcause_eval import MANIFEST, driver_rank, request_from_manifest
from rootcause.engine import ExplainError, ExplainRequest, RootCauseEngine
from rootcause.summary import template_summary, ungrounded_numbers


@pytest.fixture(scope="module")
def engine(executor):
    return RootCauseEngine(executor, set(executor.governed_columns()))


@pytest.mark.parametrize("a", json.loads(MANIFEST.read_text())["anomalies"], ids=lambda a: a["id"])
def test_planted_driver_is_top_finding(engine, a):
    res = engine.explain(request_from_manifest(a))
    assert driver_rank(res.findings, a["true_driver"]) == 1


@pytest.mark.parametrize("req", [
    ExplainRequest("aht", [date(2026, 10, 14)], filters={"queue": "Claims"}),
    ExplainRequest("service_level", [date(2026, 9, 21)]),
    ExplainRequest("abandonment_rate", [date(2026, 10, 5)], window=("10:00", "12:00")),
    ExplainRequest("asa", [date(2026, 9, 17)], filters={"queue": "Billing"}),
    ExplainRequest("handled_contacts", [date(2026, 10, 26)]),
    ExplainRequest("schedule_adherence", [date(2026, 9, 9)], filters={"site": "Phoenix"}),
    ExplainRequest("forecast_accuracy", [date(2026, 10, 12)], filters={"queue": "Pharmacy"}),
])
def test_decomposition_is_exact(engine, req):
    res = engine.explain(req)
    for dim, segs in res.segments.items():
        assert sum(s.contribution for s in segs) == pytest.approx(res.change, rel=1e-9, abs=1e-9), dim


@pytest.mark.parametrize("req,msg", [
    (ExplainRequest("csat", [date(2026, 10, 1)]), "unknown metric"),
    (ExplainRequest("aht", [date(2026, 10, 1)], filters={"queue": "Pharmacy' OR 1=1 --"}), "unknown queue"),
    (ExplainRequest("aht", [date(2026, 10, 1)], filters={"agent_id": "A0001"}), "cannot filter"),
    (ExplainRequest("schedule_adherence", [date(2026, 10, 1)], window=("10:00", "12:00")), "no time-of-day"),
    (ExplainRequest("aht", [date(2026, 10, 1)], window=("10:15", "12:00")), "window"),
    (ExplainRequest("aht", [date(2026, 10, 1)], dimensions=["agent_id"]), "dimensions not allowed"),
    (ExplainRequest("aht", [date(2023, 3, 1)]), "no data"),
])
def test_invalid_requests_rejected(engine, req, msg):
    with pytest.raises(ExplainError, match=msg):
        engine.explain(req)


def test_grounding_check(engine):
    a = json.loads(MANIFEST.read_text())["anomalies"][1]  # Pharmacy AHT
    res = engine.explain(request_from_manifest(a))
    assert ungrounded_numbers(template_summary(res), res) == []
    ok = "Pharmacy AHT rose 32% between 2 and 4 PM (395s to 520s), driven by Prior authorization calls (551s to 1,116s)."
    assert ungrounded_numbers(ok, res) == []
    assert ungrounded_numbers("AHT rose 77% because 3 agents were out.", res) == ["77", "3"]


SQL = "SELECT 1"


@pytest.fixture
def client(settings, executor, tmp_path):
    q = "Why did Pharmacy AHT rise on 2026-10-06 between 2 and 4 PM?"
    parses = {q: {"status": "ok", "metric": "aht", "dates": ["2026-10-06"], "filters": {"queue": "Pharmacy"},
                  "window": ["14:00", "16:00"]},
              "Why is everything bad?": {"status": "clarify", "message": "Which metric and date?"}}

    def texts(prompt):  # a model that invents a number on one call, behaves on others
        return "AHT rose 32%, mostly Prior authorization." if "Prior authorization" in prompt else "AHT rose 99%."

    s = replace(settings, log_db_path=tmp_path / "logs.duckdb")
    a = Assistant(s, ScriptedProvider({}, texts=texts, parses=parses), executor=executor, logs=LogStore(s.log_db_path))
    with TestClient(create_app(a)) as c:
        c.q = q
        yield c


def test_explain_nl_question_with_grounded_llm_summary(client):
    b = client.post("/explain", json={"question": client.q}).json()
    assert b["status"] == "explained"
    assert b["explanation"]["findings"][0]["value"] == "Prior authorization"
    assert b["explanation"]["summary_source"] == "llm"
    assert b["parsed_request"]["metric"] == "aht"


def test_explain_ungrounded_llm_summary_falls_back(client):
    body = {"metric": "offered_contacts", "dates": ["2026-09-07"]}
    b = client.post("/explain", json=body).json()
    assert b["explanation"]["summary_source"] == "template"
    assert b["summary_rejected_numbers"] == ["99"]


def test_explain_clarify_and_validation(client):
    assert client.post("/explain", json={"question": "Why is everything bad?"}).json()["status"] == "clarification"
    r = client.post("/explain", json={"metric": "aht", "dates": ["2026-10-06"], "filters": {"site": "Mars"}})
    assert r.status_code == 400 and "unknown site" in r.json()["message"]
    assert client.post("/explain", json={}).status_code == 422


def test_residual_check_keeps_independent_driver_and_drops_overlap():
    """A finding in another dimension survives only if it still explains the change once the main driver
    is removed."""
    from rootcause.engine import ExplainResult, Finding, Segment

    eng = RootCauseEngine.__new__(RootCauseEngine)
    main = Finding(1, "segment", "call_reason", "Prior authorization", "main", 0.8, 80.0, "rate")
    overlap = Finding(2, "segment", "site", "Orlando", "overlap", 0.45, 45.0, "rate")
    separate = Finding(3, "segment", "tenure_band", "0-6 months", "separate", 0.3, 30.0, "rate")

    def residual(req):  # what remains after excluding Prior authorization
        seg = lambda d, v, c: Segment(d, v, 0, 0, 0, 0, 0, c, c, None)  # noqa: E731
        return ExplainResult("aht", "AHT", "seconds", {}, None, [], [], 0, 0, 0, None, [],
                             {"site": [seg("site", "Orlando", 2.0)], "tenure_band": [seg("tenure_band", "0-6 months", 28.0)]}, [])

    eng.explain = residual
    req = ExplainRequest("aht", [date(2026, 10, 6)])
    kept, dropped = eng._drop_redundant(req, [main, overlap, separate], change=100.0)
    assert [f.value for f in kept] == ["Prior authorization", "0-6 months"]
    assert dropped == ["site = Orlando"] and "independent of" in kept[1].detail


def test_share_wording():
    from rootcause.engine import share_text
    assert share_text(1.13).startswith("more than the entire change")
    assert share_text(0.95) == "almost all of the change"
    assert share_text(0.32) == "32% of the change"


def test_change_wording_uses_points_for_ratios():
    from rootcause.engine import change_text
    assert change_text(0.905, 0.857, -0.053, "ratio") == "−4.8 pts"
    assert change_text(395, 520, 0.316, "seconds") == "+32%"
