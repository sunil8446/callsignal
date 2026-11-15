"""Synthetic contact-center data generator for CallSignal.

Writes daily raw files, the shape an upstream telephony/WFM export would land in
Cloud Storage:

    <out>/agents/agents.csv
    <out>/interactions/dt=YYYY-MM-DD/interactions.csv   (one row per call segment)
    <out>/schedules/dt=YYYY-MM-DD/schedules.csv          (agent x 30-min interval, planned)
    <out>/agent_states/dt=YYYY-MM-DD/agent_states.csv    (agent x 30-min interval, actual)
    <out>/forecasts/dt=YYYY-MM-DD/forecasts.csv          (queue x 30-min interval)

Each day is generated from its own RNG stream keyed on (seed, date), so a single
day can be regenerated on its own (what a daily Airflow task does) and match a
full backfill exactly.

Deliberate data-quality issues in the interactions files:
  * ~1% of segments arrive late, in the NEXT day's file
  * ~0.3% of segments are duplicated (same segment_id, later ingested_at)
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from generator import config as C

EPOCH = date(2026, 8, 3)  # fixed reference so trend/tenure don't depend on --start
QUEUE_NAMES = list(C.QUEUES)
INTRADAY = np.array(C.INTRADAY) / np.sum(C.INTRADAY)
MANIFEST_PATH = Path(__file__).with_name("anomaly_manifest.json")

# Stream ids so each component of a day has an independent, stable RNG.
S_SCHEDULE, S_STATES, S_FORECAST, S_VOLUME, S_CALLS, S_TRANSFER, S_DQ = range(7)


def rng_for(seed: int, d: date | None, stream: int) -> np.random.Generator:
    return np.random.default_rng([seed, d.toordinal() if d else 0, stream])


def anomaly(anomaly_id: str) -> dict:
    return next(a for a in C.ANOMALIES if a["id"] == anomaly_id)


def anomaly_active(anomaly_id: str, d: date) -> bool:
    return d in C.anomaly_dates(anomaly(anomaly_id))


def tenure_band(hire: np.ndarray, d: date) -> np.ndarray:
    months = (np.datetime64(d) - hire).astype("timedelta64[D]").astype(int) / 30.44
    return np.where(months < 6, "0-6 months", np.where(months < 24, "6-24 months", "24+ months"))


def lognormal_with_mean(rng: np.random.Generator, mean: np.ndarray, sigma: float) -> np.ndarray:
    return rng.lognormal(np.log(mean) - sigma**2 / 2, sigma)


# ---------------------------------------------------------------------------
# Agents
# ---------------------------------------------------------------------------
@dataclass
class Agents:
    df: pd.DataFrame          # published columns
    ids: np.ndarray
    site: np.ndarray
    hire: np.ndarray          # datetime64[D]
    skills: np.ndarray        # bool (n_agents, n_queues)
    off_days: np.ndarray      # int (n_agents, 2), weekday numbers
    shift_start: np.ndarray   # int interval index of shift start


def build_agents(seed: int) -> Agents:
    rng = rng_for(seed, None, 99)
    n = C.N_AGENTS
    ids = np.array([f"A{i:04d}" for i in range(1, n + 1)])
    site = rng.choice(list(C.SITES), size=n, p=list(C.SITES.values()))

    band = rng.choice(3, size=n, p=[0.2, 0.4, 0.4])
    tenure_days = np.select(
        [band == 0, band == 1],
        [rng.integers(14, 180, n), rng.integers(180, 730, n)],
        rng.integers(730, 2900, n),
    )
    hire = np.datetime64(EPOCH) - tenure_days.astype("timedelta64[D]")

    workload = np.array(
        [q["base_daily"] * sum(w * t for w, t in q["reasons"].values()) for q in C.QUEUES.values()]
    )
    primary = rng.choice(len(QUEUE_NAMES), size=n, p=workload / workload.sum())
    skills = np.zeros((n, len(QUEUE_NAMES)), dtype=bool)
    skills[np.arange(n), primary] = True
    has_second = rng.random(n) < 0.30
    for i in np.where(has_second)[0]:
        skills[i, rng.choice([q for q in range(len(QUEUE_NAMES)) if q != primary[i]])] = True

    off_patterns = np.array([(5, 6), (6, 0), (4, 5), (1, 2), (2, 3), (3, 4)])
    off_days = off_patterns[rng.choice(len(off_patterns), size=n, p=[0.45, 0.10, 0.15, 0.10, 0.10, 0.10])]
    shift_start = rng.integers(0, 8, n)  # 08:00 .. 11:30 starts, 8.5h shifts

    df = pd.DataFrame(
        {
            "agent_id": ids,
            "site": site,
            "hire_date": pd.to_datetime(hire).strftime("%Y-%m-%d"),
            "primary_queue": np.array(QUEUE_NAMES)[primary],
            "skills": ["|".join(np.array(QUEUE_NAMES)[row]) for row in skills],
        }
    )
    return Agents(df, ids, site, hire, skills, off_days, shift_start)


# ---------------------------------------------------------------------------
# Schedules and actual states
# ---------------------------------------------------------------------------
SHIFT_LEN = 17  # 8.5 hours of 30-minute intervals


def interval_starts(d: date) -> pd.DatetimeIndex:
    open_ts = datetime.combine(d, time(C.OPEN_HOUR))
    return pd.date_range(open_ts, periods=C.N_INTERVALS, freq="30min")


def build_schedule(agents: Agents, d: date) -> tuple[pd.DataFrame, np.ndarray]:
    """Return schedule rows and a planned-state matrix (n_agents, n_intervals); '' = not scheduled."""
    dow = d.weekday()
    bands = tenure_band(agents.hire, d)
    plan = np.full((len(agents.ids), C.N_INTERVALS), "", dtype=object)
    for a in range(len(agents.ids)):
        if dow in agents.off_days[a]:
            continue
        s = agents.shift_start[a]
        plan[a, s : s + SHIFT_LEN] = "available"
        plan[a, s + 4] = "break"
        plan[a, s + 9] = "lunch"
        if dow == 2:
            plan[a, s + 11] = "meeting"
        if bands[a] == "0-6 months" and dow in (1, 3):
            plan[a, s + 2] = "training"

    starts = interval_starts(d)
    a_idx, i_idx = np.nonzero(plan != "")
    df = pd.DataFrame(
        {
            "agent_id": agents.ids[a_idx],
            "schedule_date": d.isoformat(),
            "interval_start": starts[i_idx].strftime("%Y-%m-%d %H:%M:%S"),
            "planned_state": plan[a_idx, i_idx],
            "scheduled_seconds": C.INTERVAL_SECONDS,
        }
    )
    return df, plan


def build_agent_states(agents: Agents, d: date, plan: np.ndarray, seed: int) -> tuple[pd.DataFrame, np.ndarray]:
    """Actual state per scheduled interval. Returns rows and an absent-agent mask."""
    rng = rng_for(seed, d, S_STATES)
    n = len(agents.ids)
    absent = rng.random(n) < C.ABSENCE_RATE

    mean = np.full(n, C.BASE_ADHERENCE)
    a3 = anomaly("A3_orlando_adherence_drop")
    if anomaly_active(a3["id"], d):
        mean[agents.site == a3["true_driver"]["value"]] = a3["params"]["adherence_mean"]

    a_idx, i_idx = np.nonzero(plan != "")
    m = mean[a_idx]
    k = 20.0
    x = rng.beta(m * k, (1 - m) * k)
    secs = np.round(x * C.INTERVAL_SECONDS).astype(int)
    planned = plan[a_idx, i_idx]
    actual = np.where(x >= 0.5, planned, "aux_unplanned").astype(object)
    is_absent = absent[a_idx]
    secs[is_absent] = 0
    actual[is_absent] = "absent"

    starts = interval_starts(d)
    df = pd.DataFrame(
        {
            "agent_id": agents.ids[a_idx],
            "interval_start": starts[i_idx].strftime("%Y-%m-%d %H:%M:%S"),
            "actual_state": actual,
            "seconds_in_scheduled_state": secs,
        }
    )
    return df, absent


# ---------------------------------------------------------------------------
# Forecasts
# ---------------------------------------------------------------------------
def expected_volume(queue: str, d: date) -> np.ndarray:
    q = C.QUEUES[queue]
    day_mult = C.DOW_MULT[d.weekday()] * (1 + C.DAILY_TREND * (d - EPOCH).days)
    return q["base_daily"] * day_mult * INTRADAY


def expected_handle_seconds(queue: str) -> float:
    reasons = C.QUEUES[queue]["reasons"].values()
    talk = sum(w * t for w, t in reasons)
    first_leg = talk + C.HOLD_PROB * C.MEAN_HOLD + C.MEAN_ACW
    transfer_leg = 0.6 * talk + C.HOLD_PROB * C.MEAN_HOLD + C.MEAN_ACW
    return first_leg + C.TRANSFER_RATE * transfer_leg


def build_forecast(d: date, seed: int) -> pd.DataFrame:
    """Forecast is produced a week ahead from the normal pattern; it knows nothing of anomalies or holidays."""
    rng = rng_for(seed, d, S_FORECAST)
    starts = interval_starts(d).strftime("%Y-%m-%d %H:%M:%S")
    created = (datetime.combine(d, time(6)) - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    frames = []
    for queue in QUEUE_NAMES:
        exp = expected_volume(queue, d) * rng.lognormal(0, C.FORECAST_NOISE_SIGMA, C.N_INTERVALS)
        aht = expected_handle_seconds(queue) * rng.lognormal(0, 0.02, C.N_INTERVALS)
        frames.append(
            pd.DataFrame(
                {
                    "queue": queue,
                    "interval_start": starts,
                    "forecast_offered": np.round(exp, 1),
                    "forecast_aht_seconds": np.round(aht, 1),
                    "forecast_created_at": created,
                }
            )
        )
    return pd.concat(frames, ignore_index=True)


# ---------------------------------------------------------------------------
# Interactions
# ---------------------------------------------------------------------------
def pick_agents(
    rng: np.random.Generator,
    queue_idx: np.ndarray,
    interval_idx: np.ndarray,
    agents: Agents,
    available: np.ndarray,
    on_shift: np.ndarray,
) -> np.ndarray:
    """Assign each answered call an agent: skilled + available, else skilled on shift, else anyone available."""
    out = np.empty(len(queue_idx), dtype=np.int64)
    keys = queue_idx * C.N_INTERVALS + interval_idx
    for key in np.unique(keys):
        rows = np.where(keys == key)[0]
        q, i = divmod(int(key), C.N_INTERVALS)
        for pool in (
            agents.skills[:, q] & available[:, i],
            agents.skills[:, q] & on_shift[:, i],
            available[:, i],
            agents.skills[:, q],
        ):
            cand = np.where(pool)[0]
            if len(cand):
                break
        out[rows] = rng.choice(cand, size=len(rows))
    return out


def handle_components(
    rng: np.random.Generator,
    base_talk: np.ndarray,
    tenure_mult: np.ndarray,
    talk_mult: np.ndarray,
    hold_prob: np.ndarray,
    hold_mult: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = len(base_talk)
    talk = lognormal_with_mean(rng, base_talk * tenure_mult * talk_mult, C.TALK_SIGMA)
    hold = np.where(rng.random(n) < hold_prob, rng.exponential(C.MEAN_HOLD * hold_mult), 0.0)
    acw = rng.gamma(4.0, C.MEAN_ACW / 4.0, n)
    return np.round(talk), np.round(hold), np.round(acw)


def build_interactions(agents: Agents, d: date, plan: np.ndarray, absent: np.ndarray, seed: int) -> pd.DataFrame:
    vol_rng = rng_for(seed, d, S_VOLUME)
    rng = rng_for(seed, d, S_CALLS)
    xfer_rng = rng_for(seed, d, S_TRANSFER)

    on_shift = (plan != "") & ~absent[:, None]
    available = (plan == "available") & ~absent[:, None]
    tenure_mult = np.vectorize(C.TENURE_MULT.get)(tenure_band(agents.hire, d))

    a1, a2, a4 = (anomaly(x) for x in ("A1_billing_volume_spike", "A2_pharmacy_aht_prior_auth", "A4_labor_day_forecast_miss"))
    holiday_mult = a4["params"]["volume_mult"] if anomaly_active(a4["id"], d) else 1.0

    # 1) Arrivals per queue x interval
    q_list, i_list, reason_list, wait_mean_list = [], [], [], []
    reason_talk: dict[str, float] = {}
    for qi, queue in enumerate(QUEUE_NAMES):
        reasons = C.QUEUES[queue]["reasons"]
        names = list(reasons)
        weights = np.array([w for w, _ in reasons.values()])
        reason_talk.update({r: t for r, (_, t) in reasons.items()})

        exp = expected_volume(queue, d)
        lam = exp * vol_rng.lognormal(0, C.DAILY_NOISE_SIGMA) * holiday_mult
        counts = vol_rng.poisson(lam)
        extra = np.zeros(C.N_INTERVALS, dtype=int)
        if anomaly_active(a1["id"], d) and queue == a1["scope"]["queue"]:
            lo, hi = C.hhmm_to_interval(a1["window"]["start"]), C.hhmm_to_interval(a1["window"]["end"])
            extra[lo:hi] = vol_rng.poisson(exp[lo:hi] * a1["params"]["extra_volume_fraction"])

        load = (counts + extra) / exp
        mean_wait = np.minimum(C.BASE_MEAN_WAIT * load**C.WAIT_LOAD_EXPONENT, C.MAX_MEAN_WAIT)
        for i in range(C.N_INTERVALS):
            n_norm, n_extra = counts[i], extra[i]
            r = list(vol_rng.choice(names, size=n_norm, p=weights / weights.sum())) + [a1["true_driver"]["value"]] * n_extra
            q_list += [qi] * len(r)
            i_list += [i] * len(r)
            reason_list += r
            wait_mean_list += [mean_wait[i]] * len(r)

    n = len(q_list)
    q_idx = np.array(q_list, dtype=np.int64)
    i_idx = np.array(i_list, dtype=np.int64)
    reason = np.array(reason_list, dtype=object)
    wait_mean = np.array(wait_mean_list)

    open_ts = np.datetime64(datetime.combine(d, time(C.OPEN_HOUR)), "s")
    start = open_ts + (i_idx * C.INTERVAL_SECONDS + rng.integers(0, C.INTERVAL_SECONDS, n)).astype("timedelta64[s]")
    wait = rng.exponential(wait_mean)
    patience = rng.exponential(C.MEAN_PATIENCE, n)
    abandoned = patience < wait
    wait = np.round(np.where(abandoned, patience, wait)).astype(int)

    # 2) Agent + handle time for answered first segments
    ans = np.where(~abandoned)[0]
    agent = np.full(n, -1, dtype=np.int64)
    agent[ans] = pick_agents(rng, q_idx[ans], i_idx[ans], agents, available, on_shift)

    talk_mult = np.ones(n)
    hold_prob = np.full(n, C.HOLD_PROB)
    hold_mult = np.ones(n)
    if anomaly_active(a2["id"], d):
        lo, hi = C.hhmm_to_interval(a2["window"]["start"]), C.hhmm_to_interval(a2["window"]["end"])
        hit = (
            (q_idx == QUEUE_NAMES.index(a2["scope"]["queue"]))
            & (i_idx >= lo) & (i_idx < hi)
            & (reason == a2["true_driver"]["value"])
        )
        talk_mult[hit] = a2["params"]["talk_mult"]
        hold_mult[hit] = a2["params"]["hold_mult"]
        hold_prob[hit] = a2["params"]["hold_prob"]

    base_talk = np.array([reason_talk[r] for r in reason])
    talk, hold, acw = np.zeros(n), np.zeros(n), np.zeros(n)
    talk[ans], hold[ans], acw[ans] = handle_components(
        rng, base_talk[ans], tenure_mult[agent[ans]], talk_mult[ans], hold_prob[ans], hold_mult[ans]
    )

    answer = start + wait.astype("timedelta64[s]")
    end = np.where(abandoned, answer, answer + (talk + hold).astype(int).astype("timedelta64[s]"))

    # 3) Transfers -> second segment
    transferred = np.zeros(n, dtype=bool)
    transferred[ans] = xfer_rng.random(len(ans)) < C.TRANSFER_RATE
    t = np.where(transferred)[0]
    m = len(t)
    q2 = np.array([QUEUE_NAMES.index(C.TRANSFER_MAP[QUEUE_NAMES[q]]) for q in q_idx[t]], dtype=np.int64)
    start2 = end[t]
    i2 = np.clip(((start2 - open_ts).astype(int)) // C.INTERVAL_SECONDS, 0, C.N_INTERVALS - 1)
    wait2 = np.round(xfer_rng.exponential(25.0, m)).astype(int)
    abandoned2 = xfer_rng.random(m) < 0.03
    agent2 = np.full(m, -1, dtype=np.int64)
    a2_ans = np.where(~abandoned2)[0]
    agent2[a2_ans] = pick_agents(xfer_rng, q2[a2_ans], i2[a2_ans], agents, available, on_shift)
    talk2, hold2, acw2 = np.zeros(m), np.zeros(m), np.zeros(m)
    talk2[a2_ans], hold2[a2_ans], acw2[a2_ans] = handle_components(
        xfer_rng, 0.6 * base_talk[t][a2_ans], tenure_mult[agent2[a2_ans]],
        np.ones(len(a2_ans)), np.full(len(a2_ans), C.HOLD_PROB), np.ones(len(a2_ans)),
    )
    answer2 = start2 + wait2.astype("timedelta64[s]")
    end2 = np.where(abandoned2, answer2, answer2 + (talk2 + hold2).astype(int).astype("timedelta64[s]"))

    # 4) Assemble, ordered by first-segment start
    order = np.argsort(start, kind="stable")
    rank = np.empty(n, dtype=np.int64)
    rank[order] = np.arange(n)
    iid = np.array([f"I{d:%Y%m%d}{k:06d}" for k in rank + 1])

    def fmt(ts: np.ndarray, null: np.ndarray | None = None) -> np.ndarray:
        s = pd.to_datetime(ts).strftime("%Y-%m-%d %H:%M:%S").to_numpy(dtype=object)
        if null is not None:
            s[null] = None
        return s

    def agent_ids(idx: np.ndarray) -> np.ndarray:
        return np.where(idx >= 0, agents.ids[np.maximum(idx, 0)], None)

    seg1 = pd.DataFrame(
        {
            "segment_id": np.char.add(iid.astype(str), "-01"),
            "interaction_id": iid,
            "segment_seq": 1,
            "agent_id": agent_ids(agent),
            "queue": np.array(QUEUE_NAMES)[q_idx],
            "call_reason": reason,
            "start_ts": fmt(start),
            "answer_ts": fmt(answer, abandoned),
            "end_ts": fmt(end),
            "hold_seconds": hold.astype(int),
            "acw_seconds": acw.astype(int),
            "abandoned": abandoned,
            "transferred": transferred,
        }
    )
    seg2 = pd.DataFrame(
        {
            "segment_id": np.char.add(iid[t].astype(str), "-02"),
            "interaction_id": iid[t],
            "segment_seq": 2,
            "agent_id": agent_ids(agent2),
            "queue": np.array(QUEUE_NAMES)[q2],
            "call_reason": reason[t],
            "start_ts": fmt(start2),
            "answer_ts": fmt(answer2, abandoned2),
            "end_ts": fmt(end2),
            "hold_seconds": hold2.astype(int),
            "acw_seconds": acw2.astype(int),
            "abandoned": abandoned2,
            "transferred": False,
        }
    )
    return pd.concat([seg1, seg2], ignore_index=True).sort_values("segment_id", ignore_index=True)


def apply_data_quality(df: pd.DataFrame, d: date, seed: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Split a day's segments into (on-time rows incl. duplicates, rows that land in the next day's file)."""
    rng = rng_for(seed, d, S_DQ)
    n = len(df)
    batch = datetime.combine(d + timedelta(days=1), time(1))
    df = df.copy()
    df["ingested_at"] = (pd.Timestamp(batch) + pd.to_timedelta(rng.integers(0, 1800, n), unit="s")).strftime("%Y-%m-%d %H:%M:%S")

    late = rng.random(n) < C.LATE_RATE
    late_df = df[late].copy()
    late_df["ingested_at"] = (pd.Timestamp(batch) + pd.Timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    on_time = df[~late]

    dup = on_time[rng.random(len(on_time)) < C.DUPLICATE_RATE].copy()
    dup["ingested_at"] = (pd.to_datetime(dup["ingested_at"]) + pd.Timedelta(minutes=10)).dt.strftime("%Y-%m-%d %H:%M:%S")
    return pd.concat([on_time, dup], ignore_index=True), late_df


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
@dataclass
class DayOutput:
    interactions_on_time: pd.DataFrame
    interactions_late: pd.DataFrame
    schedules: pd.DataFrame
    agent_states: pd.DataFrame
    forecasts: pd.DataFrame


def generate_day(agents: Agents, d: date, seed: int) -> DayOutput:
    sched, plan = build_schedule(agents, d)
    states, absent = build_agent_states(agents, d, plan, seed)
    inter = build_interactions(agents, d, plan, absent, seed)
    on_time, late = apply_data_quality(inter, d, seed)
    return DayOutput(on_time, late, sched, states, build_forecast(d, seed))


def write_partition(df: pd.DataFrame, out: Path, table: str, d: date) -> None:
    path = out / table / f"dt={d.isoformat()}" / f"{table}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False)


def write_manifest() -> None:
    manifest = {
        "description": "Planted anomalies and their true drivers. Ground truth for the root-cause eval.",
        "generator_epoch": EPOCH.isoformat(),
        "anomalies": C.ANOMALIES,
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2) + "\n")


