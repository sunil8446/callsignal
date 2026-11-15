"""Weekly operations summary agent.

Plan, executed with tools rather than free-form generation:
  1. SCAN the week with fixed detectors (daily and intraday) against the same weekdays
     of the previous four weeks.
  2. EXPLAIN each detection with the deterministic root-cause engine.
  3. DRAFT a summary from those results (template; an LLM may rephrase each item, under
     the same number-grounding check as /explain).
  4. WAIT for a supervisor: a draft is stored as `pending` and can only be "sent" after
     approval. Reviewer edits are measured (edit ratio) to track draft quality.
"""

from __future__ import annotations

import difflib
import json
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb

from app.guardrails import validate
from rootcause.engine import ExplainRequest, RootCauseEngine, change_text, fmt_value, same_weekday_baseline
from rootcause.summary import summarize

QUEUES = ["Pharmacy", "Billing", "Claims", "Enrollment", "Benefits", "Technical Support"]

# Detector thresholds (documented in the draft's Method section).
# NOTE: tuned on this synthetic dataset (the same one the agent eval uses), so control-week
# false-flag rates are optimistic; re-tune on real history before trusting them.
VOLUME_PCT = 0.30          # daily offered contacts, per queue ...
VOLUME_MIN_ABS = 150       # ... and at least this many contacts/day of change
SL_DROP_PTS = 0.20         # daily service level, per queue
AHT_WINDOW_PCT = 0.25      # 2-hour rolling AHT window, per queue
AHT_WINDOW_MIN_HANDLED = 100
ADHERENCE_DROP_PTS = 0.10   # daily, per site (explained center-wide so the site shows up as the driver)
FORECAST_DROP_PTS = 0.15   # daily forecast accuracy, whole center
CENTER_WIDE_QUEUES = 4     # same metric flagged in >= this many queues on a day -> one center-wide item


@dataclass
class Detection:
    metric: str
    dates: list[str]
    filters: dict
    window: tuple[str, str] | None
    observed: float
    baseline: float
    detector: str

    @property
    def key(self) -> tuple:
        return (self.metric, tuple(sorted(self.filters.items())), self.window)


@dataclass
class Item:
    detection: Detection
    headline: str
    summary: str
    summary_source: str
    findings: list[dict]
    severity: float


@dataclass
class Draft:
    draft_id: str
    week_start: str
    week_end: str
    created_at: str
    status: str                     # pending | approved | rejected | sent
    draft_md: str
    items: list[dict] = field(default_factory=list)
    final_md: str | None = None
    reviewer: str | None = None
    reviewed_at: str | None = None
    edit_ratio: float | None = None  # 0 = approved unchanged, 1 = fully rewritten
    sent_at: str | None = None


def _d(x: date) -> str:
    return f"DATE '{x.isoformat()}'"


