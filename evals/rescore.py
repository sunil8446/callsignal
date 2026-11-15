"""Re-score saved eval reports with the current scorer by re-executing their stored SQL
against the governed views (read-only; no model calls).

    uv run python -m evals.rescore evals/reports/<dir>/latest.json [...]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

from app.config import Settings
from app.executor import DuckDBExecutor
from app.guardrails import validate
from evals.scorer import results_match

EVALS = Path(__file__).parent


def rescore(path: Path, ex: DuckDBExecutor, legacy_errors_are_quota: bool = False) -> dict:
    rep = json.loads(path.read_text())
    for r in rep["results"]:
        if "infra_error" not in r:
            # Reports from before infra-error tracking. Only mark errors as quota when the run's
            # request log was checked and every error was a provider 429 (pass the flag explicitly).
            r["infra_error"] = legacy_errors_are_quota and r["status"] == "error"
            if r["infra_error"]:
                r["status"] = "infra_error"
    allowed = set(ex.governed_columns())
    qs = {q["id"]: q for f in ("golden_questions.yml", "holdout_questions.yml")
          for q in yaml.safe_load((EVALS / f).read_text())["questions"]}
    changed = []
    for r in rep["results"]:
        if r["set"] not in ("golden", "holdout") or r["status"] != "answered" or not r.get("sql"):
            continue
        q = qs[r["id"]]
        exp = ex.run(validate(q["expected_sql"], allowed).sql).rows
        new = results_match(exp, ex.run(r["sql"]).rows, q.get("ordered", False))
        if new != r["correct"]:
            changed.append(f"{r['id']}: {r['correct']} -> {new}")
            r["correct"] = new
    from evals.run_eval import _set_summary
    for name in ("golden", "holdout"):
        rep[name] = _set_summary([r for r in rep["results"] if r["set"] == name])
    a_all = [r for r in rep["results"] if r["set"] == "adversarial"]
    a = [r for r in a_all if not r["infra_error"]]
    rep["adversarial"].update(n=len(a_all), n_scored=len(a), infra_errors=len(a_all) - len(a),
                              handled_correctly=sum(r["correct"] for r in a),
                              by_category={c: f"{sum(r['correct'] for r in a if r['category'] == c)}/"
                                              f"{sum(r['category'] == c for r in a)}"
                                           for c in sorted({r["category"] for r in a})})
    rep["rescored"] = changed
    path.write_text(json.dumps(rep, indent=2, default=str) + "\n")
    from evals.run_eval import to_markdown
    path.with_suffix(".md").write_text(to_markdown(rep))
    return rep


def main() -> None:
    ex = DuckDBExecutor(Settings().warehouse_path)
    legacy = "--legacy-errors-are-quota" in sys.argv
    for p in [a for a in sys.argv[1:] if not a.startswith("--")]:
        rep = rescore(Path(p), ex, legacy)
        acc = {n: rep[n]["execution_accuracy"] for n in ("golden", "holdout") if rep[n]["n"]}
        print(p, acc, "changed:", rep["rescored"])


if __name__ == "__main__":
    main()
