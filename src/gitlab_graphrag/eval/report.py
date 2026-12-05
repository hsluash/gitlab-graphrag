"""Render evaluation results as Markdown."""

from __future__ import annotations

from datetime import date

from gitlab_graphrag.eval.metrics import (
    QuestionResult,
    Summary,
    answer_table,
    markdown_table,
    summarise,
    type_table,
)

VARIANT_LABELS = {
    "bm25": "BM25 only",
    "vector": "Vector only",
    "hybrid": "Hybrid (BM25 + vector, RRF)",
    "rerank": "Hybrid + cross-encoder rerank",
    "filter": "Hybrid + rerank + Cypher filter",
    "full": "Full pipeline",
}


def rank_cell(r: QuestionResult | None) -> str:
    if r is None:
        return ""
    return str(r.first_rank) if r.first_rank else "x"


def render_report(results: dict[str, list[QuestionResult]], k: int, setup: dict[str, str]) -> str:
    summaries: list[Summary] = []
    for variant, rs in results.items():
        s = summarise(VARIANT_LABELS.get(variant, variant), rs, k)
        summaries.append(s)
    n = summaries[0].n if summaries else 0

    out = [f"# Evaluation ({date.today().isoformat()})", ""]
    out.append(
        f"{n} labelled questions. A question is a hit when one of its expected files "
        f"appears in the top {k}."
    )
    out.append("")
    out += [f"- {key}: {value}" for key, value in setup.items()]
    out += ["", "## Retrieval ablation", "", markdown_table(summaries, k), ""]
    out += [f"## Hit@{k} by question type", "", type_table(summaries, k), ""]

    full = next((s for v, s in zip(results, summaries, strict=True) if v == "full"), None)
    if full and full.cited_hit is not None:
        out += ["## Answers (full pipeline)", "", answer_table(full), ""]

    variants = list(results)
    by_id = {v: {r.question_id: r for r in rs} for v, rs in results.items()}
    ids = [r.question_id for r in next(iter(results.values()))] if results else []
    out += ["## Rank of the first expected file per question (x = not in top-k)", ""]
    out.append("| Question | Type | " + " | ".join(variants) + " |")
    out.append("|---|---|" + "---|" * len(variants))
    for qid in ids:
        first = by_id[variants[0]][qid]
        cells = " | ".join(rank_cell(by_id[v].get(qid)) for v in variants)
        out.append(f"| {qid} | {first.qtype} | {cells} |")
    return "\n".join(out) + "\n"