class WeeklyAgent:
    def __init__(self, executor, allowed_views: set[str], llm=None):
        self.ex = executor
        self.allowed = allowed_views
        self.engine = RootCauseEngine(executor, allowed_views)
        self.llm = llm

    def _q(self, sql: str) -> list[list]:
        return self.ex.run(validate(sql, self.allowed, max_rows=10_000).sql).rows

    @staticmethod
    def _baseline_days(d: date) -> list[date]:
        return same_weekday_baseline(d)

    # ------------------------------------------------------------------ 1. scan
    def scan(self, week_start: date) -> list[Detection]:
        days = [week_start + timedelta(days=i) for i in range(7)]
        dets: list[Detection] = []
        for d in days:
            base = self._baseline_days(d)
            allds = ", ".join(_d(x) for x in [d] + base)
            rows = self._q(f"""
                SELECT queue, date = {_d(d)} AS is_t,
                       SUM(offered_contacts), SUM(answered_within_sl), COUNT(DISTINCT date)
                FROM governed.gov_queue_daily WHERE date IN ({allds}) GROUP BY queue, is_t""")
            agg = {(q, t): (o, a, n) for q, t, o, a, n in rows}
            for q in QUEUES:
                if (q, True) not in agg or (q, False) not in agg:
                    continue
                (o_t, a_t, _), (o_b, a_b, n_b) = agg[(q, True)], agg[(q, False)]
                vol_b = o_b / n_b
                if vol_b and abs(o_t / vol_b - 1) >= VOLUME_PCT and abs(o_t - vol_b) >= VOLUME_MIN_ABS:
                    dets.append(Detection("offered_contacts", [d.isoformat()], {"queue": q}, None, o_t, vol_b, "daily volume"))
                if o_t and o_b and (a_b / o_b) - (a_t / o_t) >= SL_DROP_PTS:
                    dets.append(Detection("service_level", [d.isoformat()], {"queue": q}, None, a_t / o_t, a_b / o_b, "daily SL"))
            dets += self._scan_aht_windows(d, base)
            for site, t, b in self._q(f"""
                    SELECT site,
                           SUM(CASE WHEN date = {_d(d)} THEN adherent_seconds END) / SUM(CASE WHEN date = {_d(d)} THEN scheduled_seconds END),
                           SUM(CASE WHEN date <> {_d(d)} THEN adherent_seconds END) / SUM(CASE WHEN date <> {_d(d)} THEN scheduled_seconds END)
                    FROM governed.gov_agent_daily WHERE date IN ({allds}) GROUP BY site"""):
                if t is not None and b is not None and b - t >= ADHERENCE_DROP_PTS:
                    dets.append(Detection("schedule_adherence", [d.isoformat()], {}, None, t, b, f"site {site} adherence"))
            r = self._q(f"""
                SELECT 1 - SUM(CASE WHEN date = {_d(d)} THEN forecast_abs_error END) / SUM(CASE WHEN date = {_d(d)} THEN offered_contacts END),
                       1 - SUM(CASE WHEN date <> {_d(d)} THEN forecast_abs_error END) / SUM(CASE WHEN date <> {_d(d)} THEN offered_contacts END)
                FROM governed.gov_queue_daily WHERE date IN ({allds})""")[0]
            if r[0] is not None and r[1] is not None and r[1] - r[0] >= FORECAST_DROP_PTS:
                dets.append(Detection("forecast_accuracy", [d.isoformat()], {}, None, r[0], r[1], "daily forecast accuracy"))
        return self._consolidate(dets)

    def _scan_aht_windows(self, d: date, base: list[date]) -> list[Detection]:
        rows = self._q(f"""
            SELECT queue, interval_time, date = {_d(d)} AS is_t, SUM(total_handle_seconds), SUM(handled_contacts)
            FROM governed.gov_queue_interval WHERE date IN ({", ".join(_d(x) for x in [d] + base)})
            GROUP BY queue, interval_time, is_t""")
        data: dict = {}
        for q, it, t, hs, n in rows:
            data.setdefault(q, {}).setdefault(it, {})[t] = (hs, n)
        out = []
        for q, by_it in data.items():
            times = sorted(by_it)
            best = None
            for i in range(len(times) - 3):
                w = times[i:i + 4]
                ht = sum(by_it[x].get(True, (0, 0))[0] for x in w)
                nt = sum(by_it[x].get(True, (0, 0))[1] for x in w)
                hb = sum(by_it[x].get(False, (0, 0))[0] for x in w)
                nb = sum(by_it[x].get(False, (0, 0))[1] for x in w)
                if nt < AHT_WINDOW_MIN_HANDLED or not nb:
                    continue
                change = (ht / nt) / (hb / nb) - 1
                if change >= AHT_WINDOW_PCT and (best is None or change > best[0]):
                    end_h, end_m = (int(x) for x in w[-1].split(":"))
                    end = f"{end_h + (end_m + 30) // 60:02d}:{(end_m + 30) % 60:02d}"
                    best = (change, w[0], end, ht / nt, hb / nb)
            if best:
                out.append(Detection("aht", [d.isoformat()], {"queue": q}, (best[1], best[2]), best[3], best[4], "2-hour AHT window"))
        return out

    @staticmethod
    def _consolidate(dets: list[Detection]) -> list[Detection]:
        # Same metric flagged in many queues on a day -> one center-wide detection.
        by_day_metric: dict = {}
        for x in dets:
            if "queue" in x.filters and x.window is None:
                by_day_metric.setdefault((x.metric, x.dates[0]), []).append(x)
        drop = set()
        merged = []
        for (metric, day), xs in by_day_metric.items():
            if len(xs) >= CENTER_WIDE_QUEUES:
                drop |= {id(x) for x in xs}
                merged.append(Detection(metric, [day], {}, None, sum(x.observed for x in xs), sum(x.baseline for x in xs),
                                        f"{len(xs)} queues"))
        dets = [x for x in dets if id(x) not in drop] + merged
        # Consecutive days of the same detection -> one date range.
        dets.sort(key=lambda x: (x.key, x.dates[0]))
        out: list[Detection] = []
        for x in dets:
            prev = out[-1] if out else None
            if prev and prev.key == x.key and date.fromisoformat(x.dates[0]) - date.fromisoformat(prev.dates[-1]) == timedelta(days=1):
                prev.dates.append(x.dates[0])
                continue
            out.append(Detection(x.metric, list(x.dates), dict(x.filters), x.window, x.observed, x.baseline, x.detector))
        return out

    # ------------------------------------------------------------------ 2-3. explain + draft
    def explain(self, det: Detection) -> Item:
        res = self.engine.explain(ExplainRequest(det.metric, [date.fromisoformat(x) for x in det.dates],
                                                 filters=det.filters, window=det.window))
        text, source, _ = summarize(res, self.llm)
        scope = next(iter(det.filters.values()), None) or "Center-wide"
        span = det.dates[0] if len(det.dates) == 1 else f"{det.dates[0]} to {det.dates[-1]}"
        if det.window:
            span += f" {det.window[0]}–{det.window[1]}"
        delta = change_text(res.baseline_value, res.target_value, res.change_pct, res.unit)
        label = res.label if scope != "Center-wide" else res.label[0].lower() + res.label[1:] if res.label != "AHT" else res.label
        headline = (f"{scope} {label}: {fmt_value(res.baseline_value, res.unit)} → "
                    f"{fmt_value(res.target_value, res.unit)} ({delta}) on {span}")
        findings = [{"rank": f.rank, "kind": f.kind, "dimension": f.dimension, "value": f.value, "detail": f.detail}
                    for f in res.findings]
        return Item(det, headline, text, source, findings, abs(res.change_pct or 0))

    def headline_table(self, week_start: date) -> list[tuple[str, str, str, str]]:
        end = week_start + timedelta(days=6)
        b0 = week_start - timedelta(weeks=4)
        is_t = f"date BETWEEN {_d(week_start)} AND {_d(end)}"
        q = self._q(f"""
            SELECT
              SUM(CASE WHEN {is_t} THEN offered_contacts END) / 7.0,
              SUM(CASE WHEN NOT ({is_t}) THEN offered_contacts END) / 28.0,
              SUM(CASE WHEN {is_t} THEN answered_within_sl END) / SUM(CASE WHEN {is_t} THEN offered_contacts END),
              SUM(CASE WHEN NOT ({is_t}) THEN answered_within_sl END) / SUM(CASE WHEN NOT ({is_t}) THEN offered_contacts END),
              SUM(CASE WHEN {is_t} THEN total_handle_seconds END) / SUM(CASE WHEN {is_t} THEN handled_contacts END),
              SUM(CASE WHEN NOT ({is_t}) THEN total_handle_seconds END) / SUM(CASE WHEN NOT ({is_t}) THEN handled_contacts END),
              SUM(CASE WHEN {is_t} THEN abandoned_contacts END) / SUM(CASE WHEN {is_t} THEN offered_contacts END),
              SUM(CASE WHEN NOT ({is_t}) THEN abandoned_contacts END) / SUM(CASE WHEN NOT ({is_t}) THEN offered_contacts END),
              1 - SUM(CASE WHEN {is_t} THEN forecast_abs_error END) / SUM(CASE WHEN {is_t} THEN offered_contacts END),
              1 - SUM(CASE WHEN NOT ({is_t}) THEN forecast_abs_error END) / SUM(CASE WHEN NOT ({is_t}) THEN offered_contacts END)
            FROM governed.gov_queue_daily WHERE date BETWEEN {_d(b0)} AND {_d(end)}""")[0]
        a = self._q(f"""
            SELECT SUM(CASE WHEN {is_t} THEN adherent_seconds END) / SUM(CASE WHEN {is_t} THEN scheduled_seconds END),
                   SUM(CASE WHEN NOT ({is_t}) THEN adherent_seconds END) / SUM(CASE WHEN NOT ({is_t}) THEN scheduled_seconds END)
            FROM governed.gov_agent_daily WHERE date BETWEEN {_d(b0)} AND {_d(end)}""")[0]
        rows = [("Offered contacts / day", q[0], q[1], "count"), ("Service level", q[2], q[3], "ratio"),
                ("AHT", q[4], q[5], "seconds"), ("Abandonment rate", q[6], q[7], "ratio"),
                ("Schedule adherence", a[0], a[1], "ratio"), ("Forecast accuracy", q[8], q[9], "ratio")]
        out = []
        for label, t, b, unit in rows:
            if t is None or b is None:
                continue
            delta = f"{(t - b) * 100:+.1f} pts" if unit == "ratio" else f"{t / b - 1:+.1%}"
            out.append((label, fmt_value(t, unit), fmt_value(b, unit), delta))
        return out

    def draft(self, week_start: date, complete_through: date) -> Draft:
        if week_start.weekday() != 6:
            raise ValueError("week_start must be a Sunday")
        week_end = week_start + timedelta(days=6)
        if week_end > complete_through:
            raise ValueError(f"week ends {week_end}, but data is complete only through {complete_through}")
        items = sorted((self.explain(d) for d in self.scan(week_start)), key=lambda i: -i.severity)
        lines = [
            f"# Weekly operations summary: {week_start:%b %-d} – {week_end:%b %-d, %Y}",
            "",
            f"_Draft by the CallSignal agent from governed data complete through {complete_through}. "
            "Pending supervisor review; not sent._",
            "",
            "## Headline metrics (this week vs previous 4 weeks)",
            "",
            "| Metric | This week | Previous 4 weeks | Change |",
            "|---|---|---|---|",
        ]
        lines += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in self.headline_table(week_start)]
        lines += ["", f"## Notable changes ({len(items)})", ""]
        if not items:
            lines.append("No metric crossed a detection threshold this week.")
        for i, it in enumerate(items, 1):
            lines += [f"{i}. **{it.headline}.** {it.summary}", ""]
        lines += [
            "## Method", "",
            f"Each day is compared with the same weekday in the previous four weeks (holidays excluded). Flags: queue volume "
            f"±{VOLUME_PCT:.0%} and ≥{VOLUME_MIN_ABS}/day, "
            f"queue service level −{SL_DROP_PTS * 100:.0f} pts, any 2-hour queue AHT window +{AHT_WINDOW_PCT:.0%} "
            f"(≥{AHT_WINDOW_MIN_HANDLED} handled), site adherence −{ADHERENCE_DROP_PTS * 100:.0f} pts, center forecast "
            f"accuracy −{FORECAST_DROP_PTS * 100:.0f} pts. Drivers come from the deterministic root-cause engine.",
        ]
        return Draft(str(uuid.uuid4()), week_start.isoformat(), week_end.isoformat(),
                     datetime.now(UTC).isoformat(timespec="seconds"), "pending", "\n".join(lines) + "\n",
                     items=[{"headline": it.headline, "summary": it.summary, "summary_source": it.summary_source,
                             "detection": asdict(it.detection), "findings": it.findings} for it in items])


