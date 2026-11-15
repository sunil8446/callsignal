"""Static configuration for the synthetic contact center.

Everything the generator plants (including anomalies) is declared here, so the
anomaly manifest is written from the same source the data is generated from.
"""

from __future__ import annotations

from datetime import date

N_AGENTS = 200
OPEN_HOUR = 8            # 08:00 local
N_INTERVALS = 24         # 30-minute intervals, 08:00-19:30 starts
INTERVAL_SECONDS = 1800
TIMEZONE = "America/New_York"

SITES = {"Phoenix": 0.40, "Pittsburgh": 0.35, "Orlando": 0.25}

# Weekday base volume (offered calls per day) and call reasons with
# (mix weight, mean talk seconds).
QUEUES: dict[str, dict] = {
    "Pharmacy": {
        "base_daily": 1600,
        "reasons": {
            "Refill status": (0.35, 240),
            "Prior authorization": (0.25, 480),
            "Drug coverage": (0.20, 360),
            "Order tracking": (0.20, 200),
        },
    },
    "Billing": {
        "base_daily": 1100,
        "reasons": {
            "Payment arrangement": (0.30, 420),
            "Unexpected charge": (0.20, 360),
            "Payment posting": (0.30, 240),
            "Copay question": (0.20, 300),
        },
    },
    "Claims": {
        "base_daily": 900,
        "reasons": {
            "Claim status": (0.45, 300),
            "Claim denial": (0.30, 540),
            "Claim submission": (0.25, 420),
        },
    },
    "Enrollment": {
        "base_daily": 600,
        "reasons": {
            "New enrollment": (0.35, 720),
            "Plan change": (0.35, 540),
            "Cancellation": (0.30, 420),
        },
    },
    "Benefits": {
        "base_daily": 700,
        "reasons": {
            "Coverage question": (0.50, 360),
            "ID card": (0.25, 180),
            "Provider network": (0.25, 300),
        },
    },
    "Technical Support": {
        "base_daily": 400,
        "reasons": {
            "Login issue": (0.50, 300),
            "App error": (0.30, 420),
            "Password reset": (0.20, 180),
        },
    },
}

# Where a transferred call goes.
TRANSFER_MAP = {
    "Pharmacy": "Benefits",
    "Billing": "Claims",
    "Claims": "Billing",
    "Enrollment": "Benefits",
    "Benefits": "Pharmacy",
    "Technical Support": "Enrollment",
}
TRANSFER_RATE = 0.07

# Monday=0 ... Sunday=6
DOW_MULT = [1.25, 1.10, 1.00, 0.97, 0.92, 0.45, 0.30]
DAILY_TREND = 0.001        # +0.1% volume per day
DAILY_NOISE_SIGMA = 0.04   # day-level volume noise per queue
FORECAST_NOISE_SIGMA = 0.03

# Intraday arrival shape: morning ramp, late-morning peak, lunch dip, afternoon peak.
INTRADAY = [
    0.025, 0.035, 0.045, 0.055, 0.060, 0.062, 0.060, 0.055,  # 08:00-11:30
    0.045, 0.042, 0.050, 0.056, 0.058, 0.055, 0.050, 0.045,  # 12:00-15:30
    0.038, 0.033, 0.030, 0.027, 0.024, 0.020, 0.017, 0.013,  # 16:00-19:30
]

# Queueing behaviour (simplified: staffing is assumed planned to the forecast).
BASE_MEAN_WAIT = 10.0      # seconds at load factor 1.0
WAIT_LOAD_EXPONENT = 4.0
MAX_MEAN_WAIT = 600.0
MEAN_PATIENCE = 180.0      # seconds before a caller gives up
TALK_SIGMA = 0.45          # lognormal sigma for talk time
HOLD_PROB = 0.30
MEAN_HOLD = 60.0
MEAN_ACW = 55.0

TENURE_MULT = {"0-6 months": 1.18, "6-24 months": 1.00, "24+ months": 0.92}

# Data-quality issues the pipeline must handle.
LATE_RATE = 0.01           # rows that arrive in the next day's file
DUPLICATE_RATE = 0.003     # rows emitted twice

BASE_ADHERENCE = 0.93
ABSENCE_RATE = 0.03

# ---------------------------------------------------------------------------
# Planted anomalies. Each has a known true driver that the root-cause engine
# must recover. Written verbatim into anomaly_manifest.json.
# ---------------------------------------------------------------------------
ANOMALIES = [
    {
        "id": "A1_billing_volume_spike",
        "type": "volume_spike",
        "metric": "offered_contacts",
        "date": "2026-09-17",
        "window": {"start": "08:00", "end": "20:00"},
        "scope": {"queue": "Billing"},
        "true_driver": {"dimension": "call_reason", "value": "Unexpected charge"},
        "mechanism": "Extra 'Unexpected charge' calls equal to 60% of normal Billing volume (a statement error).",
        "params": {"extra_volume_fraction": 0.60},
        "question": "Why did Billing call volume spike on 2026-09-17?",
    },
    {
        "id": "A2_pharmacy_aht_prior_auth",
        "type": "rate_increase",
        "metric": "aht",
        "date": "2026-10-06",
        "window": {"start": "14:00", "end": "16:00"},
        "scope": {"queue": "Pharmacy"},
        "true_driver": {"dimension": "call_reason", "value": "Prior authorization"},
        "mechanism": "Talk and hold time for 'Prior authorization' calls roughly doubled (a payer portal outage); other reasons unchanged.",
        "params": {"talk_mult": 2.1, "hold_mult": 2.0, "hold_prob": 0.7},
        "question": "Why did Pharmacy AHT rise on 2026-10-06 between 2 and 4 PM?",
    },
    {
        "id": "A3_orlando_adherence_drop",
        "type": "rate_decrease",
        "metric": "schedule_adherence",
        "date_range": ["2026-10-19", "2026-10-23"],
        "scope": {},
        "true_driver": {"dimension": "site", "value": "Orlando"},
        "mechanism": "Orlando agents' adherence fell from ~93% to ~74% (a site-level system issue forcing unplanned aux time).",
        "params": {"adherence_mean": 0.74},
        "question": "Why did schedule adherence drop the week of 2026-10-19?",
    },
    {
        "id": "A4_labor_day_forecast_miss",
        "type": "forecast_miss",
        "metric": "forecast_accuracy",
        "date": "2026-09-07",
        "scope": {},
        "true_driver": {"dimension": "date", "value": "2026-09-07", "label": "Labor Day holiday missing from forecast calendar"},
        "mechanism": "Actual volume across all queues was ~45% of a normal Monday; the forecast assumed a normal Monday.",
        "params": {"volume_mult": 0.45},
        "question": "Why was forecast accuracy so poor on 2026-09-07?",
    },
]


def anomaly_dates(a: dict) -> list[date]:
    if "date" in a:
        return [date.fromisoformat(a["date"])]
    start, end = (date.fromisoformat(x) for x in a["date_range"])
    return [date.fromordinal(o) for o in range(start.toordinal(), end.toordinal() + 1)]


def hhmm_to_interval(hhmm: str) -> int:
    h, m = (int(x) for x in hhmm.split(":"))
    return (h - OPEN_HOUR) * 2 + m // 30
