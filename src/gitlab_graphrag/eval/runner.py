"""Run the labelled questions through each retrieval variant (the ablation).

Variants add one stage at a time, so each row of the table isolates what that stage buys:
  bm25      fulltext index only
  vector    embedding similarity only
  hybrid    BM25 + vector fused with RRF
  rerank    hybrid, then the cross-encoder
  filter    rerank, with the search scoped by the intent's Cypher filter
  full      the whole pipeline: filter, rerank, traversal, post-filter, overlap merge, and
            (optionally) answer generation with citation checks and the graph query
"""

from __future__ import annotations

import time
from collections.abc import Callable

from gitlab_graphrag.eval.metrics import QuestionResult, first_match_rank
from gitlab_graphrag.eval.questions import Question
from gitlab_graphrag.graph.reader import GraphReader
from gitlab_graphrag.query.answer import NOT_FOUND_TEXT, AnswerPipeline
from gitlab_graphrag.query.filters import compile_filter
from gitlab_graphrag.query.intent import Intent, fallback_intent, parse_intent
from gitlab_graphrag.query.pipeline import RetrievalPipeline
from gitlab_graphrag.query.rerank import rerank_text
from gitlab_graphrag.query.search import fetch_chunks

VARIANTS = ("bm25", "vector", "hybrid", "rerank", "filter", "full")


def _ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


class EvalRunner:
    def __init__(
        self, retrieval: RetrievalPipeline, answerer: AnswerPipeline | None, k: int = 8
    ) -> None:
        self.retrieval, self.answerer, self.k = retrieval, answerer, k
        self._intents: dict[str, tuple[Intent, int]] = {}

    # -- helpers ---------------------------------------------------------------------------
    def _intent(self, question: str) -> tuple[Intent, int]:
        if question not in self._intents:
            started = time.perf_counter()
            r = self.retrieval
            intent = (
                parse_intent(question, r.llm, r.catalog)
                if r.llm
                else fallback_intent(question, "no LLM")
            )
            self._intents[question] = (intent, _ms(started))
        return self._intents[question]

    def _ordered_chunks(self, keys: list[str]) -> list[dict]:
        chunks = fetch_chunks(self.retrieval.reader, keys)
        return [chunks[k] for k in keys if k in chunks]

    def _rerank(self, query: str, chunks: list[dict]) -> list[dict]:
        scores = self.retrieval.reranker.rerank(query, [rerank_text(c) for c in chunks])
        order = sorted(range(len(chunks)), key=lambda i: (-scores[i], chunks[i]["key"]))
        return [chunks[i] for i in order]

    def _pool(self) -> int:
        return max(self.k * 4, 30)

    # -- variants --------------------------------------------------------------------------
    def chunks_for(self, variant: str, question: str) -> tuple[list[dict], int]:
        """Ranked chunks for a retrieval variant, plus any LLM time that variant needed."""
        search, pool = self.retrieval.search, self._pool()
        if variant == "bm25":
            return self._ordered_chunks([key for key, _ in search.bm25(question, None, pool)]), 0
        if variant == "vector":
            return self._ordered_chunks([key for key, _ in search.vector(question, None, pool)]), 0
        if variant in ("hybrid", "rerank"):
            candidates = search.search(question, None, pool)
            chunks = self._ordered_chunks([c.key for c in candidates])
            return (self._rerank(question, chunks) if variant == "rerank" else chunks), 0
        if variant == "filter":
            intent, intent_ms = self._intent(question)
            compiled = compile_filter(intent)
            allowed = None
            if compiled:
                rows = self.retrieval.reader.run(compiled.cypher, **compiled.params)
                allowed = [r["key"] for r in rows] or None
            candidates = search.search(intent.search_query, allowed, pool)
            chunks = self._ordered_chunks([c.key for c in candidates])
            return self._rerank(intent.search_query, chunks), intent_ms
        raise ValueError(f"unknown variant {variant!r}")

    def run(self, variant: str, q: Question) -> QuestionResult:
        started = time.perf_counter()
        if variant == "full":
            return self._run_full(q, started)
        chunks, llm_ms = self.chunks_for(variant, q.question)
        ranks = first_match_rank([q.hit(c["project"], c["path"]) for c in chunks[: self.k]])
        return QuestionResult(q.id, q.type, ranks, _ms(started) + llm_ms)

    def _run_full(self, q: Question, started: float) -> QuestionResult:
        if self.answerer:
            answer = self.answerer.ask(q.question, k=self.k)
            hits = [h.chunk for h in answer.retrieval.hits]
            evidence = [e.url for e in (answer.evidence.items if answer.evidence else []) if e.url]
            return QuestionResult(
                q.id,
                q.type,
                first_match_rank([q.hit(c["project"], c["path"]) for c in hits]),
                _ms(started),
                evidence_hit=any(q.hit(None, None, u) for u in evidence),
                cited_hit=any(q.hit(None, None, c.url or "") for c in answer.citations),
                grounded=answer.grounded,
                refused=answer.text == NOT_FOUND_TEXT,
                note="; ".join(answer.notes)[:200],
            )
        retrieved = self.retrieval.run(q.question, k=self.k)
        hits = [h.chunk for h in retrieved.hits]
        urls = [h["url"] for h in hits] + [
            n["url"] for n in retrieved.subgraph.nodes.values() if n.get("url")
        ]
        return QuestionResult(
            q.id,
            q.type,
            first_match_rank([q.hit(c["project"], c["path"]) for c in hits]),
            _ms(started),
            evidence_hit=any(q.hit(None, None, u) for u in urls),
        )


def check_labels(reader: GraphReader, questions: list[Question]) -> list[tuple[str, str, int]]:
    """For each expected file, how many File nodes match it. Zero means a wrong label."""
    out: list[tuple[str, str, int]] = []
    for q in questions:
        for e in q.expect:
            rows = reader.run(
                "MATCH (f:File) WHERE f.path CONTAINS $path AND "
                "($project IS NULL OR f.project CONTAINS $project) RETURN count(f) AS n",
                path=e.path,
                project=e.project,
            )
            out.append((q.id, f"{e.project or '*'}:{e.path}", rows[0]["n"] if rows else 0))
    return out


def run_all(
    runner: EvalRunner,
    questions: list[Question],
    variants: list[str],
    delay_s: float = 0.0,
    progress: Callable[[str], None] | None = None,
) -> dict[str, list[QuestionResult]]:
    results: dict[str, list[QuestionResult]] = {v: [] for v in variants}
    for q in questions:
        for variant in variants:
            if progress:
                progress(f"{variant:7} {q.id}")
            results[variant].append(runner.run(variant, q))
        if delay_s:
            time.sleep(delay_s)  # stay under the free-tier request rate
    return results
