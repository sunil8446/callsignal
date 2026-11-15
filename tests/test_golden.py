"""Every golden reference query must pass the guardrails and return a non-empty result."""
import pytest
import yaml

from app.guardrails import validate

GOLDEN = yaml.safe_load(open("evals/golden_questions.yml"))["questions"]


def test_golden_ids_unique_and_count():
    ids = [q["id"] for q in GOLDEN]
    assert len(ids) == len(set(ids)) == 60


@pytest.mark.parametrize("q", GOLDEN, ids=lambda q: q["id"])
def test_reference_sql_runs(q, executor):
    v = validate(q["expected_sql"], set(executor.governed_columns()))
    res = executor.run(v.sql)
    assert res.rows, f"{q['id']} returned no rows"
    assert all(x is not None for x in res.rows[0]), f"{q['id']} first row has nulls: {res.rows[0]}"
