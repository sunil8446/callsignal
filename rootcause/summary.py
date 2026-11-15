"""Turn an ExplainResult into prose.

The template summary is always available. An LLM may rephrase it, but its text is
accepted only if EVERY number in it appears in the computed result (in any of the
usual renderings). Otherwise the template is used and the rejection is recorded.
"""

from __future__ import annotations

import json
import re

from rootcause.engine import ExplainResult, change_text, fmt_value

NUM = re.compile(r"(?<![\w.])[-+]?\d[\d,]*(?:\.\d+)?")


def _span(r: ExplainResult) -> str:
    if len(r.dates) == 1:
        s = r.dates[0]
    else:
        s = f"{r.dates[0]} to {r.dates[-1]}"
    if r.window:
        s += f", {r.window[0]}–{r.window[1]}"
    return s


def template_summary(r: ExplainResult) -> str:
    scope = " ".join(f"{v}" for v in r.filters.values())
    direction = "rose" if r.change > 0 else "fell" if r.change < 0 else "was unchanged"
    pct = f" {change_text(r.baseline_value, r.target_value, r.change_pct, r.unit).lstrip('+−')}" if r.change else ""
    head = (f"{(scope + ' ') if scope else ''}{r.label} {direction}{pct} on {_span(r)} "
            f"({fmt_value(r.baseline_value, r.unit)} → {fmt_value(r.target_value, r.unit)}) "
            f"versus {len(r.baseline_dates)} baseline day(s).")
    parts = [head]
    seg = [f for f in r.findings if f.kind == "segment"]
    cal = [f for f in r.findings if f.kind == "calendar"]
    if cal:
        parts.append(cal[0].detail + ", which is not reflected in the comparison days.")
    if seg:
        parts.append("Largest driver: " + seg[0].detail + ".")
        others = [s for s in r.segments.get(seg[0].dimension, []) if s.value != seg[0].value]
        if seg[0].share_of_change is not None and seg[0].share_of_change >= 0.75 and others:
            parts.append(f"Other {seg[0].dimension} values changed little by comparison.")
    if any(f.kind == "broad" for f in r.findings):
        parts.append("The change is broad-based rather than concentrated in one segment.")
    return " ".join(parts)


def allowed_numbers(r: ExplainResult, extra_text: str = "") -> set[float]:
    vals: list[float] = []
    for v in (r.baseline_value, r.target_value, r.change, r.change_pct):
        if v is not None:
            vals.append(v)
    # Only the segments the model is shown (the findings), not every segment computed.
    shown = {(f.dimension, f.value) for f in r.findings if f.kind == "segment"}
    for segs in r.segments.values():
        for s in segs:
            if (s.dimension, s.value) in shown:
                vals += [x for x in (s.baseline_value, s.target_value, s.baseline_weight, s.target_weight,
                                     s.contribution, s.share_of_change) if x is not None]
    out: set[float] = set()
    for v in vals:
        for x in (v, abs(v), v * 100, abs(v) * 100):
            for nd in (0, 1, 2):
                out.add(round(x, nd))
    for d in r.dates + r.baseline_dates:
        y, m, dd = (int(p) for p in d.split("-"))
        out |= {y, m, dd}
    if r.window:
        for hhmm in r.window:
            h, mm = (int(p) for p in hhmm.split(":"))
            out |= {h, mm, h % 12 or 12}
    out.add(len(r.baseline_dates))
    for n in NUM.findall(extra_text):
        out.add(round(float(n.replace(",", "")), 2))
    return out


def ungrounded_numbers(text: str, r: ExplainResult, question: str = "") -> list[str]:
    allowed = allowed_numbers(r, question)
    bad = []
    for tok in NUM.findall(text):
        x = float(tok.replace(",", ""))
        if not any(abs(x - a) <= max(0.051, 1e-9) for a in allowed):  # allow rounding to 1 decimal
            bad.append(tok)
    return bad


SUMMARY_SYSTEM = """\
You write a 1-3 sentence explanation of a contact-center metric change for operations supervisors.
Use ONLY numbers that appear in the JSON you are given (you may round them). Do not compute new
numbers, do not speculate about causes beyond the findings, and do not mention SQL. Plain text only.
Write ratios as percentages with one decimal (90.5%, never 0.90 or 0.905) and changes in ratio metrics in
percentage points (e.g. "fell 4.8 pts"). Never state a share of the change above 100%: say the segment accounts for all of the change and that other
segments partly offset it. Each finding is a separate driver; do not add drivers that are not listed."""


def summary_payload(r: ExplainResult) -> str:
    d = {
        "metric": r.label, "unit": r.unit,
        "change_display": change_text(r.baseline_value, r.target_value, r.change_pct, r.unit), "scope": r.filters, "window": r.window, "dates": r.dates,
        "baseline_days": len(r.baseline_dates), "baseline_value": r.baseline_value,
        "target_value": r.target_value, "change_pct": r.change_pct,
        "findings": [{"kind": f.kind, "dimension": f.dimension, "value": f.value, "detail": f.detail,
                      "share_of_change": f.share_of_change, "effect": f.effect} for f in r.findings],
        "not_separate_drivers": r.suppressed,
        "draft": template_summary(r),
    }
    return json.dumps(d, default=str)


def summarize(r: ExplainResult, llm=None, question: str = "") -> tuple[str, str, list[str]]:
    """Returns (summary, source, ungrounded_numbers_if_llm_rejected)."""
    template = template_summary(r)
    if llm is None or not hasattr(llm, "text"):
        return template, "template", []
    try:
        text = llm.text(SUMMARY_SYSTEM, summary_payload(r)).strip()
    except Exception:
        return template, "template", []
    bad = ungrounded_numbers(text, r, question)
    if bad or not text:
        return template, "template", bad
    return text, "llm", []
