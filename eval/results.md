# Evaluation (2026-12-06)

16 labelled questions. A question is a hit when one of its expected files appears in the top 8.

- LLM: gemini/gemini-3.5-flash-lite
- Embeddings: BAAI/bge-small-en-v1.5
- Reranker: Xenova/ms-marco-MiniLM-L-6-v2
- Answers evaluated: yes

## Retrieval ablation

| Variant | Hit@1 | Hit@3 | Hit@8 | MRR | Median ms |
|---|---|---|---|---|---|
| BM25 only | 56% | 88% | 88% | 0.68 | 431 |
| Vector only | 62% | 81% | 88% | 0.72 | 324 |
| Hybrid (BM25 + vector, RRF) | 75% | 81% | 94% | 0.79 | 470 |
| Hybrid + cross-encoder rerank | 69% | 75% | 88% | 0.74 | 2769 |
| Hybrid + rerank + Cypher filter | 50% | 69% | 75% | 0.60 | 4879 |
| Full pipeline | 50% | 69% | 75% | 0.60 | 5918 |

## Hit@8 by question type

| Variant | ci | code | lookup | structural |
|---|---|---|---|---|
| BM25 only | 67% | 83% | 100% | 100% |
| Vector only | 100% | 100% | 75% | 67% |
| Hybrid (BM25 + vector, RRF) | 100% | 100% | 100% | 67% |
| Hybrid + cross-encoder rerank | 67% | 100% | 100% | 67% |
| Hybrid + rerank + Cypher filter | 67% | 67% | 75% | 100% |
| Full pipeline | 67% | 67% | 75% | 100% |

## Answers (full pipeline)

| Measure | Value |
|---|---|
| Evidence contains an expected file | 75% |
| An answer citation points at an expected file | 69% |
| Answer is grounded (valid citations) | 88% |
| Answer refused (not found) | 12% |

## Rank of the first expected file per question (x = not in top-k)

| Question | Type | bm25 | vector | hybrid | rerank | filter | full |
|---|---|---|---|---|---|---|---|
| docker-config-shell | code | 1 | 1 | 1 | 1 | 1 | 1 |
| docker-config-auth | code | 1 | 1 | 1 | 1 | 1 | 1 |
| docker-push-job | code | 1 | 2 | 1 | 3 | 3 | 3 |
| full-container-sequence | code | x | 1 | 1 | 1 | 1 | 1 |
| pages-job | code | 1 | 2 | 1 | 1 | x | x |
| library-own-pipeline | ci | x | 7 | 7 | x | x | x |
| registries | code | 3 | 1 | 1 | 1 | x | x |
| package-structure | lookup | 3 | 1 | 1 | 1 | 1 | 1 |
| pytest-job | ci | 1 | 1 | 1 | 1 | 1 | 1 |
| publish-git-auth | ci | 1 | 1 | 1 | 1 | 2 | 2 |
| global-config | lookup | 3 | 1 | 1 | 1 | x | x |
| codeartifact | lookup | 1 | 1 | 1 | 1 | 1 | 1 |
| jobs-extending-template | structural | 2 | 3 | 8 | 4 | 1 | 1 |
| jobs-extending-python-test | structural | 1 | x | x | x | 1 | 1 |
| files-importing-requests | structural | 1 | 1 | 1 | 4 | 4 | 4 |
| getting-started-configure | lookup | 3 | x | 3 | 1 | 2 | 2 |
