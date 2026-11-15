from datetime import datetime, timedelta

from app.logstore import LogRecord, LogStore
from monitoring.report import psi, report


def test_psi_zero_for_identical_and_positive_for_shift():
    assert psi({"a": .5, "b": .5}, {"a": .5, "b": .5}) == 0
    assert psi({"a": .9, "b": .1}, {"a": .5, "b": .5}) > 0.2


def test_report_detects_question_mix_shift(tmp_path):
    logs = LogStore(tmp_path / "l.duckdb")
    t0 = datetime(2026, 11, 1, 12)  # a Sunday
    sl = "SELECT SUM(answered_within_sl) / SUM(offered_contacts) FROM governed.gov_queue_daily"
    aht = "SELECT SUM(total_handle_seconds) / SUM(handled_contacts) FROM governed.gov_queue_daily"
    i = 0
    for week, (n_sl, n_aht) in enumerate([(10, 10), (10, 10), (18, 2)]):
        for sql in [sl] * n_sl + [aht] * n_aht:
            i += 1
            logs.write(LogRecord(str(i), t0 + timedelta(weeks=week), "u", "q", "answered", executed_sql=sql, latency_ms=100))
    r = report(logs.con)
    assert r["requests"] == 60
    assert r["drift"][0]["psi_vs_prev"] == 0 and r["drift"][1]["psi_vs_prev"] > 0.2
