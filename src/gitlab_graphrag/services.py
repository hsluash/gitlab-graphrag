"""Wire the query-time components together (used by the CLI and the API)."""

from __future__ import annotations

from typing import Any

from gitlab_graphrag.config import Settings
from gitlab_graphrag.graph.embed import FastEmbedder
from gitlab_graphrag.graph.loader import connect_driver
from gitlab_graphrag.graph.reader import GraphReader
from gitlab_graphrag.llm import make_llm
from gitlab_graphrag.query.answer import AnswerPipeline
from gitlab_graphrag.query.pipeline import RetrievalPipeline
from gitlab_graphrag.query.rerank import CrossEncoderReranker, NoopReranker
from gitlab_graphrag.query.structural import StructuralQuery


def build_answer_pipeline(
    settings: Settings, rerank: bool | None = None
) -> tuple[Any, AnswerPipeline]:
    """Returns (driver, pipeline). The caller owns the driver and must close it."""
    use_rerank = settings.rerank_enabled if rerank is None else rerank
    llm = make_llm(settings)
    driver = connect_driver(settings)
    reader = GraphReader(driver, settings.neo4j_database)
    retrieval = RetrievalPipeline(
        reader,
        FastEmbedder(settings.embedding_model, settings.embedding_dim),
        llm,
        CrossEncoderReranker(settings.rerank_model) if use_rerank else NoopReranker(),
    )
    return driver, AnswerPipeline(retrieval, llm, StructuralQuery(llm, reader))
