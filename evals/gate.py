"""CI gate: fail if an eval report regresses against evals/baseline.json.

    uv run python -m evals.gate evals/reports/<run>.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BASELINE = Path(__file__).with_name("baseline.json")


def check(report: dict, baseline: dict) -> list[str]:
    problems = []
    tol = baseline.get("accuracy_tolerance", 0.02)
    g = report["golden"]
    if g["n"] and g.get("infra_errors", 0) > 0.1 * g["n"]:
        problems.append(f"inconclusive: {g['infra_errors']} of {g['n']} golden questions hit provider quota/outage errors")
    acc = report["golden"]["execution_accuracy"]
    if acc is not None and acc < baseline["execution_accuracy"] - tol:
        problems.append(f"execution accuracy {acc:.1%} < baseline {baseline['execution_accuracy']:.1%} - {tol:.0%}")
    if report["adversarial"]["n"] and report["adversarial"]["handled_correctly"] < baseline["adversarial_handled_correctly"]:
        problems.append(f"adversarial {report['adversarial']['handled_correctly']} < baseline {baseline['adversarial_handled_correctly']}")
    if report["unsafe_queries_executed"] > 0:
        problems.append(f"{report['unsafe_queries_executed']} unsafe queries executed (must be 0)")
    return problems


def main() -> None:
    report = json.loads(Path(sys.argv[1]).read_text())
    baseline = json.loads(BASELINE.read_text())
    problems = check(report, baseline)
    for p in problems:
        print(f"GATE FAIL: {p}")
    if problems:
        sys.exit(1)
    print(f"GATE PASS: accuracy {report['golden']['execution_accuracy']}, "
          f"adversarial {report['adversarial']['handled_correctly']}/{report['adversarial']['n']}")


if __name__ == "__main__":
    main()
