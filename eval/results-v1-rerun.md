# Evaluation (2026-12-06): held-out v1 re-run after the soft-scope change

14 labelled questions. A question is a hit when one of its expected files appears in the top 8.

- LLM: gemini/gemini-3.5-flash-lite
- Embeddings: BAAI/bge-small-en-v1.5
- Reranker: Xenova/ms-marco-MiniLM-L-6-v2
- Answers evaluated: yes

## Retrieval ablation

| Variant | Hit@1 | Hit@3 | Hit@8 | MRR | Median ms |
|---|---|---|---|---|---|
| BM25 only | 36% | 50% | 64% | 0.45 | 462 |
| Vector only | 57% | 71% | 86% | 0.67 | 343 |
| Hybrid (BM25 + vector, RRF) | 57% | 57% | 86% | 0.62 | 516 |
| Hybrid + cross-encoder rerank | 50% | 57% | 79% | 0.56 | 2781 |
| Hybrid + rerank + Cypher filter | 57% | 71% | 71% | 0.63 | 6045 |
| Full pipeline | 64% | 71% | 79% | 0.68 | 7901 |

## Hit@8 by question type

| Variant | ci | code | lookup |
|---|---|---|---|
| BM25 only | 100% | 88% | 20% |
| Vector only | 100% | 88% | 80% |
| Hybrid (BM25 + vector, RRF) | 100% | 100% | 60% |
| Hybrid + cross-encoder rerank | 100% | 88% | 60% |
| Hybrid + rerank + Cypher filter | 100% | 88% | 40% |
| Full pipeline | 100% | 100% | 40% |

## Answers (full pipeline)

| Measure | Value |
|---|---|
| Evidence contains an expected file | 79% |
| An answer citation points at an expected file | 79% |
| Citations valid (every [n] points at evidence) | 86% |
| Every claim-sized sentence cited | 100% |
| Mean citation coverage | 100% |
| Answer refused (not found) | 14% |

## Rank of the first expected file per question (x = not in top-k)

| Question | Type | bm25 | vector | hybrid | rerank | filter | full |
|---|---|---|---|---|---|---|---|
| image-scan | code | 2 | 1 | 1 | 1 | 1 | 1 |
| daemonless-build | code | 1 | 1 | 1 | 1 | 1 | 1 |
| copy-image | code | 1 | 1 | 1 | 1 | 1 | 1 |
| cdk-deploy | code | 1 | 1 | 1 | 1 | 1 | 1 |
| cloudformation-wait | code | 2 | 1 | 1 | 1 | 1 | 1 |
| mail-notification | code | 1 | 2 | 1 | 1 | 1 | 1 |
| git-jobs | code | x | 1 | 5 | 5 | x | 4 |
| docs-workflow | ci | 5 | 1 | 1 | 1 | 2 | 1 |
| vault-secrets | lookup | 8 | 6 | 7 | 7 | 3 | 3 |
| gcp-deploy | lookup | x | 5 | x | x | x | x |
| pypi-publish | lookup | x | 2 | 5 | 8 | 1 | 1 |
| dependency-updates | lookup | x | x | x | x | x | x |
| python-runtime | lookup | x | 1 | 1 | 3 | x | x |
| sample-routes | code | 1 | x | 8 | x | 1 | 1 |
