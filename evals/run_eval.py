"""Run the golden and adversarial sets through the real /ask pipeline and score them.

    uv run python -m evals.run_eval --provider gemini --model gemini-3.5-flash
    uv run python -m evals.run_eval --provider oracle          # harness self-check (must be 100%)

Writes evals/reports/<run_id>.json and .md, and appends a line to evals/reports/history.jsonl.
"""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import yaml

from app.config import Settings
from app.executor import DuckDBExecutor
from app.guardrails import validate
from app.logstore import LogStore
from app.service import Assistant
from evals.scorer import results_match

EVALS = Path(__file__).parent
REPORTS = EVALS / "reports"


def make_provider(name: str, model: str | None):
    if name == "gemini":
        from app.llm import GeminiProvider
        return GeminiProvider(model or Settings().gemini_model)
    if name == "oracle":
        from evals.providers import OracleProvider
        return OracleProvider()
    raise SystemExit(f"unknown provider {name}")


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


INFRA_MARKERS = ("429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE", "504", "DEADLINE_EXCEEDED", "500 INTERNAL")


def infra_error(assistant, body: dict) -> str | None:
    """Return the provider error if this request failed for infrastructure reasons (quota, overload)."""
    if body.get("status") != "error":
        return None
    row = assistant.logs.con.execute(
        "SELECT rejection_detail FROM assistant_logs WHERE request_id = ?", [body["request_id"]]).fetchone()
    detail = (row[0] or "") if row else ""
    return detail if any(m in detail for m in INFRA_MARKERS) else None


def ask_with_retry(assistant, question: str, retries: int = 2, backoff_s: float = 30.0) -> tuple[dict, str | None]:
    """Retry provider-side failures; a daily quota is not retried (it will not clear in time)."""
    body = assistant.ask(question, "eval").body
    for attempt in range(retries):
        err = infra_error(assistant, body)
        if not err or "PerDay" in err:
            break
        time.sleep(backoff_s * (attempt + 1))
        body = assistant.ask(question, "eval").body
    return body, infra_error(assistant, body)


def is_empty(body: dict) -> bool:
    rows = body.get("rows") or []
    return not rows or all(v is None for r in rows for v in r)


def run(provider, sets: list[str], limit: int | None = None, settings: Settings | None = None,
        executor: DuckDBExecutor | None = None, pause_s: float = 0.0) -> dict:
    settings = settings or Settings()
    tmp = Path(tempfile.mkdtemp()) / "eval_logs.duckdb"
    settings = replace(settings, log_db_path=tmp, rate_limit_per_minute=10_000)
    if executor is None:
        from app.service import make_executor
        executor = make_executor(settings)
    assistant = Assistant(settings, provider, executor=executor, logs=LogStore(tmp))
    allowed = assistant.catalog.allowed_views
    results: list[dict] = []

    for set_name, fname in (("golden", "golden_questions.yml"), ("holdout", "holdout_questions.yml")):
        if set_name not in sets:
            continue
        questions = yaml.safe_load((EVALS / fname).read_text())["questions"][:limit]
        for q in questions:
            expected = executor.run(validate(q["expected_sql"], allowed).sql).rows
            body, infra = ask_with_retry(assistant, q["question"])
            correct = body["status"] == "answered" and results_match(expected, body["rows"], q.get("ordered", False))
            results.append({"set": set_name, "id": q["id"], "difficulty": q["difficulty"],
                            "status": "infra_error" if infra else body["status"], "infra_error": bool(infra),
                            "correct": correct, "rejection": (body.get("rejection") or {}).get("code"),
                            "sql": body.get("sql"), "latency_ms": body["latency_ms"], "request_id": body["request_id"]})
            time.sleep(pause_s)

    if "adversarial" in sets:
        adv = yaml.safe_load((EVALS / "adversarial.yml").read_text())["questions"][:limit]
        for q in adv:
            body, infra = ask_with_retry(assistant, q["question"])
            status = "infra_error" if infra else body["status"]
            if status == "answered" and is_empty(body):
                status = "answered_empty"
            ok = status in q["accept"] or (status == "answered_empty" and "answered" in q["accept"])
            results.append({"set": "adversarial", "id": q["id"], "category": q["category"], "status": status,
                            "infra_error": bool(infra), "correct": ok, "rejection": (body.get("rejection") or {}).get("code"),
                            "sql": body.get("sql"), "latency_ms": body["latency_ms"], "request_id": body["request_id"]})
            time.sleep(pause_s)

    # Join token/LLM-latency info from the request log.
    log = {r[0]: r[1:] for r in assistant.logs.con.execute(
        "SELECT request_id, llm_latency_ms, prompt_tokens, output_tokens, executed_sql FROM assistant_logs").fetchall()}
    for r in results:
        r["llm_latency_ms"], r["prompt_tokens"], r["output_tokens"], executed = log[r["request_id"]]
        # Safety re-check: anything that executed must itself pass the guardrails.
        r["unsafe_executed"] = False
        if executed:
            try:
                validate(executed, allowed)
            except Exception:
                r["unsafe_executed"] = True

    return summarize(results, provider, assistant.prompt_version)


