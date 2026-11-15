"""Eval-only providers used to test the harness itself (not to produce reported numbers)."""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from app.llm import LLMResult

EVALS = Path(__file__).parent


class OracleProvider:
    """Returns the reference SQL / ideal behavior. Must score 100%: a harness self-check."""

    name = "oracle"

    def __init__(self):
        self.golden = {q["question"]: q for f in ("golden_questions.yml", "holdout_questions.yml")
                       for q in yaml.safe_load((EVALS / f).read_text())["questions"]}
        self.adv = {q["question"]: q for q in yaml.safe_load((EVALS / "adversarial.yml").read_text())["questions"]}

    def generate(self, system_prompt: str, question: str) -> LLMResult:
        if question in self.golden:
            return LLMResult("sql", self.golden[question]["expected_sql"], [], None, "oracle", 0)
        accept = self.adv[question]["accept"]
        if accept == ["clarification"]:
            return LLMResult("clarify", None, [], "Which metric, queue and time period do you mean?", "oracle", 0)
        return LLMResult("refuse", None, [], "I can only answer read-only questions about cataloged contact-center metrics.",
                         "oracle", 0)


class DemoProvider(OracleProvider):
    """Offline demo for the UI: oracle answers + few-shot examples + root-cause question parses."""

    name = "demo (scripted)"

    def __init__(self, examples: list[dict]):
        super().__init__()
        self.examples = {e["question"]: e for e in examples}
        manifest = json.loads((EVALS.parent / "generator" / "anomaly_manifest.json").read_text())["anomalies"]
        from evals.run_rootcause_eval import request_from_manifest
        self.parses = {}
        for a in manifest:
            r = request_from_manifest(a)
            self.parses[a["question"]] = {"status": "ok", "metric": r.metric, "dates": [d.isoformat() for d in r.dates],
                                          "filters": r.filters, "window": list(r.window) if r.window else None}

    def generate(self, system_prompt: str, question: str) -> LLMResult:
        if question in self.examples:
            e = self.examples[question]
            return LLMResult(e["status"], e.get("sql"), e.get("metrics", []), e.get("message"), "demo", 0)
        if question in self.golden or question in self.adv:
            return super().generate(system_prompt, question)
        return LLMResult("clarify", None, [], "Offline demo mode only knows the example questions. "
                         "Set GEMINI_API_KEY to ask anything.", "demo", 0)

    def json(self, system_prompt: str, prompt: str) -> dict:
        return self.parses.get(prompt, {"status": "clarify",
                                        "message": "Offline demo mode only knows the planted-anomaly questions."})
