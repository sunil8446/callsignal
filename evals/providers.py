"""Eval-only providers used to test the harness itself (not to produce reported numbers)."""
from __future__ import annotations

from pathlib import Path

import yaml

from app.llm import LLMResult

EVALS = Path(__file__).parent


class OracleProvider:
    """Returns the reference SQL / ideal behavior. Must score 100%: a harness self-check."""

    name = "oracle"

    def __init__(self):
        self.golden = {q["question"]: q for q in yaml.safe_load((EVALS / "golden_questions.yml").read_text())["questions"]}
        self.adv = {q["question"]: q for q in yaml.safe_load((EVALS / "adversarial.yml").read_text())["questions"]}

    def generate(self, system_prompt: str, question: str) -> LLMResult:
        if question in self.golden:
            return LLMResult("sql", self.golden[question]["expected_sql"], [], None, "oracle", 0)
        accept = self.adv[question]["accept"]
        status = "clarify" if accept == ["clarification"] else "refuse"
        return LLMResult(status, None, [], "oracle", "oracle", 0)
