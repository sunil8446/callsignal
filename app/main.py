"""FastAPI entrypoint.  uv run uvicorn app.main:app --reload"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from app.config import Settings
from app.llm import GeminiProvider, LLMProvider
from app.prompt import load_examples
from app.service import Assistant


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


class FeedbackRequest(BaseModel):
    request_id: str
    rating: Literal["up", "down"]
    comment: str | None = Field(default=None, max_length=2000)


class ExplainBody(BaseModel):
    question: str | None = Field(default=None, max_length=1000)
    metric: str | None = None
    dates: list[str] | None = None
    baseline_dates: list[str] | None = None
    filters: dict[str, str] | None = None
    window: list[str] | None = Field(default=None, min_length=2, max_length=2)
    dimensions: list[str] | None = None


def make_llm(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "gemini":
        return GeminiProvider(settings.gemini_model)
    if settings.llm_provider == "scripted":
        # Offline demo, no API key: replays reference answers for the example, golden,
        # adversarial and planted-anomaly questions. Not a model; never used for reported numbers.
        from evals.providers import DemoProvider
        return DemoProvider(load_examples(settings.examples_path))
    raise RuntimeError(f"unknown CALLSIGNAL_LLM={settings.llm_provider}")


def create_app(assistant: Assistant | None = None) -> FastAPI:
    state: dict = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if assistant is None:
            settings = Settings()
            state["assistant"] = Assistant(settings, make_llm(settings))
        else:
            state["assistant"] = assistant
        yield

    app = FastAPI(title="CallSignal", version="0.1.0", lifespan=lifespan)

    @app.post("/ask")
    def ask(req: AskRequest, x_user_id: str = Header(default="anonymous", max_length=128)):
        res = state["assistant"].ask(req.question, x_user_id)
        return JSONResponse(res.body, status_code=res.http_status)

    @app.post("/feedback")
    def feedback(req: FeedbackRequest):
        if not state["assistant"].logs.set_feedback(req.request_id, req.rating, req.comment):
            raise HTTPException(404, "unknown request_id")
        return {"ok": True}

    @app.post("/explain")
    def explain(req: ExplainBody, x_user_id: str = Header(default="anonymous", max_length=128)):
        if req.metric is None and not req.question:
            raise HTTPException(422, "send either `question` or structured `metric` + `dates`")
        params = None if req.metric is None else req.model_dump(exclude={"question"}, exclude_none=True)
        res = state["assistant"].explain(params, req.question, x_user_id)
        return JSONResponse(res.body, status_code=res.http_status)

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(Path(__file__).with_name("static") / "index.html")

    @app.get("/health")
    def health():
        a: Assistant = state["assistant"]
        today, complete = a.dates()
        return {"status": "ok", "llm": a.llm.name, "prompt_version": a.prompt_version,
                "data_complete_through": complete.isoformat(), "today": today.isoformat(),
                "governed_views": sorted(a.catalog.allowed_views)}

    @app.get("/metrics")
    def metrics():
        return state["assistant"].logs.summary()

    return app


app = create_app()
