"""Hybrid retrieval: BM25 (fulltext index) + vector similarity, fused with Reciprocal Rank Fusion.

RRF uses ranks, not scores, so BM25 and cosine scores need no calibration against each other.
When the Cypher filter produced a candidate set, vector search is exact over that set (a scan
of a few thousand vectors is cheap and cannot miss in-scope hits the way an ANN query filtered
afterwards can). BM25 cannot be restricted inside the index, so it over-fetches and filters.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace

from gitlab_graphrag.graph.embed import Embedder
from gitlab_graphrag.graph.reader import GraphReader
from gitlab_graphrag.graph.schema import FULLTEXT_INDEX, VECTOR_INDEX

RRF_K = 60
_LUCENE_SPECIAL = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')
_OPERATORS = {"AND", "OR", "NOT"}

CHUNK_FIELDS = (
    "c {.key, .project, .path, .kind, .name, .start_line, .end_line, .text, .url, .language, "
    ".symbol, .job, .commit_sha}"
)


def escape_lucene(query: str) -> str:
    """Make free text safe for the fulltext index: escape syntax characters, drop operators."""
    words = [w for w in query.split() if w not in _OPERATORS]
    return " ".join(_LUCENE_SPECIAL.sub(r"\\\1", w) for w in words)


@dataclass
class Candidate:
    key: str
    rrf: float = 0.0
    bm25_rank: int | None = None
    bm25_score: float | None = None
    vector_rank: int | None = None
    vector_score: float | None = None


def rrf_fuse(
    bm25: Sequence[tuple[str, float]], vector: Sequence[tuple[str, float]], k: int = RRF_K
) -> list[Candidate]:
    found: dict[str, Candidate] = {}
    for rank, (key, score) in enumerate(bm25, start=1):
        cand = found.setdefault(key, Candidate(key))
        cand.bm25_rank, cand.bm25_score = rank, score
        cand.rrf += 1.0 / (k + rank)
    for rank, (key, score) in enumerate(vector, start=1):
        cand = found.setdefault(key, Candidate(key))
        cand.vector_rank, cand.vector_score = rank, score
        cand.rrf += 1.0 / (k + rank)
    return sorted(found.values(), key=lambda c: (-c.rrf, c.key))


def fuse_rankings(
    rankings: Sequence[Sequence[Candidate]],
    k: int = RRF_K,
    weights: Sequence[float] | None = None,
) -> list[Candidate]:
    """Weighted RRF over whole candidate lists, e.g. a narrow-scope and a broad-scope ranking."""
    found: dict[str, Candidate] = {}
    for ranking, weight in zip(rankings, weights or [1.0] * len(rankings), strict=True):
        for rank, cand in enumerate(ranking, start=1):
            merged = found.setdefault(cand.key, replace(cand, rrf=0.0))
            merged.rrf += weight / (k + rank)
    return sorted(found.values(), key=lambda c: (-c.rrf, c.key))


class HybridSearch:
    def __init__(
        self,
        reader: GraphReader,
        embedder: Embedder,
        over_fetch: int = 300,
        max_fetch: int = 2400,
    ) -> None:
        self.reader, self.embedder = reader, embedder
        self.over_fetch, self.max_fetch = over_fetch, max_fetch

    def bm25(self, query: str, allowed: list[str] | None, limit: int) -> list[tuple[str, float]]:
        text = escape_lucene(query)
        if not text:
            return []
        # The index cannot be restricted to a scope, so ask for the top `fetch` overall and
        # filter. If a scope leaves too few, widen the fetch (doubling) up to a cap.
        fetch = self.over_fetch
        while True:
            rows = self.reader.run(
                "CALL db.index.fulltext.queryNodes($index, $q, {limit: $fetch}) "
                "YIELD node, score WHERE $allowed IS NULL OR node.key IN $allowed "
                "RETURN node.key AS key, score ORDER BY score DESC LIMIT $limit",
                index=FULLTEXT_INDEX,
                q=text,
                fetch=fetch,
                allowed=allowed,
                limit=limit,
            )
            if allowed is None or len(rows) >= limit or fetch >= self.max_fetch:
                break
            fetch = min(fetch * 2, self.max_fetch)
        return [(r["key"], r["score"]) for r in rows]

    def vector(self, query: str, allowed: list[str] | None, limit: int) -> list[tuple[str, float]]:
        vec = self.embedder.embed_query(query)
        if allowed is None:
            rows = self.reader.run(
                "CALL db.index.vector.queryNodes($index, $limit, $vec) "
                "YIELD node, score RETURN node.key AS key, score ORDER BY score DESC",
                index=VECTOR_INDEX,
                limit=limit,
                vec=vec,
            )
        else:
            rows = self.reader.run(
                "MATCH (c:Chunk) WHERE c.key IN $allowed AND c.embedding IS NOT NULL "
                "RETURN c.key AS key, vector.similarity.cosine(c.embedding, $vec) AS score "
                "ORDER BY score DESC LIMIT $limit",
                allowed=allowed,
                vec=vec,
                limit=limit,
            )
        return [(r["key"], r["score"]) for r in rows]

    def search(self, query: str, allowed: list[str] | None, pool: int) -> list[Candidate]:
        return rrf_fuse(self.bm25(query, allowed, pool), self.vector(query, allowed, pool))[:pool]

    def search_scoped(
        self,
        query: str,
        hard: list[str] | None,
        soft: list[str] | None,
        pool: int,
        soft_weight: float = 1.0,
    ) -> list[Candidate]:
        """Search the hard scope, and when there is a soft scope too, fuse in a search over it.

        A chunk that fits the soft scope and ranks well there is boosted; one that does not fit
        it can still appear. The weight says how far to trust the soft scope: at 1.0 a matching
        chunk can overtake the best broad hits, which suits questions about the graph's shape;
        a small weight only nudges neighbouring ranks, so a wrongly inferred attribute cannot
        push the right file out of the top results.
        """
        broad = self.search(query, hard, pool)
        if soft is None:
            return broad
        narrow = self.search(query, soft, pool)
        return fuse_rankings([narrow, broad], weights=[soft_weight, 1.0])[:pool]


def fetch_chunks(reader: GraphReader, keys: Sequence[str]) -> dict[str, dict]:
    if not keys:
        return {}
    rows = reader.run(
        f"MATCH (c:Chunk) WHERE c.key IN $keys RETURN {CHUNK_FIELDS} AS chunk", keys=list(keys)
    )
    return {r["chunk"]["key"]: r["chunk"] for r in rows}