class DraftStore:
    """Drafts and their review trail. Sending is only possible from `approved`."""

    def __init__(self, path: Path, outbox: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(path))
        self.outbox = outbox
        self.lock = threading.Lock()
        self.con.execute("""CREATE TABLE IF NOT EXISTS weekly_drafts (
            draft_id VARCHAR PRIMARY KEY, week_start VARCHAR, week_end VARCHAR, created_at VARCHAR, status VARCHAR,
            draft_md VARCHAR, items VARCHAR, final_md VARCHAR, reviewer VARCHAR, reviewed_at VARCHAR,
            edit_ratio DOUBLE, sent_at VARCHAR)""")

    def save(self, d: Draft) -> None:
        row = asdict(d)
        row["items"] = json.dumps(row["items"], default=str)
        with self.lock:
            self.con.execute(f"INSERT OR REPLACE INTO weekly_drafts ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                             list(row.values()))

    def get(self, draft_id: str) -> Draft | None:
        with self.lock:
            cur = self.con.execute("SELECT * FROM weekly_drafts WHERE draft_id = ?", [draft_id])
            r = cur.fetchone()
            cols = [c[0] for c in cur.description]
        if not r:
            return None
        d = dict(zip(cols, r))
        d["items"] = json.loads(d["items"] or "[]")
        return Draft(**d)

    def review(self, draft_id: str, approve: bool, reviewer: str, final_md: str | None = None) -> Draft:
        d = self.get(draft_id)
        if d is None:
            raise KeyError(draft_id)
        if d.status != "pending":
            raise ValueError(f"draft is {d.status}, not pending")
        d.status = "approved" if approve else "rejected"
        d.reviewer, d.reviewed_at = reviewer, datetime.now(UTC).isoformat(timespec="seconds")
        if approve:
            d.final_md = final_md if final_md is not None else d.draft_md
            d.edit_ratio = round(1 - difflib.SequenceMatcher(None, d.draft_md, d.final_md).ratio(), 4)
        self.save(d)
        return d

    def send(self, draft_id: str) -> Path:
        """The only path out. Refuses anything a human has not approved."""
        d = self.get(draft_id)
        if d is None:
            raise KeyError(draft_id)
        if d.status != "approved":
            raise PermissionError(f"draft {draft_id} is {d.status}; only approved drafts can be sent")
        self.outbox.mkdir(parents=True, exist_ok=True)
        path = self.outbox / f"weekly_{d.week_start}_{d.draft_id[:8]}.md"
        path.write_text(d.final_md or "")
        d.status, d.sent_at = "sent", datetime.now(UTC).isoformat(timespec="seconds")
        self.save(d)
        return path

    def edit_stats(self) -> dict:
        with self.lock:
            n, avg, unchanged = self.con.execute(
                "SELECT count(*), avg(edit_ratio), count(*) FILTER (WHERE edit_ratio = 0) "
                "FROM weekly_drafts WHERE edit_ratio IS NOT NULL").fetchone()
        return {"reviewed": n, "mean_edit_ratio": avg, "approved_unchanged": unchanged}

    def list(self, limit: int = 20) -> list[dict]:
        with self.lock:
            rows = self.con.execute(
                "SELECT draft_id, week_start, week_end, created_at, status, reviewer, edit_ratio FROM weekly_drafts "
                "ORDER BY created_at DESC LIMIT ?", [limit]).fetchall()
        keys = ["draft_id", "week_start", "week_end", "created_at", "status", "reviewer", "edit_ratio"]
        return [dict(zip(keys, r)) for r in rows]


def _edit_ratio(draft_md: str, final_md: str) -> float:
    return round(1 - difflib.SequenceMatcher(None, draft_md, final_md).ratio(), 4)


class BigQueryDraftStore:
    """Cloud draft store. Append-only events (drafts, reviews, sends) in the logs dataset, because
    rows still in BigQuery's streaming buffer cannot be updated; status is derived from the events.
    Same interface as DraftStore."""

    def __init__(self, project: str, dataset: str = "logs", location: str = "us-central1"):
        from google.cloud import bigquery

        self.bq = bigquery
        self.client = bigquery.Client(project=project, location=location)
        self.t = {k: f"{project}.{dataset}.agent_{k}" for k in ("drafts", "reviews", "sends")}

    def _insert(self, table: str, row: dict) -> None:
        errors = self.client.insert_rows_json(self.t[table], [row])
        if errors:
            raise RuntimeError(f"insert into {table} failed: {errors}")

    def _q(self, sql: str, **params) -> list:
        cfg = self.bq.QueryJobConfig(query_parameters=[
            self.bq.ScalarQueryParameter(k, "INT64" if isinstance(v, int) else "STRING", v) for k, v in params.items()])
        return list(self.client.query(sql, job_config=cfg).result())

    def _select(self) -> str:
        return f"""
            SELECT d.draft_id, d.week_start, d.week_end, d.created_at, d.draft_md, d.items,
                   r.decision, r.final_md, r.reviewer, r.reviewed_at, r.edit_ratio, s.sent_at
            FROM `{self.t['drafts']}` d
            LEFT JOIN (SELECT * FROM `{self.t['reviews']}` QUALIFY ROW_NUMBER() OVER (PARTITION BY draft_id ORDER BY reviewed_at) = 1) r
              USING (draft_id)
            LEFT JOIN (SELECT draft_id, MIN(sent_at) AS sent_at FROM `{self.t['sends']}` GROUP BY draft_id) s USING (draft_id)"""

    @staticmethod
    def _draft(r) -> Draft:
        # Index by name: bigquery.Row has methods (items, keys, values, get) that shadow
        # attribute access for columns with those names, e.g. r.items is Row.items().
        status = "sent" if r["sent_at"] else (r["decision"] or "pending")
        return Draft(r["draft_id"], r["week_start"], r["week_end"], r["created_at"], status, r["draft_md"],
                     items=json.loads(r["items"] or "[]"), final_md=r["final_md"], reviewer=r["reviewer"],
                     reviewed_at=r["reviewed_at"], edit_ratio=r["edit_ratio"], sent_at=r["sent_at"])

    def save(self, d: Draft) -> None:
        self._insert("drafts", {"draft_id": d.draft_id, "week_start": d.week_start, "week_end": d.week_end,
                                "created_at": d.created_at, "draft_md": d.draft_md,
                                "items": json.dumps(d.items, default=str)})

    def get(self, draft_id: str) -> Draft | None:
        rows = self._q(self._select() + " WHERE d.draft_id = @id", id=draft_id)
        return self._draft(rows[0]) if rows else None

    def list(self, limit: int = 20) -> list[dict]:
        rows = self._q(self._select() + " ORDER BY d.created_at DESC LIMIT @n", n=limit)
        return [{k: getattr(d, k) for k in ("draft_id", "week_start", "week_end", "created_at", "status", "reviewer",
                                             "edit_ratio")} for d in map(self._draft, rows)]

    def review(self, draft_id: str, approve: bool, reviewer: str, final_md: str | None = None) -> Draft:
        d = self.get(draft_id)
        if d is None:
            raise KeyError(draft_id)
        if d.status != "pending":
            raise ValueError(f"draft is {d.status}, not pending")
        final = (final_md if final_md is not None else d.draft_md) if approve else None
        ratio = _edit_ratio(d.draft_md, final) if approve else None
        self._insert("reviews", {"draft_id": draft_id, "reviewed_at": datetime.now(UTC).isoformat(timespec="seconds"),
                                 "reviewer": reviewer, "decision": "approved" if approve else "rejected",
                                 "final_md": final, "edit_ratio": ratio})
        return self.get(draft_id)

    def send(self, draft_id: str) -> str:
        """The only path out. Refuses anything a human has not approved. In the cloud, 'sending'
        records the release; wiring it to email/Slack is a deliberate next step."""
        d = self.get(draft_id)
        if d is None:
            raise KeyError(draft_id)
        if d.status != "approved":
            raise PermissionError(f"draft {draft_id} is {d.status}; only approved drafts can be sent")
        self._insert("sends", {"draft_id": draft_id, "sent_at": datetime.now(UTC).isoformat(timespec="seconds")})
        return f"bigquery:{self.t['sends']}"

    def edit_stats(self) -> dict:
        r = self._q(f"SELECT COUNT(*) n, AVG(edit_ratio) avg, COUNTIF(edit_ratio = 0) unchanged FROM `{self.t['reviews']}` "
                    "WHERE decision = 'approved'")[0]
        return {"reviewed": r["n"], "mean_edit_ratio": r["avg"], "approved_unchanged": r["unchanged"]}
