"""HTTP API: POST /ask returns an answer and the links it is based on."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from gitlab_graphrag.query.answer import Answer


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
    grounded: bool
    related: list[CitationOut] = []
    cypher: str | None = None
    notes: list[str] = []
    intent: dict | None = None
    timings_ms: dict[str, int] | None = None


def create_app(get_pipeline: Callable[[], Asker]) -> FastAPI:
    app = FastAPI(title="GitLab GraphRAG", version="0.1.0")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.post("/ask", response_model=AskResponse)
    def ask(request: AskRequest) -> AskResponse:
        try:
            answer = get_pipeline().ask(request.question, k=request.k)
        except Exception as exc:  # surface a clean error, never a stack trace
            raise HTTPException(status_code=502, detail=f"{type(exc).__name__}: {exc}") from exc
        response = AskResponse(
            answer=answer.text,
            citations=[CitationOut(n=c.n, title=c.title, url=c.url) for c in answer.citations],
            grounded=answer.grounded,
            related=[CitationOut(n=c.n, title=c.title, url=c.url) for c in answer.related],
            cypher=answer.cypher,
            notes=answer.notes,
        )
        if request.explain:
            response.intent = answer.retrieval.intent.model_dump()
            response.timings_ms = answer.retrieval.timings_ms
        return response

    return app
