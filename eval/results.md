# Evaluation (2026-12-06)

16 labelled questions. A question is a hit when one of its expected files appears in the top 8.

- LLM: gemini/gemini-3.5-flash-lite
- Embeddings: BAAI/bge-small-en-v1.5
- Reranker: Xenova/ms-marco-MiniLM-L-6-v2
- Answers evaluated: yes

## Retrieval ablation

| Variant | Hit@1 | Hit@3 | Hit@8 | MRR | Median ms |
|---|---|---|---|---|---|
<<<<<<< Updated upstream
| BM25 only | 56% | 88% | 88% | 0.68 | 443 |
| Vector only | 62% | 81% | 88% | 0.72 | 388 |
| Hybrid (BM25 + vector, RRF) | 75% | 81% | 94% | 0.79 | 542 |
| Hybrid + cross-encoder rerank | 81% | 81% | 94% | 0.83 | 2810 |
| Hybrid + rerank + Cypher filter | 69% | 94% | 94% | 0.80 | 5394 |
| Full pipeline | 69% | 94% | 94% | 0.80 | 7687 |
=======
| BM25 only | 56% | 88% | 88% | 0.68 | 436 |
| Vector only | 62% | 81% | 88% | 0.72 | 402 |
| Hybrid (BM25 + vector, RRF) | 75% | 81% | 94% | 0.79 | 560 |
| Hybrid + cross-encoder rerank | 81% | 81% | 94% | 0.83 | 2909 |
| Hybrid + rerank + Cypher filter | 50% | 88% | 94% | 0.67 | 6597 |
| Full pipeline | 62% | 94% | 94% | 0.76 | 8202 |
>>>>>>> Stashed changes

## Hit@8 by question type

| Variant | ci | code | lookup | structural |
|---|---|---|---|---|
| BM25 only | 67% | 83% | 100% | 100% |
| Vector only | 100% | 100% | 75% | 67% |
| Hybrid (BM25 + vector, RRF) | 100% | 100% | 100% | 67% |
| Hybrid + cross-encoder rerank | 67% | 100% | 100% | 100% |
| Hybrid + rerank + Cypher filter | 67% | 100% | 100% | 100% |
| Full pipeline | 67% | 100% | 100% | 100% |

## Answers (full pipeline)

| Measure | Value |
|---|---|
| Evidence contains an expected file | 94% |
| An answer citation points at an expected file | 88% |
<<<<<<< Updated upstream
| Answer is grounded (valid citations) | 94% |
=======
| Citations valid (every [n] points at evidence) | 94% |
| Every claim-sized sentence cited | 92% |
| Mean citation coverage | 99% |
>>>>>>> Stashed changes
| Answer refused (not found) | 6% |

## Rank of the first expected file per question (x = not in top-k)

| Question | Type | bm25 | vector | hybrid | rerank | filter | full |
|---|---|---|---|---|---|---|---|
| docker-config-shell | code | 1 | 1 | 1 | 1 | 1 | 1 |
| docker-config-auth | code | 1 | 1 | 1 | 1 | 1 | 1 |
| docker-push-job | code | 1 | 2 | 1 | 1 | 3 | 3 |
| full-container-sequence | code | x | 1 | 1 | 1 | 1 | 1 |
| pages-job | code | 1 | 2 | 1 | 1 | 1 | 2 |
| library-own-pipeline | ci | x | 7 | 7 | x | x | x |
| registries | code | 3 | 1 | 1 | 1 | 1 | 1 |
| package-structure | lookup | 3 | 1 | 1 | 1 | 1 | 1 |
| pytest-job | ci | 1 | 1 | 1 | 1 | 2 | 1 |
| publish-git-auth | ci | 1 | 1 | 1 | 1 | 2 | 2 |
| global-config | lookup | 3 | 1 | 1 | 1 | 2 | 2 |
| codeartifact | lookup | 1 | 1 | 1 | 1 | 1 | 1 |
| jobs-extending-template | structural | 2 | 3 | 8 | 5 | 2 | 1 |
| jobs-extending-python-test | structural | 1 | x | x | 8 | 8 | 1 |
| files-importing-requests | structural | 1 | 1 | 1 | 1 | 1 | 1 |
| getting-started-configure | lookup | 3 | x | 3 | 1 | 3 | 3 |