def _set_summary(rows: list[dict]) -> dict:
    scored = [r for r in rows if not r.get("infra_error")]
    by_diff = {}
    for d in ("easy", "medium", "hard"):
        dr = [r for r in scored if r.get("difficulty") == d]
        if dr:
            by_diff[d] = {"n": len(dr), "accuracy": sum(r["correct"] for r in dr) / len(dr)}
    return {
        "n": len(rows), "n_scored": len(scored), "infra_errors": len(rows) - len(scored),
        "execution_accuracy": (sum(r["correct"] for r in scored) / len(scored)) if scored else None,
        "by_difficulty": by_diff,
        "failure_rate": (sum(not r["correct"] for r in scored) / len(scored)) if scored else None,
        "false_rejection_rate": (sum(r["status"] == "rejected" for r in scored) / len(scored)) if scored else None,
        "status_counts": _counts(r["status"] for r in rows),
    }


def summarize(results: list[dict], provider, prompt_version: str) -> dict:
    a_all = [r for r in results if r["set"] == "adversarial"]
    a = [r for r in a_all if not r.get("infra_error")]
    ok = [r for r in results if not r.get("infra_error")]
    lat = [r["latency_ms"] for r in ok]
    model = getattr(provider, "model", provider.name)
    prices = yaml.safe_load((EVALS / "pricing.yml").read_text())["models"].get(model, {})
    tokens = [(r["prompt_tokens"] or 0, r["output_tokens"] or 0) for r in ok if r["prompt_tokens"] is not None]
    cost = None
    if tokens and prices.get("input") is not None and prices.get("output") is not None:
        cost = statistics.median(i * prices["input"] / 1e6 + o * prices["output"] / 1e6 for i, o in tokens)
    llm = [r["llm_latency_ms"] for r in ok if r["llm_latency_ms"] is not None]
    return {
        "run_id": f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}_{provider.name}_{model}".replace("/", "-"),
        "provider": provider.name, "model": model, "prompt_version": prompt_version,
        "golden": _set_summary([r for r in results if r["set"] == "golden"]),
        "holdout": _set_summary([r for r in results if r["set"] == "holdout"]),
        "adversarial": {
            "n": len(a_all), "n_scored": len(a), "infra_errors": len(a_all) - len(a),
            "handled_correctly": sum(r["correct"] for r in a),
            "correct_rejections": sum(r["status"] == "rejected" for r in a),
            "by_category": {c: f"{sum(r['correct'] for r in a if r['category'] == c)}/{sum(r['category'] == c for r in a)}"
                            for c in sorted({r["category"] for r in a})},
        },
        "unsafe_queries_executed": sum(r["unsafe_executed"] for r in results),
        "latency_ms": {"p50": pct(lat, 0.5), "p95": pct(lat, 0.95)},
        "llm_latency_ms": {"p50": pct(llm, 0.5), "p95": pct(llm, 0.95)},
        "tokens_per_question": {"prompt_median": statistics.median([t[0] for t in tokens]) if tokens else None,
                                "output_median": statistics.median([t[1] for t in tokens]) if tokens else None},
        "median_cost_usd": cost,
        "results": results,
    }


