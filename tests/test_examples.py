"""Every few-shot example the model is shown must itself pass the guardrails and run."""
import duckdb
import pytest

from app.config import Settings
from app.guardrails import validate
from app.prompt import load_examples

EXAMPLES = load_examples(Settings().examples_path)
GOLDEN_QUESTIONS = {q["question"] for q in __import__("yaml").safe_load(open("evals/golden_questions.yml"))["questions"]}


@pytest.mark.parametrize("ex", [e for e in EXAMPLES if e["status"] == "sql"], ids=lambda e: e["question"][:40])
def test_example_validates_and_runs(ex, executor):
    allowed = set(executor.governed_columns())
    res = executor.run(validate(ex["sql"], allowed).sql)
    assert res.rows, "example returned no rows"
    assert all(v is not None for v in res.rows[0])


def test_examples_disjoint_from_golden_set():
    assert not {e["question"] for e in EXAMPLES} & GOLDEN_QUESTIONS


def test_executor_is_read_only_even_without_guardrails(executor):
    for sql in ("CREATE TABLE governed.x AS SELECT 1", "DELETE FROM marts.fct_interactions",
                "SELECT * FROM read_csv('data/raw/agents/agents.csv')", "SET enable_external_access = true"):
        with pytest.raises(duckdb.Error):
            executor.run(sql)


def test_resolved_dates():
    from datetime import date

    from app.prompt import resolved_dates
    sun, sat = resolved_dates(date(2026, 11, 1)), resolved_dates(date(2026, 11, 7))
    assert (sun["last_week_start"], sun["last_week_end"], sun["yesterday"]) == ("2026-10-25", "2026-10-31", "2026-10-31")
    assert (sat["last_week_start"], sat["last_week_end"]) == ("2026-10-25", "2026-10-31")
    assert (sun["last_month_start"], sun["last_month_end"], sun["last30_start"]) == ("2026-10-01", "2026-10-31", "2026-10-02")
