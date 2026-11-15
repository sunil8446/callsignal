"""Check that each planted anomaly is actually visible in the generated raw data.

Reads the raw CSVs with DuckDB, applies the metric definitions from metrics.yml
(deduplicated segments, interaction-level attribution to the entry queue), and
compares each anomaly window against a baseline of the same weekday(s) over the
previous four weeks. Also breaks the change down by the anomaly's driver
dimension to confirm the planted driver dominates.

This is a sanity check of the generator, not the root-cause engine.
"""

from __future__ import annotations

import argparse
import json
from datetime import date, timedelta
from pathlib import Path

import duckdb

MANIFEST = Path(__file__).with_name("anomaly_manifest.json")


def connect(raw: Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    r = raw.as_posix()
    con.execute(f"""
        CREATE VIEW segments AS
        SELECT * EXCLUDE (rn) FROM (
            SELECT *, row_number() OVER (PARTITION BY segment_id ORDER BY ingested_at DESC) AS rn
            FROM read_csv_auto('{r}/interactions/*/*.csv', hive_partitioning = false)
        ) WHERE rn = 1;

        CREATE VIEW agents AS SELECT * FROM read_csv_auto('{r}/agents/agents.csv');

        -- One row per interaction, per metrics.yml conventions.
        CREATE VIEW interactions AS
        WITH first_seg AS (SELECT * FROM segments WHERE segment_seq = 1),
        handle AS (
            SELECT interaction_id,
                   SUM(CASE WHEN NOT abandoned
                            THEN date_diff('second', answer_ts, end_ts) + acw_seconds END) AS handle_seconds
            FROM segments GROUP BY 1
        )
        SELECT f.interaction_id, f.queue, f.call_reason, f.agent_id, a.site,
               CAST(f.start_ts AS DATE) AS dt,
               time_bucket(INTERVAL 30 MINUTE, f.start_ts) AS interval_start,
               f.abandoned,
               date_diff('second', f.start_ts, coalesce(f.answer_ts, f.end_ts)) AS wait_seconds,
               h.handle_seconds
        FROM first_seg f JOIN handle h USING (interaction_id)
        LEFT JOIN agents a USING (agent_id);

        CREATE VIEW agent_intervals AS
        SELECT s.agent_id, a.site, CAST(s.interval_start AS DATE) AS dt,
               s.scheduled_seconds, st.seconds_in_scheduled_state
        FROM read_csv_auto('{r}/schedules/*/*.csv') s
        JOIN read_csv_auto('{r}/agent_states/*/*.csv') st USING (agent_id, interval_start)
        JOIN agents a USING (agent_id);

        CREATE VIEW forecasts AS SELECT * FROM read_csv_auto('{r}/forecasts/*/*.csv');
    """)
    return con


def baseline_dates(days: list[date], weeks: int = 4) -> list[str]:
    return [(d - timedelta(weeks=w)).isoformat() for d in days for w in range(1, weeks + 1)]


def in_list(ds: list[str]) -> str:
    return ", ".join(f"DATE '{x}'" for x in ds)


def check_volume_spike(con, a) -> dict:
    d = date.fromisoformat(a["date"])
    q, drv = a["scope"]["queue"], a["true_driver"]["value"]
    base = baseline_dates([d])
    sql = f"""
        SELECT dt = DATE '{d}' AS is_anom, call_reason = '{drv}' AS is_driver,
               COUNT(*) / COUNT(DISTINCT dt) AS per_day
        FROM interactions
        WHERE queue = '{q}' AND NOT (abandoned AND wait_seconds < 5)
          AND dt IN ({in_list([d.isoformat()] + base)})
        GROUP BY ALL
    """
    rows = {(r[0], r[1]): r[2] for r in con.execute(sql).fetchall()}
    anom = rows[(True, True)] + rows[(True, False)]
    basev = rows[(False, True)] + rows[(False, False)]
    driver_delta = rows[(True, True)] - rows[(False, True)]
    return {
        "anomaly_offered": round(anom), "baseline_offered": round(basev),
        "change_pct": round(100 * (anom / basev - 1), 1),
        "driver_share_of_change_pct": round(100 * driver_delta / (anom - basev), 1),
    }


def check_aht(con, a) -> dict:
    d = date.fromisoformat(a["date"])
    q, drv = a["scope"]["queue"], a["true_driver"]["value"]
    lo, hi = a["window"]["start"], a["window"]["end"]
    base = baseline_dates([d])
    sql = f"""
        SELECT dt = DATE '{d}' AS is_anom, call_reason,
               SUM(handle_seconds) AS hs, COUNT(*) AS n
        FROM interactions
        WHERE queue = '{q}' AND NOT abandoned
          AND dt IN ({in_list([d.isoformat()] + base)})
          AND strftime(interval_start, '%H:%M') >= '{lo}' AND strftime(interval_start, '%H:%M') < '{hi}'
        GROUP BY ALL
    """
    rows = con.execute(sql).fetchall()
    tot = {flag: (sum(r[2] for r in rows if r[0] == flag), sum(r[3] for r in rows if r[0] == flag)) for flag in (True, False)}
    aht_a, aht_b = (tot[f][0] / tot[f][1] for f in (True, False))
    # Rate-effect contribution of each reason: anomaly share x (reason AHT change)
    contrib = {}
    for reason in {r[1] for r in rows}:
        ra = next((r for r in rows if r[0] and r[1] == reason), None)
        rb = next((r for r in rows if not r[0] and r[1] == reason), None)
        if ra and rb:
            contrib[reason] = (ra[3] / tot[True][1]) * (ra[2] / ra[3] - rb[2] / rb[3])
    return {
        "anomaly_aht_s": round(aht_a), "baseline_aht_s": round(aht_b),
        "change_pct": round(100 * (aht_a / aht_b - 1), 1),
        "driver_rate_share_of_change_pct": round(100 * contrib[drv] / (aht_a - aht_b), 1),
        "rate_effect_by_reason_s": {k: round(v, 1) for k, v in sorted(contrib.items(), key=lambda kv: -kv[1])},
    }


def check_adherence(con, a) -> dict:
    s, e = (date.fromisoformat(x) for x in a["date_range"])
    days = [s + timedelta(days=k) for k in range((e - s).days + 1)]
    base = baseline_dates(days)
    sql = f"""
        SELECT dt IN ({in_list([x.isoformat() for x in days])}) AS is_anom, site,
               SUM(seconds_in_scheduled_state) / SUM(scheduled_seconds) AS adherence
        FROM agent_intervals
        WHERE dt IN ({in_list([x.isoformat() for x in days] + base)})
        GROUP BY ALL ORDER BY site, is_anom
    """
    out = {}
    for is_anom, site, adh in con.execute(sql).fetchall():
        out.setdefault(site, {})["anomaly" if is_anom else "baseline"] = round(adh, 3)
    return {"adherence_by_site": out}


def check_forecast(con, a) -> dict:
    d = date.fromisoformat(a["date"])
    base = baseline_dates([d])
    sql = f"""
        WITH actual AS (
            SELECT queue, interval_start, COUNT(*) AS offered
            FROM interactions WHERE NOT (abandoned AND wait_seconds < 5)
            GROUP BY ALL
        )
        SELECT CAST(f.interval_start AS DATE) = DATE '{d}' AS is_anom,
               1 - SUM(abs(coalesce(a.offered, 0) - f.forecast_offered)) / SUM(coalesce(a.offered, 0)) AS accuracy,
               SUM(f.forecast_offered - coalesce(a.offered, 0)) / SUM(coalesce(a.offered, 0)) AS bias
        FROM forecasts f LEFT JOIN actual a USING (queue, interval_start)
        WHERE CAST(f.interval_start AS DATE) IN ({in_list([d.isoformat()] + base)})
        GROUP BY ALL
    """
    rows = {r[0]: r for r in con.execute(sql).fetchall()}
    return {
        "anomaly_accuracy": round(rows[True][1], 3), "anomaly_bias": round(rows[True][2], 3),
        "baseline_accuracy": round(rows[False][1], 3), "baseline_bias": round(rows[False][2], 3),
    }


CHECKS = {
    "volume_spike": check_volume_spike,
    "rate_increase": check_aht,
    "rate_decrease": check_adherence,
    "forecast_miss": check_forecast,
}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--raw", type=Path, default=Path("data/raw"))
    p.add_argument("--json-out", type=Path, default=None)
    args = p.parse_args()

    con = connect(args.raw)
    results = {}
    for a in json.loads(MANIFEST.read_text())["anomalies"]:
        results[a["id"]] = CHECKS[a["type"]](con, a)
        print(f"\n== {a['id']}  (true driver: {a['true_driver']['dimension']}={a['true_driver']['value']})")
        print(json.dumps(results[a["id"]], indent=2))
    if args.json_out:
        args.json_out.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
