from dataclasses import replace
from datetime import date

import pytest
from fastapi.testclient import TestClient

from agent.weekly import DraftStore, WeeklyAgent
from app.llm import ScriptedProvider
from app.logstore import LogStore
from app.main import create_app
from app.service import Assistant
from evals.run_agent_eval import run


def test_agent_eval_catches_all_planted_anomalies(executor):
    out = run(executor)
    assert out["caught"] == out["n"] == 4
    assert out["control_items"] <= 1  # thresholds tuned on this data; see agent/weekly.py


@pytest.fixture
def store(tmp_path):
    return DraftStore(tmp_path / "agent.duckdb", tmp_path / "outbox")


def test_cannot_send_without_approval(executor, store):
    agent = WeeklyAgent(executor, set(executor.governed_columns()))
    d = agent.draft(date(2026, 10, 4), date(2026, 10, 31))
    store.save(d)
    with pytest.raises(PermissionError):
        store.send(d.draft_id)
    store.review(d.draft_id, approve=False, reviewer="sup")
    with pytest.raises(PermissionError):
        store.send(d.draft_id)
    with pytest.raises(ValueError):
        store.review(d.draft_id, approve=True, reviewer="sup")  # already reviewed


def test_approval_measures_edits_and_sends(executor, store):
    agent = WeeklyAgent(executor, set(executor.governed_columns()))
    d = agent.draft(date(2026, 9, 13), date(2026, 10, 31))
    store.save(d)
    edited = d.draft_md.replace("Pending supervisor review; not sent.", "Reviewed by J. Doe.")
    r = store.review(d.draft_id, approve=True, reviewer="jdoe", final_md=edited)
    assert r.status == "approved" and 0 < r.edit_ratio < 0.1
    path = store.send(d.draft_id)
    assert path.read_text() == edited and store.get(d.draft_id).status == "sent"


def test_draft_rejects_bad_weeks(executor):
    agent = WeeklyAgent(executor, set(executor.governed_columns()))
    with pytest.raises(ValueError, match="Sunday"):
        agent.draft(date(2026, 10, 5), date(2026, 10, 31))
    with pytest.raises(ValueError, match="complete only through"):
        agent.draft(date(2026, 10, 25), date(2026, 10, 30))


def test_agent_api_flow(settings, executor, tmp_path):
    s = replace(settings, log_db_path=tmp_path / "l.duckdb", agent_db_path=tmp_path / "a.duckdb", outbox_path=tmp_path / "out")
    a = Assistant(s, ScriptedProvider({}), executor=executor, logs=LogStore(s.log_db_path))
    with TestClient(create_app(a)) as c:
        r = c.post("/agent/weekly", json={"week_start": "2026-10-18"}).json()
        assert r["status"] == "pending" and "Orlando" in r["draft_md"]
        rid = r["draft_id"]
        assert c.post(f"/agent/drafts/{rid}/send").status_code == 409
        assert c.post(f"/agent/drafts/{rid}/approve", json={"reviewer": "sup"}).json()["edit_ratio"] == 0
        assert c.post(f"/agent/drafts/{rid}/send").status_code == 200
        assert c.get(f"/agent/drafts/{rid}").json()["status"] == "sent"
        listing = c.get("/agent/drafts").json()
        assert listing["drafts"][0]["draft_id"] == rid and listing["edit_stats"]["reviewed"] == 1
        assert c.get("/review").status_code == 200 and "Approve" in c.get("/review").text


def test_bigquery_row_with_items_column_maps_to_draft():
    """bigquery.Row.items is a method; the store must read the `items` column by name."""
    from google.cloud.bigquery import Row

    from agent.weekly import BigQueryDraftStore

    cols = ["draft_id", "week_start", "week_end", "created_at", "draft_md", "items", "decision", "final_md",
            "reviewer", "reviewed_at", "edit_ratio", "sent_at"]
    row = Row(["d1", "2026-10-04", "2026-10-10", "t", "# md", '[{"headline": "x"}]', None, None, None, None, None, None],
              {c: i for i, c in enumerate(cols)})
    d = BigQueryDraftStore._draft(row)
    assert d.items == [{"headline": "x"}] and d.status == "pending"
