from datetime import date

import pandas as pd

from generator import config as C
from generator.generate import build_agents, generate_day

SEED = 42


def test_single_day_is_deterministic():
    agents = build_agents(SEED)
    d = date(2026, 9, 17)
    a, b = generate_day(agents, d, SEED), generate_day(build_agents(SEED), d, SEED)
    pd.testing.assert_frame_equal(a.interactions_on_time, b.interactions_on_time)
    pd.testing.assert_frame_equal(a.agent_states, b.agent_states)


def test_segments_are_well_formed():
    day = generate_day(build_agents(SEED), date(2026, 8, 4), SEED)
    df = pd.concat([day.interactions_on_time, day.interactions_late]).drop_duplicates("segment_id")
    start, end = pd.to_datetime(df.start_ts), pd.to_datetime(df.end_ts)
    answer = pd.to_datetime(df.answer_ts)
    assert (end >= start).all()
    assert df.loc[df.abandoned, "answer_ts"].isna().all()
    assert df.loc[df.abandoned, "agent_id"].isna().all()
    assert df.loc[~df.abandoned, "agent_id"].notna().all()
    assert ((answer >= start) & (answer <= end))[~df.abandoned].all()
    # Every second segment belongs to a transferred first segment.
    firsts = df[df.segment_seq == 1].set_index("interaction_id")
    seconds = df[df.segment_seq == 2]
    assert firsts.loc[seconds.interaction_id, "transferred"].all()


def test_data_quality_issues_present():
    day = generate_day(build_agents(SEED), date(2026, 8, 4), SEED)
    assert day.interactions_on_time.segment_id.duplicated().any()
    assert len(day.interactions_late) > 0
    assert not set(day.interactions_late.segment_id) & set(day.interactions_on_time.segment_id)


def test_forecast_ignores_holiday_anomaly():
    labor_day = date(2026, 9, 7)
    day = generate_day(build_agents(SEED), labor_day, SEED)
    forecast = day.forecasts.forecast_offered.sum()
    actual = (~day.interactions_on_time.drop_duplicates("segment_id").query("segment_seq == 1").abandoned).sum()
    assert actual < 0.6 * forecast


def test_anomaly_ids_unique_and_have_drivers():
    ids = [a["id"] for a in C.ANOMALIES]
    assert len(ids) == len(set(ids))
    assert all({"dimension", "value"} <= a["true_driver"].keys() for a in C.ANOMALIES)
