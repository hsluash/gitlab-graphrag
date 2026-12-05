# Design

This document records the architecture and the reasons for each choice. It is updated as
milestones land.

## Goal

Answer natural-language questions about every GitLab repository a personal access token
can see, with citations that link to the exact file and lines.

## Pipeline

```
GitLab.com (PAT, read-only)
   |  MCP (stdio): list projects, walk trees, read files, read CI config
   v
Parsers: tree-sitter (code) | YAML (.gitlab-ci.yml) | Markdown (docs)
   v
Graph builder --> Neo4j: nodes + fulltext (BM25) index + vector index

Question
  1 Intent parser (LLM -> typed JSON)
  2 Cypher filter (compiled from intent; guarded text-to-Cypher for structural questions)
  3 Hybrid search: BM25 + vector over the filtered candidates, fused with RRF
  4 Cross-encoder rerank of the fused top-N
  5 Subgraph traversal from the top hits (whitelisted relations, capped)
  6 Post-filter on intent properties
  7 Answer with [n] citations -> validator -> GitLab permalinks
```

## Decisions

| Decision | Reason | Alternative |
|---|---|---|
| Ingest through MCP (stdio) | Required by the brief; one client works with any MCP server | Direct REST: faster, but not what was asked |
| Pin every repo to a commit SHA | Citations stay correct after the repo changes | Branch links drift |
| Read-only everywhere | PAT has `read_api` + `read_repository`; the MCP server runs with `GITLAB_PERMISSION_MODE=readonly`; Cypher runs in read transactions | Trusting the model not to write |
| Neo4j for graph, BM25 and vectors | One store means filters, search and traversal need no cross-store sync | Separate vector DB: more moving parts |
| Local embeddings (`bge-small-en-v1.5`) | No API quota used on indexing; runs on CPU | Hosted embeddings |
| Fusion with RRF | BM25 scores and cosine similarities are not comparable; ranks are | Weighted score sum needs tuning |
| Cross-encoder reranker | See below | Skip it |
| Intent compiled to parameterised Cypher | Injection-proof, testable, easy for a small model | Free-form Cypher only |
| LiteLLM for the LLM layer | Model is a config string; works with free tiers | Provider SDK |

### Why a cross-encoder reranker

First-stage retrieval (BM25 and bi-encoder vectors) is built to be fast and to have high
recall, not precise ordering. A bi-encoder embeds the query and each chunk separately; a
cross-encoder reads the query and chunk together and scores them jointly, which is more
accurate but too slow to run over a whole corpus. The standard pattern is therefore to
retrieve a wide candidate set (about 30-50), rerank it, and give the answer model only the
best 5-8 chunks. That improves precision and keeps the prompt short, which matters on a
free LLM tier.

It is not free: it adds CPU latency, and on a small corpus the gain can be modest. So it is
a switch in config (`rerank.enabled`), and the evaluation compares hybrid vs hybrid +
rerank on the same questions. The claim in the README will be whatever that run shows.

## Evaluation (planned)

15-20 questions over the demo repos with gold file and line citations. Compare BM25 only,
vector only, hybrid, hybrid + rerank, and hybrid + rerank + graph traversal on hit@5, MRR,
citation validity and an answer-quality rubric.
