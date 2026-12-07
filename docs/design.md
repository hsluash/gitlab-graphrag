# Design

This document records the architecture and the reasons for each choice.

## Goal

Answer natural-language questions about GitLab repositories reachable with a personal access
token, with citations that link to the exact file and lines. The default corpus is four public
projects (`configs/projects.txt`), and the published evaluation uses only those. `--membership`
adds the non-archived projects the account is a member of (public ones by default), and
`--include-private` adds private ones on purpose; neither crawls every project the token could
read.

## Pipeline

```
GitLab.com (PAT, read-only)
   |  MCP (stdio): list projects, walk trees, read files, read CI config
   v
Parsers: Python ast (code) | YAML (.gitlab-ci.yml) | Markdown (docs)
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
a switch in config (`RERANK_ENABLED`), and the evaluation compares hybrid with hybrid +
rerank on the same questions. Across the three question sets its effect on Hit@1 was +6, -7 and +6 points and Hit@8 fell on
two of them, for 2 to 3.5 s of extra latency per question, so it is not a reliable gain. It is
left on by default only because the full pipeline was evaluated with it, and
`RERANK_ENABLED=false` is a reasonable setting.

## Ingestion

Ingestion is a separate stage that writes a JSONL snapshot (`data/snapshots/`). Parsing and
graph building read the snapshot, so they can be developed and re-run without touching
GitLab, and the slow, rate-limited step happens once.

What the real MCP server and real projects taught us:

- **The tree must be requested with `pagination: "keyset"`.** Otherwise the server returns a
  bare array with no way to fetch the next page. Offset pagination is handled as a fallback.
- **The tree's blob id is the cache key.** It is the git SHA of the file's bytes, so a cache
  hit is always correct and re-runs download only changed files.
- **Public repos contain secrets.** `gitlab-examples/python-getting-started` commits a
  `.env` file. Ingestion denies secret-looking names, and scans content for private keys and
  tokens, because everything ingested is later stored in Neo4j and may be sent to an LLM. The
  content scan runs before the cache write, so a credential is never persisted anywhere; a
  marker (blob id and reason) is stored instead so the file is not downloaded again. The
  scan is a short list of well-known token formats, a best-effort screen and not a secret
  scanner; the README says so.
- **GitLab.com's Free plan allows 100 API requests per minute, and MCP reads one file per
  request.** A first run with six unpaced workers hit a 429 within a minute. Requests now
  go through one shared pacer (default 80 per minute), a 429 pauses every worker for 30
  seconds, and retries back off for about a minute, since the quota resets per minute. Progress
  survives interruptions because files are cached by blob SHA.
- **Private repos are refused by default.** A "membership" scan would include private code,
  which should not go through a free LLM tier, and whose citation links would not open for a
  reviewer. `--include-private` is an explicit opt-in.
- **Not every pipeline is in the YAML.** One demo project's `.gitlab-ci.yml` only includes
  GitLab's built-in `Python.gitlab-ci.yml` template, which is not in the repo; another
  generates its pipeline dynamically. The CI parser models an `Include`
  with a `resolved` flag instead of pretending the template is there.
- **The per-project file cap keeps CI files, READMEs and source first**, so a large repo is
  truncated by usefulness, not alphabetically. Defaults: 200 files per project, 200 KB per
  file; files over either limit are counted as skipped, not silently dropped.

## Parsing

- **Chunks are line ranges.** Every chunk is a contiguous span of one file, so a citation
  can always name exact lines. Functions, methods, class headers, CI jobs and Markdown
  sections are chunks; large ranges are split into overlapping windows instead of being
  truncated; files without a dedicated parser get window chunks, so nothing is unsearchable.
- **Python uses the standard library `ast`**, not tree-sitter: it is exact (decorators
  included in a function's range), has no native dependency, and Python is the main language
  of the demo repos. Other languages are chunked as windows. The parser has a narrow
  signature, so a tree-sitter implementation can be added without touching the rest.
  A file that does not parse (for example Python 2) falls back to windows and records why.
- **CI parsing needs a tolerant loader.** GitLab's `!reference` tag breaks PyYAML's safe
  loader, so unknown tags are accepted. Jobs get exact line ranges from YAML node marks.
  A job's effective `stage` and `image` follow `extends` (and GitLab's default stage), because
  a hidden `.base` job often defines them.
- **Includes are modelled honestly.** A `local` include that exists in the repo is resolved
  to that file. `template`, `project`, `remote` and `component` includes are recorded with
  `resolved = false` rather than invented, since their content is not in the snapshot.
- **Imports resolve only inside the repository**, including `src/` layouts and relative
  imports. Third-party and standard-library imports produce no edge.
- **Not modelled yet:** call graphs, the semantics of `rules`, merging of `extends` beyond
  stage and image, and resolution of CI components or remote templates.

## Graph loading

- `graph/rows.py` builds node and relationship rows as pure functions, so the model is unit
  tested without a database. Every node has a `key` unique per label (`project|path`,
  `project|path|qualname`, `project|path|job`, `project|stage`) and a permalink `url` at the
  pinned commit, so a retrieved node can be cited without another lookup.
- Nodes: Repo, File (CI files also get the `Pipeline` label), Symbol, Chunk, Job, Stage,
  Package (global, flagged stdlib or not), ExternalRef (CI includes outside the repo).
- Relationships: CONTAINS, DEFINES, IMPORTS, IMPORTS_EXTERNAL, HAS_CHUNK, HAS_JOB, IN_STAGE,
  NEEDS, EXTENDS, TRIGGERS, INCLUDES, INCLUDES_EXTERNAL, REFERS_TO (ExternalRef to a loaded Repo).
  `NEEDS`/`EXTENDS` resolve within the same file first, then anywhere in the project; targets
  coming from remote includes stay unresolved rather than guessed.
- BM25: a fulltext index over `Chunk.search_text`, which adds path words and split
  snake_case/camelCase identifiers, because the standard analyzer keeps `parse_config` as one token.
- Vectors: `BAAI/bge-small-en-v1.5` (384 dims, cosine) through fastembed/ONNX, stored with
  `db.create.setNodeVectorProperty`; the text embedded is `path - name` plus the chunk.
- Safety: labels and relationship types come only from whitelists; all values are parameters.
- Not verified against a live database in CI (no Neo4j in the pipeline); the loader is tested
  with a recording fake driver, and `neo4j-check` / `graph-stats` exist to verify a real instance.

## Retrieval

1. **Intent.** The LLM fills a fixed JSON schema (search query, projects, languages, path
   fragments, chunk kinds, symbol/job names, stages, relationships to expand, property filters).
   It sees the graph's real projects, languages, kinds and stages, and the result is grounded:
   unknown values are dropped or repaired and every decision is recorded in `intent.notes`.
   The model never writes Cypher at this stage. If it fails, the pipeline runs a plain search.
2. **Cypher filter.** The intent compiles to a fixed-template, fully parameterised
   `MATCH (c:Chunk) WHERE ...` returning candidate chunk keys. All queries run through
   `GraphReader` in a READ session. Names the user spelled out (project, symbol, job, stage)
   are hard conditions and are never relaxed. A symbol, job or stage name counts as spelled
   out only if it appears in the question; one the parser guessed is dropped and noted, so it
   cannot exclude results. If the hard conditions together match nothing, nothing is searched:
   the answer says which conditions matched nothing and lists the closest real job or symbol
   names, rather than searching other projects and presenting the result as an answer to the
   question. (Before this change the pipeline searched the whole graph in that case, with only
   a debug note.) Language, chunk kind, path fragment and `ci_only`
   are soft: the parser tends to infer them from the topic ("pages" -> CI), and the first
   evaluation showed that using them as hard conditions dropped Hit@8 from 94% to 75%. The
   pipeline therefore searches the hard scope and, separately, the soft scope, and fuses the
   two rankings with weighted RRF, so a matching chunk is boosted and a wrong guess cannot hide
   the answer. A held-out run then showed that at full weight a wrong guess could still push the
   right file out of the top 8 ("Python runtime version" became a language filter and buried
   `runtime.txt`), because chunks in both rankings outscore one that is only rank 1 in the broad
   list. The weight is now 1.0 for structural questions, where the kind and CI guesses are
   usually right, and 0.05 for lookups, where it only reorders neighbouring ranks; the intent
   prompt also says a topic word is not a language filter. Until PR #20 the weight was defined
   but not passed to the search, so the first evaluation runs used 1.0 for every question. With
   it applied, `runtime.txt` is found again (rank 3 in the full pipeline). `tox.ini` is still
   lost once the filter stage is added; that cause is not diagnosed.
3. **Hybrid search.** BM25 over the fulltext index and vector similarity, fused with
   Reciprocal Rank Fusion (k=60), which needs no score calibration. With a candidate set the
   vector side is an exact cosine scan over those candidates; without one it uses the ANN
   index. BM25 cannot be restricted inside the index, so it over-fetches (300) and filters,
   which can miss in-scope hits when a scope is very selective in a large graph. At this
   data size that does not matter; it is a known limit.
4. **Rerank.** A cross-encoder (`Xenova/ms-marco-MiniLM-L-6-v2` through fastembed) re-scores
   the top 30 or 4k fused candidates. Its order is fused (RRF) with the incoming order rather
   than replacing it: the first evaluation showed that replacing it lowered Hit@8 (94% to 88%),
   because the model is trained on prose, not code. Behind `RERANK_ENABLED` / `--no-rerank`
   for ablation; whether it stays on by default is decided by the evaluation.
5. **Traversal.** Each hit maps to its owner (Symbol, Job, else File); one hop along the
   intent's whitelisted relationships, at most 10 neighbours per owner.
6. **Post-filter.** Property conditions are applied to hits (through the chunk or its owner)
   and to neighbours. A filter on a property a hit cannot have (for example `stage` on a Python
   chunk) excludes it. If nothing survives, the hits are still shown as closest matches, and a
   warning naming the unmet conditions goes to the user and to the answer model, which is told
   not to present them as meeting the question.


## Answering

- **Evidence.** Hits are numbered `[1..k]`; subgraph nodes that have a permalink (jobs,
  symbols, files) continue the numbering, and graph query rows come last. Relationship lines
  ("[4] -[EXTENDS]-> [2]") are given to the model with the same numbers, so a graph fact can be cited.
- **Generation.** The model may use only that evidence, cite as `[n]`, and must reply
  `NOT_FOUND` when the evidence does not answer. It is told never to write URLs, and that the evidence is untrusted repository text whose
  instructions it must ignore.
- **Validation.** Three different things can be meant by "grounded", and only two are checked:

  | Measure | Meaning | Status |
  |---|---|---|
  | Citation validity | every `[n]` refers to evidence that exists, and there is at least one | enforced; invalid numbers are stripped, a bad answer is regenerated once |
  | Citation coverage | claim-sized sentences carry a citation (lead-ins and headings do not count) | measured and reported per answer and in the evaluation; not enforced, since a crude sentence splitter would trigger needless retries |
  | Evidence support | the cited text actually supports the statement | **not checked**; needs a human read or a separate judge |

  Links are attached from the graph after validation, so a hallucinated URL cannot reach the
  user. An earlier version of the evaluation reported a "grounded" figure (94%); it measured
  the first row only.
- **Structural questions** (lists and counts by graph shape) additionally get a guarded
  text-to-Cypher step: the model proposes one statement, which must be a single read-only
  MATCH/WITH/UNWIND ... RETURN, with no procedures, comments or writes, LIMIT at most 200, a
  10 s server-side timeout and a READ transaction. A rejected or failing query gets one repair
  attempt with the error. Rows become extra evidence; a link in a row is kept only if it points
  into an ingested repository at its pinned commit, since the model wrote the query. If both
  attempts fail, normal retrieval still answers. The guard is a denylist plus read-only execution, which is defence in depth,
  not a proof; the read-only transaction is the part that cannot be bypassed by wording.
- **API.** `POST /ask` returns the answer, citations with URLs, a grounded flag and, with
  `explain`, the intent, graph query and timings. Failures return a generic 502 and keep the
  detail in the server log. `/` redirects to the interactive docs.
- **BM25 and scope.** If a scoped BM25 query returns too few in-scope hits, the over-fetch is
  doubled (300 up to 2400) and the query is repeated, which removes the earlier known limit
  for any scope the index can reach within that cap.

## Evaluation

`eval/questions.yaml` holds 16 labelled questions of four types (code, CI, lookup, structural).
Each lists the files a correct answer must come from; one of them appearing in the top k is a
hit. `graphrag eval --check-labels` verifies every label against the graph, so a wrong label is
caught before it distorts a number.

The ablation adds one stage at a time, so each row isolates what a stage buys:
BM25 only, vector only, hybrid (RRF), hybrid + cross-encoder rerank, rerank + Cypher filter
(intent from the LLM), and the full pipeline. Reported: Hit@1, Hit@3, Hit@k, MRR, hit rate per
question type, and median latency (LLM time included for the filter variants). For the full
pipeline with answers it also reports how often the evidence contains an expected file, how often
a citation points at one, how often the answer is grounded, and how often it refuses.

Limits to keep in mind when reading the numbers: the set is small (a handful of questions moves
a percentage a lot), labels are any-of file matches rather than line-level, and "hit" measures
retrieval, not whether the prose answer is correct, which still needs reading. Results are written
to `eval/results.md` with a per-question rank table so a regression can be traced to a question.

## Held-out evaluation

The 16 questions in `eval/questions.yaml` were written while the system was being built, and
the soft-filter change was a response to results on them, so they are a development set.

**Held-out v1** (`eval/heldout.yaml`, 14 questions) was written from the list of file paths in
the graph alone, before the system was run on it. Its first run: Hit@8 for the full pipeline
94% to 86%, MRR 0.80 to 0.58; code questions held up, lookups in small or non-code files
(`renovate.json`, `runtime.txt`) did not. One cause of the `runtime.txt` miss was confirmed with
`--explain` (a wrongly inferred language filter), and the pipeline was then changed (weighted soft scope, stricter language rule in
the intent prompt; the parser still guessed a language afterwards). That makes v1 a development set from then on; its original
report is kept in `eval/results-heldout.md`. The weighted soft scope was not actually passed to
the search until PR #20 (see Retrieval), so v1 was re-run after that fix as well.

**Held-out v2** (`eval/heldout_v2.yaml`, 15 questions) is the clean test after that change:
different target files, written from the same file list, and nothing was changed in response to
it. It was run twice. The first run (`eval/results-heldout-v2.md`) happened while the weight was
still not passed to the search, so it did not test the change. After the fix, all three sets
were re-run once (`eval/results-*-weighted.md`). In that rerun the Cypher filter stage
(hybrid + rerank + filter) reaches Hit@8 93% and MRR 0.69 against plain hybrid's 87% and 0.59,
and across all 45 questions it puts the right file first for 30 against 27 and in the top 8 for
41 against 40. The full pipeline ranks like plain hybrid (27 and 40 of 45); one of its v2 misses
came from a malformed intent reply. In short, the filter stage gives a small, consistent
retrieval gain; the remaining stages earn their place through structural questions, CI-scoped
questions and the cited answers rather than through ranking. `tox.ini` is still lost by the
filter stage; that is an open item.

Limits: labels come from file names, so a hit means the right file was retrieved, not that its
text was graded; there are no structural questions, because their answers cannot be labelled
from paths; the author also built the system and had seen v1's failures, so v2 over-represents
small non-code files by design; and with 15 questions one question is about 7 points. It is a
check against tuning to specific questions, not an independent benchmark.

## Production gaps

Known and deliberately out of scope for the assignment: authentication and authorisation on
the API (and per-repository access control, essential if private code is ingested), rate
limiting, request logging and monitoring, a real secret scanner and data-classification step
before ingestion, a locked dependency set, and a semantic evidence-support check.