def run(start: date, days: int, out: Path, seed: int) -> None:
    agents = build_agents(seed)
    (out / "agents").mkdir(parents=True, exist_ok=True)
    agents.df.to_csv(out / "agents" / "agents.csv", index=False)

    # History starts at `start`: no late rows from before it.
    carry = pd.DataFrame()
    for k in range(days):
        d = start + timedelta(days=k)
        day = generate_day(agents, d, seed)
        write_partition(pd.concat([day.interactions_on_time, carry], ignore_index=True), out, "interactions", d)
        write_partition(day.schedules, out, "schedules", d)
        write_partition(day.agent_states, out, "agent_states", d)
        write_partition(day.forecasts, out, "forecasts", d)
        carry = day.interactions_late
        print(f"{d}  segments={len(day.interactions_on_time):>6}  late_out={len(carry):>3}")
    # Final day's late rows land in the following day's file.
    write_partition(carry, out, "interactions", start + timedelta(days=days))
    write_manifest()


def run_daily(d: date, out: Path, seed: int, history_start: date = EPOCH, late_only: bool = False) -> dict[str, int]:
    """Write exactly what the upstream export would deliver for day `d`: d's on-time
    segments plus the previous day's late arrivals. Deterministic, so re-running a
    day (Airflow retry or backfill) produces identical files.

    late_only: write just the previous day's late arrivals into d's interactions file
    (the tail after a backfill that ends on d-1, matching `run`'s final file)."""
    agents = build_agents(seed)
    carry = generate_day(agents, d - timedelta(days=1), seed).interactions_late if d > history_start else pd.DataFrame()
    if late_only:
        write_partition(carry, out, "interactions", d)
        return {"interactions": len(carry)}
    day = generate_day(agents, d, seed)
    interactions = pd.concat([day.interactions_on_time, carry], ignore_index=True)
    (out / "agents").mkdir(parents=True, exist_ok=True)
    agents.df.to_csv(out / "agents" / "agents.csv", index=False)
    write_partition(interactions, out, "interactions", d)
    write_partition(day.schedules, out, "schedules", d)
    write_partition(day.agent_states, out, "agent_states", d)
    write_partition(day.forecasts, out, "forecasts", d)
    return {"interactions": len(interactions), "schedules": len(day.schedules),
            "agent_states": len(day.agent_states), "forecasts": len(day.forecasts)}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--start", type=date.fromisoformat, default=EPOCH)
    p.add_argument("--days", type=int, default=90)
    p.add_argument("--out", type=Path, default=Path("data/raw"))
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--daily", type=date.fromisoformat, default=None,
                   help="write only this day's export (on-time rows + previous day's late rows)")
    args = p.parse_args()
    if args.daily:
        print(json.dumps(run_daily(args.daily, args.out, args.seed)))
    else:
        run(args.start, args.days, args.out, args.seed)


if __name__ == "__main__":
    main()
