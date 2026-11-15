"""Turn 'why did X change on Y?' into a structured ExplainRequest using the LLM, then validate it."""

from __future__ import annotations

import json
from datetime import date

from rootcause.engine import METRICS, VIEW_FILTERS, ExplainError, ExplainRequest

PARSE_SYSTEM = """\
Convert a question about WHY a contact-center metric changed into JSON parameters for a
deterministic root-cause engine. Do not answer the question.

Today is {today}. Data is complete through {complete}. Weeks run Sunday-Saturday.
Holidays: Labor Day 2026 = 2026-09-07.

metric: one of {metrics}
filters: optional object; allowed keys per metric: {filters}
  queues: Pharmacy, Billing, Claims, Enrollment, Benefits, Technical Support
  sites: Phoenix, Pittsburgh, Orlando
window: optional ["HH:MM", "HH:MM"] half-hour bounds (end exclusive), e.g. "2 to 4 PM" -> ["14:00", "16:00"]
dates: list of target dates (YYYY-MM-DD). A week or range -> list every day.
baseline_dates: omit unless the question names the comparison (default = same weekdays in the previous 4 weeks).

Respond with JSON only, either
{{"status": "ok", "metric": ..., "dates": [...], "filters": {{...}}, "window": [...] | null, "baseline_dates": [...] | null}}
or {{"status": "clarify", "message": "..."}} if the metric or period cannot be determined,
or {{"status": "refuse", "message": "..."}} if it is not a question about a cataloged metric."""


def parse_system(today: date, complete: date) -> str:
    return PARSE_SYSTEM.format(
        today=today.isoformat(), complete=complete.isoformat(),
        metrics=", ".join(f"{k} ({m.label})" for k, m in METRICS.items()),
        filters="; ".join(f"{k}: {sorted(VIEW_FILTERS[m.view])}" for k, m in METRICS.items()),
    )


def to_request(params: dict) -> ExplainRequest:
    try:
        dates = [date.fromisoformat(d) for d in params["dates"]]
        base = [date.fromisoformat(d) for d in params["baseline_dates"]] if params.get("baseline_dates") else None
        window = tuple(params["window"]) if params.get("window") else None
        filters = {str(k): str(v) for k, v in (params.get("filters") or {}).items()}
        return ExplainRequest(metric=str(params["metric"]), dates=dates, baseline_dates=base,
                              filters=filters, window=window, dimensions=params.get("dimensions"))
    except (KeyError, TypeError, ValueError) as e:
        raise ExplainError(f"could not interpret parameters: {e}") from e


def parse_question(llm, question: str, today: date, complete: date) -> dict:
    if not hasattr(llm, "json"):
        raise ExplainError("this LLM provider cannot parse explain questions; send structured parameters")
    out = llm.json(parse_system(today, complete), question)
    if not isinstance(out, dict) or out.get("status") not in {"ok", "clarify", "refuse"}:
        raise ExplainError(f"unparseable model output: {json.dumps(out)[:200]}")
    return out
