"""The DAG is import-checked in real Airflow during development; here we check (without
installing Airflow) that its raw column lists match what the generator writes."""
import ast
from datetime import date
from pathlib import Path

import pandas as pd

from generator.generate import run_daily

DAG = Path(__file__).resolve().parents[1] / "airflow" / "dags" / "callsignal_daily.py"


def dag_columns() -> dict:
    tree = ast.parse(DAG.read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "COLUMNS":
            return ast.literal_eval(node.value)
    raise AssertionError("COLUMNS not found")


def test_dag_columns_match_generator_output(tmp_path):
    run_daily(date(2026, 8, 5), tmp_path, 42)
    cols = dag_columns()
    for table, expected in cols.items():
        path = tmp_path / "agents" / "agents.csv" if table == "agents" else tmp_path / table / "dt=2026-08-05" / f"{table}.csv"
        assert list(pd.read_csv(path, nrows=1).columns) == expected, table
