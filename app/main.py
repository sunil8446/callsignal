"""FastAPI entrypoint.  uv run uvicorn app.main:app --reload"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Query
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


class WeeklyBody(BaseModel):
    week_start: str = Field(description="Sunday, YYYY-MM-DD")


class ReviewBody(BaseModel):
    reviewer: str = Field(min_length=1, max_length=128)
    final_md: str | None = Field(default=None, max_length=50_000)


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

    # ---------------------------------------------------------------- weekly agent (human in the loop)
    def drafts():
        a: Assistant = state["assistant"]
        if "drafts" not in state:
            from agent.weekly import BigQueryDraftStore, DraftStore, WeeklyAgent

            st = a.settings
            state["agent"] = WeeklyAgent(a.executor, a.catalog.allowed_views, a.llm)
            state["drafts"] = (BigQueryDraftStore(st.gcp_project, st.logs_dataset, st.bq_location)
                               if st.warehouse_kind == "bigquery" else DraftStore(st.agent_db_path, st.outbox_path))
        return state["agent"], state["drafts"]

    @app.post("/agent/weekly")
    def weekly_draft(req: WeeklyBody):
        from datetime import date

        agent, store = drafts()
        try:
            d = agent.draft(date.fromisoformat(req.week_start), state["assistant"].dates()[1])
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        store.save(d)
        return {"draft_id": d.draft_id, "status": d.status, "items": len(d.items), "draft_md": d.draft_md}

    @app.get("/agent/drafts")
    def list_drafts():
        store = drafts()[1]
        return {"drafts": store.list(), "edit_stats": store.edit_stats()}

    @app.get("/agent/drafts/{draft_id}")
    def get_draft(draft_id: str):
        d = drafts()[1].get(draft_id)
        if d is None:
            raise HTTPException(404, "unknown draft")
        return d

    @app.post("/agent/drafts/{draft_id}/{action}")
    def review_draft(draft_id: str, action: Literal["approve", "reject", "send"], req: ReviewBody | None = None):
        store = drafts()[1]
        try:
            if action == "send":
                return {"sent_to": str(store.send(draft_id))}
            if req is None:
                raise HTTPException(422, "reviewer is required")
            d = store.review(draft_id, action == "approve", req.reviewer, req.final_md)
            return {"draft_id": d.draft_id, "status": d.status, "edit_ratio": d.edit_ratio}
        except KeyError as e:
            raise HTTPException(404, "unknown draft") from e
        except PermissionError as e:
            raise HTTPException(409, str(e)) from e
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.get("/review", include_in_schema=False)
    def review_page():
        return FileResponse(Path(__file__).with_name("static") / "review.html")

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

    @app.get("/monitoring/dashboard")
    def monitoring_dashboard(days: int = Query(30, ge=1, le=365)):
        a: Assistant = state["assistant"]
        body = a.logs.dashboard(days)
        body["source"] = ("BigQuery logs" if a.settings.warehouse_kind == "bigquery" else "local DuckDB logs")
        return body

    @app.get("/dashboard", include_in_schema=False)
    def dashboard_page():
        return FileResponse(Path(__file__).with_name("static") / "dashboard.html")

    return app


app = create_app()
