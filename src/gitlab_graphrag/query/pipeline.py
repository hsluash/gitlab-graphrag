"""Retrieval pipeline: intent -> Cypher filter -> hybrid search -> rerank -> traverse -> filter."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from gitlab_graphrag.graph.embed import Embedder
from gitlab_graphrag.graph.reader import GraphReader
from gitlab_graphrag.llm import LLM
from gitlab_graphrag.query.catalog import Catalog, load_catalog
from gitlab_graphrag.query.filters import CompiledFilter, compile_filter, has_soft_scope
from gitlab_graphrag.query.intent import Intent, fallback_intent, parse_intent
from gitlab_graphrag.query.postfilter import apply_to_neighbors, hit_passes
from gitlab_graphrag.query.rerank import NoopReranker, Reranker, blend_order, rerank_text
from gitlab_graphrag.query.search import Candidate, HybridSearch, fetch_chunks
from gitlab_graphrag.query.traverse import Subgraph, expand


@dataclass
class Hit:
    n: int  # citation number, [n] in the answer
    chunk: dict
    rrf: float
    bm25_rank: int | None = None
    vector_rank: int | None = None
    rerank_score: float | None = None

    @property
    def url(self) -> str:
        return self.chunk["url"]


def overlap_ratio(a: dict, b: dict) -> float:
    """Share of the shorter line range that the two chunks have in common (0 if different files)."""
    if (a["project"], a["path"]) != (b["project"], b["path"]):
        return 0.0
    low, high = max(a["start_line"], b["start_line"]), min(a["end_line"], b["end_line"])
    shorter = min(a["end_line"] - a["start_line"], b["end_line"] - b["start_line"]) + 1
    return max(0, high - low + 1) / shorter


def drop_overlapping(hits: list[Hit], threshold: float = 0.5) -> list[Hit]:
    """Keep the best-ranked of any chunks that mostly cover the same lines, so the answer is
    not filled with five copies of one passage."""
    kept: list[Hit] = []
    for hit in hits:
        if all(overlap_ratio(hit.chunk, other.chunk) < threshold for other in kept):
            kept.append(hit)
    return kept


@dataclass
class Retrieval:
    question: str
    intent: Intent
    compiled: CompiledFilter | None
    candidate_count: int | None  # size of the Cypher-filtered candidate set, None = unscoped
    hits: list[Hit] = field(default_factory=list)
    subgraph: Subgraph = field(default_factory=Subgraph)
    notes: list[str] = field(default_factory=list)
    timings_ms: dict[str, int] = field(default_factory=dict)


SOFT_WEIGHT_STRUCTURAL = 1.0  # "which jobs ...": kind and CI guesses are usually right
SOFT_WEIGHT_LOOKUP = 0.05  # a nudge: inferred attributes must not outrank the best broad hits


def soft_weight(intent: Intent) -> float:
    """How far to trust the parser's inferred attributes (language, kind, path, CI)."""
    return SOFT_WEIGHT_STRUCTURAL if intent.question_type == "structural" else SOFT_WEIGHT_LOOKUP


