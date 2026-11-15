"""Root-cause eval: does the planted driver appear in the engine's top 3 findings?

    uv run python -m evals.run_rootcause_eval                    # structured requests from the manifest
    uv run python -m evals.run_rootcause_eval --provider gemini  # also: NL question -> LLM parse -> engine

Also runs CONTROL days (no anomaly planted) to show how often the engine reports a
single dominant driver when there is nothing to find.
"""

from __future__ import annotations

import argparse
import json
from datetime import date, timedelta
from pathlib import Path

from app.config import Settings
from app.executor import DuckDBExecutor
from generator import config as GC
from rootcause.engine import ExplainRequest, RootCauseEngine
from rootcause.parse import parse_question, to_request

MANIFEST = Path(__file__).resolve().parents[1] / "generator" / "anomaly_manifest.json"
REPORTS = Path(__file__).parent / "reports"


def request_from_manifest(a: dict) -> ExplainRequest:
    dates = [date.fromisoformat(a["date"])] if "date" in a else [
        date.fromisoformat(a["date_range"][0]) + timedelta(days=i)
        for i in range((date.fromisoformat(a["date_range"][1]) - date.fromisoformat(a["date_range"][0])).days + 1)]
    window = (a["window"]["start"], a["window"]["end"]) if a.get("window") and a["metric"] != "offered_contacts" else None
    return ExplainRequest(a["metric"], dates, filters=dict(a.get("scope", {})), window=window)


def driver_rank(findings, driver: dict) -> int | None:
    ranked = [f for f in findings if f.kind in ("segment", "calendar")]
    for i, f in enumerate(ranked[:3], 1):
        if f.dimension == driver["dimension"] and f.value == driver["value"]:
            return i
    return None


def control_days(anomaly_dates: set[date]) -> list[date]:
    out, d = [], date(2026, 8, 31)
    while d <= date(2026, 10, 30) and len(out) < 8:
        if d.weekday() < 5 and d not in anomaly_dates and d not in {x - timedelta(weeks=w) for x in anomaly_dates for w in range(-4, 1)}:
            out.append(d)
        d += timedelta(days=5)
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--provider", default=None, help="gemini to also evaluate NL parsing")
    p.add_argument("--model", default=None)
    args = p.parse_args()

    s = Settings()
    ex = DuckDBExecutor(s.warehouse_path)
    engine = RootCauseEngine(ex, set(ex.governed_columns()))
    manifest = json.loads(MANIFEST.read_text())["anomalies"]
    llm = None
    if args.provider == "gemini":
        from app.llm import GeminiProvider
        llm = GeminiProvider(args.model or s.gemini_model)
    complete = ex.data_complete_through()
    today = complete + timedelta(days=1)

    rows = []
    for a in manifest:
        res = engine.explain(request_from_manifest(a))
        row = {"id": a["id"], "true_driver": f"{a['true_driver']['dimension']}={a['true_driver']['value']}",
               "structured_rank": driver_rank(res.findings, a["true_driver"]),
               "top3": [f"{f.dimension}={f.value}" for f in res.findings if f.kind != "broad"][:3],
               "change_pct": res.change_pct}
        if llm:
            try:
                parsed = parse_question(llm, a["question"], today, complete)
                row["nl_parse"] = parsed
                row["nl_rank"] = driver_rank(engine.explain(to_request(parsed)).findings, a["true_driver"]) if parsed["status"] == "ok" else None
            except Exception as e:
                row["nl_parse_error"] = str(e)
                row["nl_rank"] = None
        rows.append(row)

    anomaly_dates = {d for a in manifest for d in GC.anomaly_dates(a)}
    controls = []
    for d in control_days(anomaly_dates):
        for q in ("Pharmacy", "Billing", "Claims"):
            r = engine.explain(ExplainRequest("aht", [d], filters={"queue": q}))
            top = next((f for f in r.findings if f.kind == "segment"), None)
            controls.append({"date": d.isoformat(), "queue": q, "change_pct": r.change_pct,
                             "top": f"{top.dimension}={top.value}" if top else None,
                             "top_share": top.share_of_change if top else None})

    found = sum(r["structured_rank"] is not None for r in rows)
    print(f"Structured: planted driver in top 3 for {found} of {len(rows)} anomalies")
    for r in rows:
        print(f"  {r['id']:<30} rank={r['structured_rank']}  top3={r['top3']}"
              + (f"  nl_rank={r.get('nl_rank')}" if llm else ""))
    if llm:
        print(f"NL (question -> {llm.model} parse -> engine): {sum(r.get('nl_rank') is not None for r in rows)} of {len(rows)}")
    big = [c for c in controls if abs(c["change_pct"] or 0) >= 0.10]
    print(f"Control: {len(controls)} queue-days without anomalies; {len(big)} had |AHT change| >= 10% "
          f"(median |change| {sorted(abs(c['change_pct']) for c in controls)[len(controls)//2]:.1%})")

    REPORTS.mkdir(exist_ok=True)
    out = {"structured_found": found, "n": len(rows), "anomalies": rows, "controls": controls,
           "provider": args.provider, "model": getattr(llm, "model", None)}
    (REPORTS / "rootcause_latest.json").write_text(json.dumps(out, indent=2, default=str) + "\n")


if __name__ == "__main__":
    main()
