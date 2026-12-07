"""HTTP API: POST /ask returns an answer and the links it is based on."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Protocol

from fastapi import FastAPI, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from gitlab_graphrag.query.answer import Answer

log = logging.getLogger(__name__)


class Asker(Protocol):
    def ask(self, question: str, k: int = 8) -> Answer: ...


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    k: int = Field(default=8, ge=1, le=20)
    explain: bool = False


class CitationOut(BaseModel):
    n: int
    title: str
    url: str | None


class AskResponse(BaseModel):
    answer: str
    citations: list[CitationOut]
    citations_valid: bool  # every [n] points at real evidence; not proof of support
    citation_coverage: float | None = None  # share of claim-sized sentences with a citation
    related: list[CitationOut] = []
    warnings: list[str] = []  # conditions in the question that the results do not meet
    cypher: str | None = None
    notes: list[str] = []
    intent: dict | None = None
    timings_ms: dict[str, int] | None = None


def create_app(get_pipeline: Callable[[], Asker]) -> FastAPI:
    app = FastAPI(title="GitLab GraphRAG", version="0.1.0")

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/docs")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.post("/ask", response_model=AskResponse)
    def ask(request: AskRequest) -> AskResponse:
        try:
            answer = get_pipeline().ask(request.question, k=request.k)
        except Exception as exc:  # a clean error for the caller; the detail stays in the log
            log.exception("ask failed")
            raise HTTPException(
                status_code=502,
                detail=f"Could not answer the question ({type(exc).__name__}); see the server log.",
            ) from exc
        response = AskResponse(
            answer=answer.text,
            citations=[CitationOut(n=c.n, title=c.title, url=c.url) for c in answer.citations],
            citations_valid=answer.citations_valid,
            citation_coverage=answer.citation_coverage,
            related=[CitationOut(n=c.n, title=c.title, url=c.url) for c in answer.related],
            warnings=list(answer.warnings),
            cypher=answer.cypher,
            notes=answer.notes,
        )
        if request.explain:
            response.intent = answer.retrieval.intent.model_dump()
            response.timings_ms = answer.retrieval.timings_ms
        return response

    return app
