"""Local monitoring report over the DuckDB assistant_logs (same metrics as monitoring/bigquery_views.sql).

    uv run python -m monitoring.report [--logs data/assistant_logs.duckdb]
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

import duckdb

QTYPE = """
CASE
  WHEN executed_sql IS NULL THEN status
  WHEN regexp_matches(executed_sql, 'answered_within_sl|service_level') THEN 'service_level'
  WHEN regexp_matches(executed_sql, 'total_handle_seconds|aht_seconds') THEN 'aht'
  WHEN regexp_matches(executed_sql, 'total_answer_wait_seconds|asa_seconds') THEN 'asa'
  WHEN regexp_matches(executed_sql, 'abandoned_contacts|abandonment_rate') THEN 'abandonment_rate'
  WHEN regexp_matches(executed_sql, 'adherent_seconds|schedule_adherence') THEN 'schedule_adherence'
  WHEN regexp_matches(executed_sql, 'forecast_') THEN 'forecast_accuracy'
  ELSE 'volume_or_other'
END"""


def psi(cur: dict[str, float], prev: dict[str, float], eps: float = 1e-4) -> float:
    """Population stability index between two category-share distributions."""
    keys = set(cur) | set(prev)
    return sum((cur.get(k, eps) - prev.get(k, eps)) * math.log(cur.get(k, eps) / prev.get(k, eps)) for k in keys)


def report(con: duckdb.DuckDBPyConnection) -> dict:
    lat = con.execute("""SELECT count(*), quantile_cont(latency_ms, .5), quantile_cont(latency_ms, .95),
                                count(*) FILTER (WHERE status='answered') FROM assistant_logs""").fetchone()
    rej = dict(con.execute("SELECT coalesce(rejection_code,'(none)'), count(*) FROM assistant_logs GROUP BY 1").fetchall())
    weeks = con.execute(f"""
        SELECT date_trunc('week', ts + INTERVAL 1 DAY) - INTERVAL 1 DAY AS week, {QTYPE} AS qtype, count(*) AS n
        FROM assistant_logs GROUP BY ALL ORDER BY week""").fetchall()
    by_week: dict = {}
    for w, q, n in weeks:
        by_week.setdefault(w, {})[q] = n
    shares = {w: {q: n / sum(d.values()) for q, n in d.items()} for w, d in by_week.items()}
    ordered = sorted(shares)
    drift = [{"week": str(ordered[i].date()), "psi_vs_prev": round(psi(shares[ordered[i]], shares[ordered[i - 1]]), 4)}
             for i in range(1, len(ordered))]
    return {"requests": lat[0], "answered": lat[3], "p50_ms": lat[1], "p95_ms": lat[2],
            "rejections": rej, "question_mix_by_week": {str(k.date()): v for k, v in shares.items()}, "drift": drift}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--logs", type=Path, default=Path("data/assistant_logs.duckdb"))
    args = p.parse_args()
    import json
    print(json.dumps(report(duckdb.connect(str(args.logs), read_only=True)), indent=2, default=str))


if __name__ == "__main__":
    main()
