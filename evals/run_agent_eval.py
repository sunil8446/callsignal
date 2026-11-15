"""Weekly-agent eval: does each anomaly week's draft surface the planted anomaly with its true
driver, and how many items appear in weeks with nothing planted?

    uv run python -m evals.run_agent_eval
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from agent.weekly import WeeklyAgent
from app.config import Settings
from app.executor import DuckDBExecutor
from generator import config as GC

MANIFEST = Path(__file__).resolve().parents[1] / "generator" / "anomaly_manifest.json"
CONTROL_WEEKS = [date(2026, 9, 20), date(2026, 9, 27), date(2026, 10, 11), date(2026, 10, 25)]


def week_of(d: date) -> date:
    return d - timedelta(days=(d.weekday() + 1) % 7)


def caught(draft, anomaly) -> bool:
    drv = anomaly["true_driver"]
    for it in draft.items:
        if it["detection"]["metric"] != anomaly["metric"]:
            continue
        top3 = [f for f in it["findings"] if f["kind"] in ("segment", "calendar")][:3]
        if any(f["dimension"] == drv["dimension"] and f["value"] == drv["value"] for f in top3):
            return True
    return False


def run(executor=None) -> dict:
    s = Settings()
    ex = executor or DuckDBExecutor(s.warehouse_path)
    agent = WeeklyAgent(ex, set(ex.governed_columns()))
    complete = ex.data_complete_through()
    anomalies = json.loads(MANIFEST.read_text())["anomalies"]
    results = []
    for a in anomalies:
        d = agent.draft(week_of(GC.anomaly_dates(a)[0]), complete)
        results.append({"id": a["id"], "week": d.week_start, "caught": caught(d, a), "items": len(d.items),
                        "headlines": [i["headline"] for i in d.items]})
    controls = []
    for w in CONTROL_WEEKS:
        d = agent.draft(w, complete)
        controls.append({"week": d.week_start, "items": len(d.items), "headlines": [i["headline"] for i in d.items]})
    return {"caught": sum(r["caught"] for r in results), "n": len(results), "anomaly_weeks": results,
            "control_weeks": controls, "control_items": sum(c["items"] for c in controls)}


def main() -> None:
    out = run()
    print(f"Planted anomalies surfaced with true driver: {out['caught']} of {out['n']}")
    for r in out["anomaly_weeks"]:
        print(f"  {r['id']:<30} week {r['week']}  caught={r['caught']}  items={r['items']}")
    print(f"Control weeks (nothing planted): {out['control_items']} items across {len(out['control_weeks'])} weeks")
    for c in out["control_weeks"]:
        for h in c["headlines"]:
            print(f"  {c['week']}: {h}")
    (Path(__file__).parent / "reports").mkdir(exist_ok=True)
    (Path(__file__).parent / "reports" / "agent_latest.json").write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
