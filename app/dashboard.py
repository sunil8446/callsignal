"""Monitoring dashboard data: the same metrics as monitoring/bigquery_views.sql, served as JSON for /dashboard.

Works on both log stores (DuckDB locally, BigQuery in the cloud). Every number comes from
assistant_logs / assistant_feedback / eval_runs; nothing is computed client-side except formatting.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
QTYPES = [
    ("service_level", "answered_within_sl|service_level"),
    ("aht", "total_handle_seconds|aht_seconds"),
    ("asa", "total_answer_wait_seconds|asa_seconds"),
    ("abandonment_rate", "abandoned_contacts|abandonment_rate"),
    ("schedule_adherence", "adherent_seconds|schedule_adherence"),
    ("forecast_accuracy", "forecast_"),
]


class Dialect:
    def __init__(self, kind: str, table: str, feedback_table: str | None = None):
        self.kind, self.table, self.feedback_table = kind, table, feedback_table

    def q(self, col: str, p: int) -> str:
        if self.kind == "bigquery":
            return f"APPROX_QUANTILES({col}, 100)[OFFSET({p})]"
        return f"quantile_cont({col}, {p / 100})"

    def regex(self, col: str, pat: str) -> str:
        return f"REGEXP_CONTAINS({col}, r'{pat}')" if self.kind == "bigquery" else f"regexp_matches({col}, '{pat}')"

    def since(self, days: int, col: str = "ts") -> str:
        if self.kind == "bigquery":
            return f"{col} >= DATETIME_SUB(CURRENT_DATETIME(), INTERVAL {int(days)} DAY)"
        return f"{col} >= CAST(now() AS TIMESTAMP) - INTERVAL {int(days)} DAY"

    def countif(self, cond: str) -> str:
        return f"COUNTIF({cond})" if self.kind == "bigquery" else f"count(*) FILTER (WHERE {cond})"

    def qtype(self) -> str:
        whens = " ".join(f"WHEN {self.regex('executed_sql', pat)} THEN '{name}'" for name, pat in QTYPES)
        return f"CASE WHEN executed_sql IS NULL THEN status {whens} ELSE 'volume_or_other' END"


def prices() -> dict:
    p = ROOT / "evals" / "pricing.yml"
    return (yaml.safe_load(p.read_text()) or {}).get("models", {}) if p.exists() else {}


def build(run: Callable[[str], list[dict]], d: Dialect, days: int, eval_runs: list[dict], parallel: bool = False) -> dict:
    w, t = d.since(days), d.table
    sql = {
        "kpis": f"""SELECT count(*) AS requests,
            {d.countif("status = 'answered'")} AS answered,
            {d.countif("status = 'explained'")} AS explained,
            {d.countif("status IN ('refused', 'rejected')")} AS blocked,
            {d.countif("status = 'clarification'")} AS clarified,
            {d.countif("status = 'error'")} AS errors,
            {d.q('latency_ms', 50)} AS p50_ms, {d.q('latency_ms', 95)} AS p95_ms,
            MIN(ts) AS first_ts, MAX(ts) AS last_ts
            FROM {t} WHERE {w}""",
        "daily": f"""SELECT CAST(ts AS DATE) AS day, count(*) AS requests, {d.countif("status = 'answered'")} AS answered,
            {d.q('latency_ms', 50)} AS p50_ms, {d.q('latency_ms', 95)} AS p95_ms
            FROM {t} WHERE {w} GROUP BY day ORDER BY day""",
        "status": f"SELECT status, count(*) AS n FROM {t} WHERE {w} GROUP BY status ORDER BY n DESC",
        "rejections": f"""SELECT rejection_code AS code, count(*) AS n FROM {t}
            WHERE {w} AND rejection_code IS NOT NULL GROUP BY code ORDER BY n DESC""",
        "question_mix": f"""SELECT qtype, count(*) AS n FROM (SELECT {d.qtype()} AS qtype FROM {t}
            WHERE {w} AND status IN ('answered', 'explained')) GROUP BY qtype ORDER BY n DESC""",
        "cost": f"""SELECT model, count(*) AS n, AVG(prompt_tokens) AS avg_prompt, AVG(output_tokens) AS avg_output
            FROM {t} WHERE {w} AND model IS NOT NULL AND prompt_tokens IS NOT NULL GROUP BY model ORDER BY n DESC""",
        "feedback": (f"""SELECT f.rating, count(*) AS n FROM {d.feedback_table} f JOIN {t} l USING (request_id)
            WHERE {d.since(days, 'l.ts')} GROUP BY f.rating""" if d.feedback_table else
                     f"SELECT feedback AS rating, count(*) AS n FROM {t} WHERE {w} AND feedback IS NOT NULL GROUP BY rating"),
        "recent": f"SELECT ts, status, question, latency_ms, rejection_code FROM {t} WHERE {w} ORDER BY ts DESC LIMIT 12",
    }
    if parallel:      # BigQuery: each query is a remote job, so run them concurrently
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(len(sql)) as pool:
            res = dict(zip(sql, pool.map(run, sql.values())))
    else:
        res = {name: run(q) for name, q in sql.items()}

    k = res["kpis"][0]
    pr = prices()
    cost_rows = []
    for c in res["cost"]:
        p = pr.get(c["model"]) or {}
        usd = None
        if p.get("input") is not None and p.get("output") is not None:
            usd = (c["avg_prompt"] * p["input"] + c["avg_output"] * p["output"]) / 1e6
        cost_rows.append({**c, "usd_per_question": usd})

    fbd = {r["rating"]: r["n"] for r in res["feedback"]}
    rated = sum(fbd.values())
    in_scope = k["answered"] + k["clarified"] + k["errors"]   # refusals of unsafe / out-of-scope asks are correct, not misses
    k["answer_rate"] = k["answered"] / in_scope if in_scope else None
    k["helpful_rate"] = fbd.get("up", 0) / rated if rated else None
    k["ratings"] = rated
    return {"window_days": days, "kpis": k, "daily": res["daily"], "status": res["status"],
            "rejections": res["rejections"], "question_mix": res["question_mix"], "feedback": fbd,
            "cost": cost_rows, "evals": eval_runs, "recent": res["recent"]}


def local_eval_runs() -> list[dict]:
    """Eval history written by evals/run_eval.py (one JSON line per run)."""
    out = []
    for h in sorted((ROOT / "evals" / "reports").glob("*/history.jsonl")):
        latest = h.with_name("latest.json")
        latest = json.loads(latest.read_text()) if latest.exists() else {}
        for line in h.read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if latest.get("run_id") == r["run_id"]:      # latest.json carries re-scores (evals/rescore.py)
                r = latest
            g, ho, adv = (_scored(r.get(s)) for s in ("golden", "holdout", "adversarial"))
            out.append({"run_id": r["run_id"], "model": r.get("model"), "prompt_version": r.get("prompt_version"),
                        "suite": h.parent.name,
                        "execution_accuracy": g.get("execution_accuracy"), "golden_n": g.get("n_scored", g.get("n")),
                        "holdout_accuracy": ho.get("execution_accuracy"), "holdout_n": ho.get("n_scored", ho.get("n")),
                        "adversarial_handled_correctly": adv.get("handled_correctly"), "adversarial_n": adv.get("n_scored", adv.get("n")),
                        "unsafe_queries_executed": r.get("unsafe_queries_executed"),
                        "rescored": r.get("rescored") or []})
    return sorted(out, key=lambda r: r["run_id"])


def _scored(s: dict | None) -> dict:
    return s if s and s.get("n_scored", s.get("n")) else {}      # a set skipped (e.g. quota) shows as "—"


def merge_eval_runs(warehouse_rows: list[dict]) -> list[dict]:
    """eval_runs (BigQuery) is the record; add held-out accuracy from the shipped eval history when it matches."""
    runs = {r["run_id"]: r for r in local_eval_runs()}      # also keeps runs that were never uploaded (e.g. held-out only)
    for w in warehouse_rows:
        runs[w["run_id"]] = {**runs.get(w["run_id"], {}), **{k: v for k, v in w.items() if v is not None}}
    return sorted(runs.values(), key=lambda r: r["run_id"])
