"""Local embeddings. fastembed runs ONNX models on CPU, so no PyTorch and no API quota."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol

EMBED_TEXT_CHARS = 2000


class Embedder(Protocol):
    dim: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def embedding_text(path: str, name: str, text: str) -> str:
    """What gets embedded: location and name give the vector context the bare code lacks."""
    return f"{path} - {name}\n{text}"[:EMBED_TEXT_CHARS]


class FastEmbedder:
    def __init__(self, model_name: str, dim: int) -> None:
        from fastembed import TextEmbedding  # imported lazily: it is heavy and optional in tests

        self.model_name = model_name
        self.dim = dim
        self._model = TextEmbedding(model_name=model_name)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [v.tolist() for v in self._model.embed(list(texts), batch_size=32)]

    def embed_query(self, text: str) -> list[float]:
        # bge models are trained with an instruction prefix on queries; fastembed applies it.
        return next(iter(self._model.query_embed(text))).tolist()


def embed_in_batches(
    embedder: Embedder,
    texts: Sequence[str],
    batch_size: int = 128,
    progress: Callable[[int, int], None] | None = None,
) -> list[list[float]]:
    out: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        out.extend(embedder.embed(texts[start : start + batch_size]))
        if progress:
            progress(len(out), len(texts))
    return out
