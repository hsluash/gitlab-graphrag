"""Metrics over ranked results. Everything here is pure so it can be tested exactly."""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import mean, median


@dataclass
class QuestionResult:
    question_id: str
    qtype: str
    first_rank: int | None  # 1-based rank of the first matching chunk, None if none in top-k
    latency_ms: int
    evidence_hit: bool | None = None  # any evidence item (incl. graph nodes and rows) matched
    cited_hit: bool | None = None  # an answer citation matched
    citations_valid: bool | None = None
    coverage: float | None = None  # share of claim-sized sentences with a citation
    refused: bool | None = None
    note: str = ""


@dataclass
class Summary:
    variant: str
    n: int
    hit_at_1: float
    hit_at_3: float
    hit_at_k: float
    mrr: float
    median_ms: int
    by_type: dict[str, float] = field(default_factory=dict)  # hit@k per question type
    evidence_hit: float | None = None
    cited_hit: float | None = None
    citations_valid: float | None = None
    fully_cited: float | None = None  # answers in which every claim-sized sentence is cited
    mean_coverage: float | None = None
    refused: float | None = None


def _rate(values: list[bool | None]) -> float | None:
    known = [v for v in values if v is not None]
    return sum(known) / len(known) if known else None


def summarise(variant: str, results: list[QuestionResult], k: int) -> Summary:
    n = len(results)

    def hit_at(limit: int) -> float:
        return sum(1 for r in results if r.first_rank and r.first_rank <= limit) / n if n else 0.0

    types = sorted({r.qtype for r in results})
    by_type = {
        t: mean(1.0 if r.first_rank and r.first_rank <= k else 0.0 for r in results if r.qtype == t)
        for t in types
    }
    return Summary(
        variant=variant,
        n=n,
        hit_at_1=hit_at(1),
        hit_at_3=hit_at(3),
        hit_at_k=hit_at(k),
        mrr=mean(1 / r.first_rank if r.first_rank else 0.0 for r in results) if n else 0.0,
        median_ms=int(median(r.latency_ms for r in results)) if n else 0,
        by_type=by_type,
        evidence_hit=_rate([r.evidence_hit for r in results]),
        cited_hit=_rate([r.cited_hit for r in results]),
        citations_valid=_rate([r.citations_valid for r in results]),
        fully_cited=_rate([r.coverage == 1.0 for r in results if r.coverage is not None]),
        mean_coverage=(
            mean(r.coverage for r in results if r.coverage is not None)
            if any(r.coverage is not None for r in results)
            else None
        ),
        refused=_rate([r.refused for r in results]),
    )


def first_match_rank(matches: list[bool]) -> int | None:
    for rank, ok in enumerate(matches, start=1):
        if ok:
            return rank
    return None


def pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.0f}%"


def markdown_table(summaries: list[Summary], k: int) -> str:
    head = f"| Variant | Hit@1 | Hit@3 | Hit@{k} | MRR | Median ms |"
    lines = [head, "|---|---|---|---|---|---|"]
    for s in summaries:
        lines.append(
            f"| {s.variant} | {pct(s.hit_at_1)} | {pct(s.hit_at_3)} | {pct(s.hit_at_k)} | "
            f"{s.mrr:.2f} | {s.median_ms} |"
        )
    return "\n".join(lines)


def type_table(summaries: list[Summary], k: int) -> str:
    types = sorted({t for s in summaries for t in s.by_type})
    lines = ["| Variant | " + " | ".join(types) + " |", "|---|" + "---|" * len(types)]
    for s in summaries:
        lines.append(f"| {s.variant} | " + " | ".join(pct(s.by_type.get(t)) for t in types) + " |")
    return "\n".join(lines)


def answer_table(summary: Summary) -> str:
    return "\n".join(
        [
            "| Measure | Value |",
            "|---|---|",
            f"| Evidence contains an expected file | {pct(summary.evidence_hit)} |",
            f"| An answer citation points at an expected file | {pct(summary.cited_hit)} |",
            f"| Citations valid (every [n] points at evidence) | {pct(summary.citations_valid)} |",
            f"| Every claim-sized sentence cited | {pct(summary.fully_cited)} |",
            f"| Mean citation coverage | {pct(summary.mean_coverage)} |",
            f"| Answer refused (not found) | {pct(summary.refused)} |",
        ]
    )
