"""Deterministic root-cause decomposition.

Given a metric, target dates (optionally a time-of-day window and scope filters)
and baseline dates, decompose the change across each allowed dimension.

Ratio metrics (AHT, SL, ASA, abandonment, adherence, forecast error) use an exact
shift-share decomposition. With segment weights w = den_i / den and rates
r = num_i / den_i, and R_b the overall baseline rate:

    mix_i  = (w_t,i - w_b,i) * (r_b,i - R_b)      # volume shifting between segments
    rate_i =  w_t,i * (r_t,i - r_b,i)             # a segment's own rate changing
    sum_i (mix_i + rate_i) = R_t - R_b            # exactly

Additive metrics (offered / handled contacts) compare per-day averages, so the
contribution of a segment is its change in contacts per day.

The LLM never computes any of this; it may only phrase the resulting table.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

from app.guardrails import validate
from rootcause.calendar import US_HOLIDAYS


@dataclass(frozen=True)
class MetricSpec:
    key: str
    label: str
    view: str
    num: str
    den: str | None            # None = additive count
    dimensions: tuple[str, ...]
    sign: int = 1               # -1 when the reported metric is 1 - num/den
    unit: str = "ratio"         # ratio | seconds | count
    has_intervals: bool = True


CONTACT_DIMS = ("queue", "call_reason", "site", "tenure_band", "interval_time")
QUEUE_DIMS = ("queue", "call_reason", "interval_time")

METRICS: dict[str, MetricSpec] = {
    m.key: m for m in [
        MetricSpec("aht", "AHT", "gov_contacts_interval", "total_handle_seconds", "handled_contacts", CONTACT_DIMS, unit="seconds"),
        MetricSpec("asa", "ASA", "gov_contacts_interval", "total_answer_wait_seconds", "handled_contacts", CONTACT_DIMS, unit="seconds"),
        MetricSpec("service_level", "Service level", "gov_contacts_interval", "answered_within_sl", "offered_contacts", QUEUE_DIMS),
        MetricSpec("abandonment_rate", "Abandonment rate", "gov_contacts_interval", "abandoned_contacts", "offered_contacts", QUEUE_DIMS),
        MetricSpec("offered_contacts", "Offered contacts", "gov_contacts_interval", "offered_contacts", None, QUEUE_DIMS, unit="count"),
        MetricSpec("handled_contacts", "Handled contacts", "gov_contacts_interval", "handled_contacts", None, CONTACT_DIMS, unit="count"),
        MetricSpec("schedule_adherence", "Schedule adherence", "gov_agent_daily", "adherent_seconds", "scheduled_seconds",
                   ("site", "tenure_band", "primary_queue"), has_intervals=False),
        MetricSpec("forecast_accuracy", "Forecast accuracy", "gov_queue_interval", "forecast_abs_error", "offered_contacts",
                   ("queue", "interval_time"), sign=-1),
    ]
}
VIEW_FILTERS = {
    "gov_contacts_interval": {"queue", "call_reason", "site", "tenure_band"},
    "gov_agent_daily": {"site", "tenure_band", "primary_queue"},
    "gov_queue_interval": {"queue"},
}
HHMM = re.compile(r"^(0\d|1\d|2[0-3]):[03]0$")


class ExplainError(ValueError):
    pass


@dataclass
class ExplainRequest:
    metric: str
    dates: list[date]
    baseline_dates: list[date] | None = None     # default: same weekday, previous 4 weeks
    filters: dict[str, str] = field(default_factory=dict)
    window: tuple[str, str] | None = None        # ("14:00", "16:00"), end exclusive
    dimensions: list[str] | None = None
    top_n: int = 3
    exclude: dict[str, str] = field(default_factory=dict)   # segments removed (used by the residual check)
    residual_check: bool = True


# A finding is "dominant" at >= DOMINANT_SHARE of the change. When one is, other findings are kept only if they
# still explain >= INDEPENDENT_SHARE of the change after the dominant segment is removed: a site that is just
# "the same calls, split by site" disappears; a genuinely separate problem stays.
DOMINANT_SHARE = 0.5
INDEPENDENT_SHARE = 0.25


@dataclass
class Segment:
    dimension: str
    value: str
    baseline_value: float | None
    target_value: float | None
    baseline_weight: float | None
    target_weight: float | None
    mix_effect: float
    rate_effect: float
    contribution: float
    share_of_change: float | None


@dataclass
class Finding:
    rank: int
    kind: str           # segment | calendar | broad
    dimension: str
    value: str
    detail: str
    share_of_change: float | None = None
    contribution: float | None = None
    effect: str | None = None   # rate | mix | volume


@dataclass
class ExplainResult:
    metric: str
    label: str
    unit: str
    filters: dict
    window: tuple[str, str] | None
    dates: list[str]
    baseline_dates: list[str]
    baseline_value: float
    target_value: float
    change: float
    change_pct: float | None
    findings: list[Finding]
    segments: dict[str, list[Segment]]
    sql: list[str]
    summary: str = ""
    summary_source: str = "template"   # template | llm
    suppressed: list[str] = field(default_factory=list)   # findings dropped as redundant with the main driver

    def to_dict(self) -> dict:
        return asdict(self)


def same_weekday_baseline(d: date, weeks: int = 4) -> list[date]:
    """The previous `weeks` same weekdays, skipping holidays (going further back to keep `weeks` days)."""
    out, w = [], 1
    while len(out) < weeks and w <= weeks + 4:
        x = d - timedelta(weeks=w)
        if x not in US_HOLIDAYS:
            out.append(x)
        w += 1
    return out


def default_baseline(dates: list[date], weeks: int = 4) -> list[date]:
    return sorted({x for d in dates for x in same_weekday_baseline(d, weeks)} - set(dates))


def _lit(d: date) -> str:
    return f"DATE '{d.isoformat()}'"


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


class RootCauseEngine:
    def __init__(self, executor, allowed_views: set[str]):
        self.executor = executor
        self.allowed = allowed_views
        self._values: dict[tuple[str, str], set[str]] = {}

    def _allowed_values(self, view: str, col: str) -> set[str]:
        key = (view, col)
        if key not in self._values:
            sql = validate(f"SELECT DISTINCT {col} FROM governed.{view} WHERE date >= DATE '1900-01-01'", self.allowed,
                           max_rows=10_000).sql
            self._values[key] = {str(r[0]) for r in self.executor.run(sql).rows}
        return self._values[key]

    def _check(self, req: ExplainRequest, spec: MetricSpec) -> list[str]:
        if not req.dates:
            raise ExplainError("at least one target date is required")
        for k, v in req.filters.items():
            if k not in VIEW_FILTERS[spec.view]:
                raise ExplainError(f"cannot filter {spec.key} on {k}; allowed: {sorted(VIEW_FILTERS[spec.view])}")
            if v not in self._allowed_values(spec.view, k):
                raise ExplainError(f"unknown {k} value {v!r}")
        if req.window:
            if not spec.has_intervals:
                raise ExplainError(f"{spec.key} has no time-of-day grain; omit window")
            if not all(HHMM.match(x) for x in req.window) or req.window[0] >= req.window[1]:
                raise ExplainError("window must be ('HH:MM', 'HH:MM') on half hours, start < end")
        dims = req.dimensions or [d for d in spec.dimensions if d not in req.filters]
        bad = set(dims) - set(spec.dimensions)
        if bad:
            raise ExplainError(f"dimensions not allowed for {spec.key}: {sorted(bad)}")
        return dims

    def explain(self, req: ExplainRequest) -> ExplainResult:
        spec = METRICS.get(req.metric)
        if not spec:
            raise ExplainError(f"unknown metric {req.metric!r}; choose from {sorted(METRICS)}")
        dims = self._check(req, spec)
        for k, v in req.exclude.items():
            if k not in spec.dimensions:
                raise ExplainError(f"cannot exclude on {k}")
            if v not in self._allowed_values(spec.view, k):
                raise ExplainError(f"unknown {k} value {v!r}")
        target = sorted(set(req.dates))
        baseline = sorted(set(req.baseline_dates or default_baseline(target)) - set(target))
        if not baseline:
            raise ExplainError("baseline dates are empty")

        where = [f"date IN ({', '.join(_lit(d) for d in target + baseline)})"]
        where += [f"{k} = {_q(v)}" for k, v in sorted(req.filters.items())]
        where += [f"{k} <> {_q(v)}" for k, v in sorted(req.exclude.items())]
        if req.window:
            where.append(f"interval_time >= {_q(req.window[0])} AND interval_time < {_q(req.window[1])}")
        is_t = f"date IN ({', '.join(_lit(d) for d in target)})"
        den = spec.den or spec.num

        sqls, segments = [], {}
        for dim in dims:
            sql = (f"SELECT CAST({dim} AS VARCHAR) AS segment, "
                   f"SUM(CASE WHEN {is_t} THEN {spec.num} ELSE 0 END) AS n_t, "
                   f"SUM(CASE WHEN {is_t} THEN {den} ELSE 0 END) AS d_t, "
                   f"SUM(CASE WHEN NOT ({is_t}) THEN {spec.num} ELSE 0 END) AS n_b, "
                   f"SUM(CASE WHEN NOT ({is_t}) THEN {den} ELSE 0 END) AS d_b "
                   f"FROM governed.{spec.view} WHERE {' AND '.join(where)} GROUP BY 1")
            vq = validate(sql, self.allowed, max_rows=10_000)
            sqls.append(vq.sql)
            rows = [(str(r[0]), *(float(x or 0) for x in r[1:])) for r in self.executor.run(vq.sql).rows]
            if spec.view == "gov_contacts_interval" and dim in ("site", "tenure_band") and spec.den == "handled_contacts":
                rows = [r for r in rows if r[0] != "(unanswered)"]
            segments[dim] = rows

        # Overall values from any one dimension (all partition the same population).
        first = next(iter(segments.values()))
        N_t, D_t, N_b, D_b = (sum(r[i] for r in first) for i in range(1, 5))
        nt_days, nb_days = len(target), len(baseline)
        if spec.den is None:
            R_t, R_b = N_t / nt_days, N_b / nb_days
        else:
            if D_t == 0 or D_b == 0:
                raise ExplainError("no data in the target or baseline period for this scope")
            R_t, R_b = N_t / D_t, N_b / D_b
        report = (lambda r: 1 - r) if spec.sign < 0 else (lambda r: r)
        change = (R_t - R_b) * spec.sign

        out: dict[str, list[Segment]] = {}
        for dim, rows in segments.items():
            segs = []
            for value, n_t, d_t, n_b, d_b in rows:
                if spec.den is None:
                    v_t, v_b = n_t / nt_days, n_b / nb_days
                    contrib = v_t - v_b
                    segs.append(Segment(dim, value, v_b, v_t, None, None, 0.0, contrib, contrib,
                                        contrib / change if change else None))
                    continue
                w_t, w_b = d_t / D_t, d_b / D_b
                r_t = n_t / d_t if d_t else None
                r_b = n_b / d_b if d_b else None
                rb_eff = r_b if r_b is not None else R_b
                mix = (w_t - w_b) * (rb_eff - R_b) * spec.sign
                rate = (w_t * (r_t - rb_eff) if r_t is not None else 0.0) * spec.sign
                c = mix + rate
                segs.append(Segment(dim, value,
                                    report(r_b) if r_b is not None else None, report(r_t) if r_t is not None else None,
                                    w_b, w_t, mix, rate, c, c / change if change else None))
            segs.sort(key=lambda s: -(s.contribution * (1 if change >= 0 else -1)))
            out[dim] = segs

        findings = self._findings(target, out, change, spec, req.top_n * 3)
        findings, suppressed = self._drop_redundant(req, findings, change)
        bv, tv = report(R_b), report(R_t)
        return ExplainResult(
            metric=spec.key, label=spec.label, unit=spec.unit, filters=dict(req.filters), window=req.window,
            dates=[d.isoformat() for d in target], baseline_dates=[d.isoformat() for d in baseline],
            baseline_value=bv, target_value=tv, change=tv - bv,
            change_pct=((tv - bv) / bv) if bv else None, findings=findings, segments=out, sql=sqls,
            suppressed=suppressed,
        )

    def _drop_redundant(self, req: ExplainRequest, findings: list[Finding], change: float) -> tuple[list[Finding], list[str]]:
        segs = [f for f in findings if f.kind == "segment"]
        other = [f for f in findings if f.kind != "segment"]
        if not segs or not change or not req.residual_check or (segs[0].share_of_change or 0) < DOMINANT_SHARE:
            kept = segs[: req.top_n]
        else:
            top = segs[0]
            from dataclasses import replace
            try:
                res = self.explain(replace(req, exclude={**req.exclude, top.dimension: top.value},
                                           residual_check=False, top_n=50))
                resid = {(s.dimension, s.value): s.contribution for ss in res.segments.values() for s in ss}
            except ExplainError:
                resid = {}
            kept, dropped = [top], []
            for f in segs[1:]:
                if f.dimension == top.dimension:
                    ok = (f.share_of_change or 0) >= INDEPENDENT_SHARE
                else:
                    r = resid.get((f.dimension, f.value), 0.0)
                    ok = r * change > 0 and abs(r) >= INDEPENDENT_SHARE * abs(change)
                    if ok:
                        f.detail += f" (independent of {top.dimension} = {top.value})"
                (kept if ok else dropped).append(f)
            kept = kept[: req.top_n]
            findings = [f for f in other if f.kind == "calendar"] + kept + [f for f in other if f.kind != "calendar"]
            for i, f in enumerate(findings, 1):
                f.rank = i
            return findings, [f"{f.dimension} = {f.value}" for f in dropped]
        findings = [f for f in other if f.kind == "calendar"] + kept + [f for f in other if f.kind != "calendar"]
        for i, f in enumerate(findings, 1):
            f.rank = i
        return findings, []

    def _findings(self, target, segments, change, spec, top_n) -> list[Finding]:
        findings: list[Finding] = []
        for d in target:
            if d in US_HOLIDAYS:
                findings.append(Finding(0, "calendar", "date", d.isoformat(),
                                        f"{d.isoformat()} is {US_HOLIDAYS[d]} (US federal holiday)"))
        direction = 1 if change >= 0 else -1
        pool = [s for segs in segments.values() for s in segs if s.contribution * direction > 0]
        pool.sort(key=lambda s: -abs(s.contribution))
        for s in pool[:top_n]:
            effect = "volume" if spec.den is None else ("rate" if abs(s.rate_effect) >= abs(s.mix_effect) else "mix")
            findings.append(Finding(0, "segment", s.dimension, s.value, _describe(s, effect, spec),
                                    s.share_of_change, s.contribution, effect))
        # Breadth: no single segment explains most of the change in any dimension.
        top_shares = [max((s.share_of_change or 0) for s in segs) for segs in segments.values() if segs]
        if top_shares and max(top_shares) < 0.5:
            findings.append(Finding(0, "broad", "*", "*",
                                    "No single segment explains most of the change; it is spread across "
                                    + ", ".join(sorted(segments)) + "."))
        for i, f in enumerate(findings, 1):
            f.rank = i
        return findings


def fmt_value(v: float | None, unit: str) -> str:
    if v is None:
        return "n/a"
    if unit == "ratio":
        return f"{v:.1%}"
    if unit == "seconds":
        return f"{v:,.0f}s"
    return f"{v:,.0f}"


def change_text(baseline: float, target: float, change_pct: float | None, unit: str) -> str:
    """Ratio metrics change in percentage POINTS (90.5% -> 85.7% is -4.8 pts, not -5%)."""
    if unit == "ratio":
        return f"{(target - baseline) * 100:+.1f} pts".replace("-", "−")
    return f"{change_pct:+.0%}".replace("-", "−") if change_pct is not None else ""


def share_text(share: float | None) -> str:
    """Plain wording for a segment's share of a change. Shares above 100% are real (other segments moved the
    other way) but read as errors, so they are described rather than printed."""
    if share is None:
        return "part of the change"
    if share > 1.05:
        return "more than the entire change (other segments partly offset it)"
    if share >= 0.9:
        return "almost all of the change"
    return f"{share:.0%} of the change"


def _describe(s: Segment, effect: str, spec: MetricSpec) -> str:
    share = share_text(s.share_of_change)
    if effect == "volume":
        return (f"{s.dimension} = {s.value}: {share}; {fmt_value(s.baseline_value, 'count')} → "
                f"{fmt_value(s.target_value, 'count')} per day")
    if effect == "rate":
        return (f"{s.dimension} = {s.value}: {share}; its {spec.label} went "
                f"{fmt_value(s.baseline_value, spec.unit)} → {fmt_value(s.target_value, spec.unit)}")
    return (f"{s.dimension} = {s.value}: {share}; its share of volume went "
            f"{(s.baseline_weight or 0):.0%} → {(s.target_weight or 0):.0%}")