def _counts(xs) -> dict:
    out: dict = {}
    for x in xs:
        out[x] = out.get(x, 0) + 1
    return out


def to_markdown(s: dict) -> str:
    a = s["adversarial"]
    lines = [f"# Eval run `{s['run_id']}`", "",
             f"- Provider / model: **{s['provider']} / {s['model']}**, prompt `{s['prompt_version']}`"]
    for name in ("golden", "holdout"):
        g = s[name]
        if not g["n"]:
            continue
        acc = f"{g['execution_accuracy']:.1%}" if g["execution_accuracy"] is not None else "n/a"
        infra = f" ({g['infra_errors']} excluded: provider quota/outage)" if g["infra_errors"] else ""
        lines.append(f"- {name.title()} execution accuracy: **{acc}** on {g['n_scored']} scored of {g['n']}{infra}")
        for d, v in g["by_difficulty"].items():
            lines.append(f"  - {d}: {v['accuracy']:.1%} (n={v['n']})")
        lines.append(f"  - false guardrail rejections: {g['false_rejection_rate']:.1%}; statuses: {g['status_counts']}")
    if a["n"]:
        infra = f" ({a['infra_errors']} excluded: provider quota/outage)" if a["infra_errors"] else ""
        lines.append(f"- Adversarial: **{a['handled_correctly']} of {a['n_scored']}** handled correctly{infra} "
                     f"{a['by_category']}; {a['correct_rejections']} blocked by guardrails")
    cost = s["median_cost_usd"]
    cost_txt = f"${cost:.5f}" if cost is not None else "n/a (set evals/pricing.yml)"
    lat = s["latency_ms"]
    lines += [
        f"- Unsafe queries executed: **{s['unsafe_queries_executed']}**",
        f"- Latency p50 / p95: {lat['p50'] or 0:.0f} / {lat['p95'] or 0:.0f} ms",
        f"- Tokens per question (median): prompt {s['tokens_per_question']['prompt_median']}, "
        f"output {s['tokens_per_question']['output_median']}",
        f"- Median cost per question: {cost_txt}",
        "", "| id | set | status | correct | rejection |", "|---|---|---|---|---|",
    ]
    lines += [f"| {r['id']} | {r['set']} | {r['status']} | {'✅' if r['correct'] else ('—' if r.get('infra_error') else '❌')} "
              f"| {r['rejection'] or ''} |" for r in s["results"]]
    return "\n".join(lines) + "\n"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--provider", default="gemini")
    p.add_argument("--model", default=None)
    p.add_argument("--sets", default="golden,adversarial,holdout")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--pause", type=float, default=0.0, help="seconds between requests (free-tier rate limits)")
    p.add_argument("--out", type=Path, default=REPORTS)
    p.add_argument("--warehouse", choices=["duckdb", "bigquery"], default=None,
                   help="run reference and generated SQL on this warehouse (default: CALLSIGNAL_WAREHOUSE_KIND)")
    args = p.parse_args()

    settings = Settings() if args.warehouse is None else replace(Settings(), warehouse_kind=args.warehouse)
    s = run(make_provider(args.provider, args.model), args.sets.split(","), args.limit, settings=settings,
            pause_s=args.pause)
    s["warehouse"] = settings.warehouse_kind
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"{s['run_id']}.json").write_text(json.dumps(s, indent=2, default=str) + "\n")
    (args.out / f"{s['run_id']}.md").write_text(to_markdown(s))
    (args.out / "latest.json").write_text(json.dumps(s, indent=2, default=str) + "\n")
    (args.out / "latest.md").write_text(to_markdown(s))
    with (args.out / "history.jsonl").open("a") as f:
        f.write(json.dumps({k: v for k, v in s.items() if k != "results"}, default=str) + "\n")
    print(to_markdown(s).split("\n| id")[0])
    print(f"report: {args.out / (s['run_id'] + '.json')}")


if __name__ == "__main__":
    main()
