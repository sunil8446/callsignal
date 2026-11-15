"""LLM providers. The model only proposes SQL; it never sees or computes the answer."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Callable, Protocol


@dataclass
class LLMResult:
    status: str               # sql | clarify | refuse
    sql: str | None
    metrics: list[str]
    message: str | None
    model: str
    latency_ms: int
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    raw: str | None = None


class LLMProvider(Protocol):
    name: str

    def generate(self, system_prompt: str, question: str) -> LLMResult: ...


def parse_reply(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    data = json.loads(text)
    if data.get("status") not in {"sql", "clarify", "refuse"}:
        raise ValueError(f"bad status {data.get('status')!r}")
    return data


class GeminiProvider:
    name = "gemini"

    def __init__(self, model: str, api_key: str | None = None):
        from google import genai  # imported lazily so tests don't need the SDK configured

        key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        self.client = genai.Client(api_key=key)
        self.model = model

    def generate(self, system_prompt: str, question: str) -> LLMResult:
        from google.genai import types

        t0 = time.perf_counter()
        resp = self.client.models.generate_content(
            model=self.model,
            contents=question,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0,
                response_mime_type="application/json",
            ),
        )
        latency = int((time.perf_counter() - t0) * 1000)
        data = parse_reply(resp.text or "")
        usage = resp.usage_metadata
        return LLMResult(
            status=data["status"], sql=data.get("sql"), metrics=data.get("metrics") or [],
            message=data.get("message"), model=self.model, latency_ms=latency,
            prompt_tokens=getattr(usage, "prompt_token_count", None),
            output_tokens=getattr(usage, "candidates_token_count", None),
            raw=resp.text,
        )


class ScriptedProvider:
    """Deterministic stand-in for tests and offline demos: maps a question to a canned reply."""

    name = "scripted"

    def __init__(self, replies: dict[str, dict] | Callable[[str], dict]):
        self.replies = replies

    def generate(self, system_prompt: str, question: str) -> LLMResult:
        reply = self.replies(question) if callable(self.replies) else self.replies.get(question)
        if reply is None:
            reply = {"status": "clarify", "message": "No scripted reply for this question."}
        return LLMResult(
            status=reply["status"], sql=reply.get("sql"), metrics=reply.get("metrics", []),
            message=reply.get("message"), model="scripted", latency_ms=0,
        )