class RetrievalPipeline:
    def __init__(
        self,
        reader: GraphReader,
        embedder: Embedder,
        llm: LLM | None,
        reranker: Reranker | None = None,
        catalog: Catalog | None = None,
    ) -> None:
        self.reader = reader
        self.search = HybridSearch(reader, embedder)
        self.llm = llm
        self.reranker = reranker or NoopReranker()
        self._catalog = catalog

    @property
    def catalog(self) -> Catalog:
        if self._catalog is None:
            self._catalog = load_catalog(self.reader)
        return self._catalog

    def find_candidates(
        self, intent: Intent, pool: int, notes: list[str]
    ) -> tuple[list[Candidate], CompiledFilter | None, int | None]:
        """Cypher filter + hybrid search. Returns candidates, the full filter and its size."""
        hard = compile_filter(intent, hard_only=True)
        compiled = compile_filter(intent)
        allowed_hard = self._allowed(hard, "the structural filter", notes)
        allowed_soft = None
        if compiled is not None and has_soft_scope(intent):
            allowed_soft = self._allowed(compiled, "the language/kind/path/CI scope", notes)
        candidates = self.search.search_scoped(
            intent.search_query, allowed_hard, allowed_soft, pool, soft_weight=soft_weight(intent)
        )
        scope = allowed_soft if allowed_soft is not None else allowed_hard
        return candidates, compiled, (len(scope) if scope is not None else None)

    def _allowed(
        self, compiled: CompiledFilter | None, what: str, notes: list[str]
    ) -> list[str] | None:
        if compiled is None:
            return None
        keys = [r["key"] for r in self.reader.run(compiled.cypher, **compiled.params)]
        if not keys:
            notes.append(f"{what} matched nothing; searched without it")
            return None
        return keys

    def run(self, question: str, k: int = 8) -> Retrieval:
        timings: dict[str, int] = {}
        notes: list[str] = []

        def timed(name: str, start: float) -> None:
            timings[name] = round((time.perf_counter() - start) * 1000)

        t = time.perf_counter()
        intent = (
            parse_intent(question, self.llm, self.catalog)
            if self.llm
            else fallback_intent(question, "no LLM configured")
        )
        timed("intent", t)

        t = time.perf_counter()
        pool = max(k * 4, 30)
        candidates, compiled, candidate_count = self.find_candidates(intent, pool, notes)
        timed("search", t)

        t = time.perf_counter()
        chunks = fetch_chunks(self.reader, [c.key for c in candidates])
        candidates = [c for c in candidates if c.key in chunks]
        scores = self.reranker.rerank(
            intent.search_query, [rerank_text(chunks[c.key]) for c in candidates]
        )
        ranked = [(candidates[i], scores[i]) for i in blend_order(scores)]
        timed("rerank", t)

        t = time.perf_counter()
        graph = expand(self.reader, [c.key for c, _ in ranked], intent.expand)
        timed("traverse", t)

        hits = drop_overlapping(self._post_filter(ranked, chunks, graph, intent, notes))[:k]
        keep_owners = {
            graph.owner_of[h.chunk["key"]] for h in hits if h.chunk["key"] in graph.owner_of
        }
        # The pool was expanded so the post-filter could see owner properties; the result keeps
        # only the neighbourhood of the hits actually returned.
        graph.edges = [e for e in graph.edges if e.src in keep_owners or e.dst in keep_owners]
        apply_to_neighbors(graph, keep_owners, intent.post_filters)
        touched = keep_owners | {x for e in graph.edges for x in (e.src, e.dst)}
        graph.nodes = {key: node for key, node in graph.nodes.items() if key in touched}
        for number, hit in enumerate(hits, start=1):
            hit.n = number
        return Retrieval(
            question=question,
            intent=intent,
            compiled=compiled,
            candidate_count=candidate_count,
            hits=hits,
            subgraph=graph,
            notes=notes,
            timings_ms=timings,
        )

    def _post_filter(
        self,
        ranked: list[tuple[Candidate, float]],
        chunks: dict[str, dict],
        graph: Subgraph,
        intent: Intent,
        notes: list[str],
    ) -> list[Hit]:
        def make(c: Candidate, score: float) -> Hit:
            shown = score if getattr(self.reranker, "meaningful", True) else None
            return Hit(0, chunks[c.key], c.rrf, c.bm25_rank, c.vector_rank, shown)

        everything = [make(c, s) for c, s in ranked]
        if not intent.post_filters:
            return everything
        kept = [
            h
            for h in everything
            if hit_passes(
                h.chunk,
                graph.nodes.get(graph.owner_of.get(h.chunk["key"], "")),
                intent.post_filters,
            )
        ]
        if not kept:
            notes.append("no hit satisfied the property filters; showing unfiltered results")
            return everything
        return kept
