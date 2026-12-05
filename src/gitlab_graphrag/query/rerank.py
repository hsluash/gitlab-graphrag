"""Second-stage ranking with a cross-encoder.

Bi-encoder vectors and BM25 score the query and each chunk independently, which is fast but
coarse. A cross-encoder reads query and chunk together, so it orders the short list far better.
It is a config switch (RERANK_ENABLED) so the evaluation can measure its contribution.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

RERANK_TEXT_CHARS = 1500


class Reranker(Protocol):
    def rerank(self, query: str, documents: Sequence[str]) -> list[float]: ...


class NoopReranker:
    meaningful = False  # scores only preserve order; do not show them as relevance

    def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
        # Descending dummy scores preserve the incoming (RRF) order.
        return [float(len(documents) - i) for i in range(len(documents))]


class CrossEncoderReranker:
    def __init__(self, model_name: str) -> None:
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        self.model_name = model_name
        self._model = TextCrossEncoder(model_name=model_name)

    def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
        if not documents:
            return []
        return [float(s) for s in self._model.rerank(query, list(documents))]


def rerank_text(chunk: dict) -> str:
    return f"{chunk['path']} {chunk.get('name') or ''}\n{chunk['text']}"[:RERANK_TEXT_CHARS]
