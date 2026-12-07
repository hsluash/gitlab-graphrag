# Evaluation (2026-12-07)

15 labelled questions. A question is a hit when one of its expected files appears in the top 8.

- LLM: gemini/gemini-3.5-flash-lite
- Embeddings: BAAI/bge-small-en-v1.5
- Reranker: Xenova/ms-marco-MiniLM-L-6-v2
- Answers evaluated: yes

## Retrieval ablation

| Variant | Hit@1 | Hit@3 | Hit@8 | MRR | Median ms |
|---|---|---|---|---|---|
| BM25 only | 47% | 47% | 60% | 0.49 | 576 |
| Vector only | 53% | 73% | 73% | 0.62 | 452 |
| Hybrid (BM25 + vector, RRF) | 47% | 67% | 87% | 0.59 | 695 |
| Hybrid + cross-encoder rerank | 53% | 60% | 80% | 0.60 | 2879 |
| Hybrid + rerank + Cypher filter | 60% | 73% | 93% | 0.69 | 6689 |
| Full pipeline | 53% | 73% | 87% | 0.63 | 7725 |

## Hit@8 by question type

| Variant | ci | code | lookup |
|---|---|---|---|
| BM25 only | 0% | 50% | 70% |
| Vector only | 0% | 100% | 70% |
| Hybrid (BM25 + vector, RRF) | 0% | 100% | 90% |
| Hybrid + cross-encoder rerank | 0% | 100% | 80% |
| Hybrid + rerank + Cypher filter | 100% | 100% | 90% |
| Full pipeline | 100% | 100% | 80% |

## Answers (full pipeline)

| Measure | Value |
|---|---|
| Evidence contains an expected file | 87% |
| An answer citation points at an expected file | 73% |
| Citations valid (every [n] points at evidence) | 93% |
| Every claim-sized sentence cited | 92% |
| Mean citation coverage | 99% |
| Answer refused (not found) | 7% |

## Rank of the first expected file per question (x = not in top-k)

| Question | Type | bm25 | vector | hybrid | rerank | filter | full |
|---|---|---|---|---|---|---|---|
| codecommit-job | code | 1 | 1 | 1 | 1 | 1 | 1 |
| package-manager | code | 1 | 1 | 1 | 1 | 1 | 1 |
| complex-example | lookup | x | 1 | 8 | 6 | 3 | 2 |
| bug-report | lookup | 1 | x | 1 | 1 | 4 | 3 |
| security-policy | lookup | 1 | 1 | 1 | 1 | 1 | 1 |
| developer-certificate | lookup | 1 | x | 2 | 1 | 1 | 1 |
| semantic-release | lookup | 7 | 2 | 2 | 5 | 5 | 5 |
| pre-commit-hooks | lookup | 1 | 1 | 1 | 1 | 1 | 1 |
| heroku-process | lookup | x | x | x | x | 5 | x |
| hello-model | code | x | 3 | 7 | 2 | 1 | 1 |
| django-urls | code | x | 2 | 7 | 6 | 1 | 1 |
| getting-started-ci | ci | x | x | x | x | 3 | 3 |
| tox-config | lookup | x | 1 | 1 | 1 | x | x |
| make-targets | lookup | 1 | 1 | 1 | 1 | 1 | 1 |
| package-metadata | lookup | 7 | 1 | 2 | x | 1 | 8 |
