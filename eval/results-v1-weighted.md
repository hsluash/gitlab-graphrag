# Evaluation (2026-12-07)

14 labelled questions. A question is a hit when one of its expected files appears in the top 8.

- LLM: gemini/gemini-3.5-flash-lite
- Embeddings: BAAI/bge-small-en-v1.5
- Reranker: Xenova/ms-marco-MiniLM-L-6-v2
- Answers evaluated: yes

## Retrieval ablation

| Variant | Hit@1 | Hit@3 | Hit@8 | MRR | Median ms |
|---|---|---|---|---|---|
| BM25 only | 36% | 50% | 64% | 0.45 | 549 |
| Vector only | 57% | 71% | 86% | 0.67 | 403 |
| Hybrid (BM25 + vector, RRF) | 57% | 57% | 86% | 0.62 | 548 |
| Hybrid + cross-encoder rerank | 50% | 57% | 79% | 0.56 | 2882 |
| Hybrid + rerank + Cypher filter | 57% | 64% | 86% | 0.64 | 5932 |
| Full pipeline | 50% | 71% | 86% | 0.60 | 7676 |

## Hit@8 by question type

| Variant | ci | code | lookup |
|---|---|---|---|
| BM25 only | 100% | 88% | 20% |
| Vector only | 100% | 88% | 80% |
| Hybrid (BM25 + vector, RRF) | 100% | 100% | 60% |
| Hybrid + cross-encoder rerank | 100% | 88% | 60% |
| Hybrid + rerank + Cypher filter | 100% | 100% | 60% |
| Full pipeline | 100% | 100% | 60% |

## Answers (full pipeline)

| Measure | Value |
|---|---|
| Evidence contains an expected file | 86% |
| An answer citation points at an expected file | 86% |
| Citations valid (every [n] points at evidence) | 93% |
| Every claim-sized sentence cited | 92% |
| Mean citation coverage | 97% |
| Answer refused (not found) | 7% |

## Rank of the first expected file per question (x = not in top-k)

| Question | Type | bm25 | vector | hybrid | rerank | filter | full |
|---|---|---|---|---|---|---|---|
| image-scan | code | 2 | 1 | 1 | 1 | 1 | 1 |
| daemonless-build | code | 1 | 1 | 1 | 1 | 1 | 1 |
| copy-image | code | 1 | 1 | 1 | 1 | 1 | 1 |
| cdk-deploy | code | 1 | 1 | 1 | 1 | 1 | 1 |
| cloudformation-wait | code | 2 | 1 | 1 | 1 | 1 | 1 |
| mail-notification | code | 1 | 2 | 1 | 1 | 1 | 1 |
| git-jobs | code | x | 1 | 5 | 5 | 4 | 7 |
| docs-workflow | ci | 5 | 1 | 1 | 1 | 1 | 2 |
| vault-secrets | lookup | 8 | 6 | 7 | 7 | 5 | 7 |
| gcp-deploy | lookup | x | 5 | x | x | x | x |
| pypi-publish | lookup | x | 2 | 5 | 8 | 3 | 3 |
| dependency-updates | lookup | x | x | x | x | x | x |
| python-runtime | lookup | x | 1 | 1 | 3 | 5 | 3 |
| sample-routes | code | 1 | x | 8 | x | 1 | 1 |
