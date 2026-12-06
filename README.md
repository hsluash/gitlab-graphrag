# gitlab-graphrag

A knowledge graph and GraphRAG assistant over GitLab repositories. It reads code and CI
configuration through an MCP server using a personal access token, stores them in Neo4j, and
answers natural-language questions with citations that link to the exact file and lines.

Ask "which CI jobs extend a template?" or "how does the library read its configuration?" and
get a short answer in which every statement ends in a numbered citation, each one a GitLab
permalink at a pinned commit. `docs/design.md` explains the architecture and why each choice
was made.

## How it answers a question

1. **Intent.** An LLM turns the question into typed JSON (what to search for, which projects,
   CI jobs, stages, languages it names), checked against what the graph really contains.
2. **Cypher filter.** The intent is compiled into a parameterised, read-only Cypher query that
   narrows the candidate chunks. Names the user spelled out are hard filters; inferred
   attributes only boost, so a wrong guess cannot hide the answer.
3. **Hybrid search.** BM25 (Neo4j fulltext) and vector similarity (local embeddings) over the
   candidates, fused with Reciprocal Rank Fusion, then reordered with a cross-encoder.
4. **Subgraph traversal.** From each hit, one hop along whitelisted relationships (`EXTENDS`,
   `NEEDS`, `IMPORTS`, `INCLUDES`, ...), so the answer sees a job's template or a module's
   imports.
5. **Post-filter.** Conditions on node properties from the question ("jobs in the test stage",
   "using a python image") are applied to the hits and the neighbours.
6. **Answer with citations.** The model sees only the numbered evidence. Citations to
   evidence that does not exist are removed, links are attached from the graph (never from the
   model's text), and an answer with no valid citation, or with uncited claim-sized sentences, is
   flagged. Questions
   about the graph's shape (lists, counts) also get a guarded, read-only text-to-Cypher step.

| Brief | Where |
|---|---|
| Knowledge graph of the repos | `graph/`: Repo, File, Symbol, Chunk, Job, Stage, Package nodes |
| Code and CI through a PAT, via MCP | `ingest/`, `mcp_client.py` (GitLab MCP server over stdio) |
| Filter with Cypher from NL intent | `query/intent.py`, `query/filters.py` |
| Hybrid BM25 + vector hits | `query/search.py` |
| Traverse the subgraph | `query/traverse.py` |
| Post-filter on properties | `query/postfilter.py` |
| Answer with citations to the file | `query/answer.py`, `query/evidence.py` |

## What is in the graph

The default set is four **public** GitLab.com projects in `configs/projects.txt`, chosen to
cover different shapes: a small app with a CI file, a project whose pipeline only includes a
built-in template, a multi-module Python library that generates CI pipelines, and a library of
CI templates with includes, `extends` and `needs`. Public projects keep the demo reproducible:
a reviewer can open every citation link, and no private code is stored in Neo4j or sent to an
LLM.

To cover everything your token can see, run `graphrag ingest --membership` (still public
projects only), and add `--include-private` to include private ones on purpose. With the
author's token, `--membership` found one project, a private one, which was skipped by default,
so the four public projects above are the demonstration corpus.

What is ingested, per project (all defaults can be changed in `.env`): at most 200 files of at
most 200 KB each, CI files, READMEs and source first; text-like files only. Skipped, and
counted in the ingest summary: lockfiles, vendored and build directories, minified files,
binaries, and files that look like secrets (`.env`, key and credential file names, or content
matching a known token format; see Safety and limits for what this does and does not catch).

## Setup

Requirements: Python 3.11+, Node.js (for `npx`), a GitLab.com account, a free Neo4j AuraDB
instance, and a Gemini API key (any LiteLLM model works through `LLM_MODEL`).

```bash
python -m venv .venv && source .venv/bin/activate
make install
cp .env.example .env     # then fill in the values below
```

1. **GitLab token.** GitLab.com > avatar > Edit profile > Access tokens > Add new token.
   Scopes: `read_api` and `read_repository` only. Set `GITLAB_PERSONAL_ACCESS_TOKEN` in `.env`.
2. **Neo4j AuraDB Free.** Create an instance at console.neo4j.io. Save the generated password
   immediately (it is shown once). Copy the `neo4j+s://...` URI into `NEO4J_URI`. AuraDB Free
   pauses an idle instance, so resume it in the console if connections fail.
3. **LLM key.** Create a key in Google AI Studio and set `GEMINI_API_KEY`.

`.env` is git-ignored. Never commit it.

## Run it

```bash
make probe                    # optional: list the tools the MCP server exposes
graphrag ingest               # projects in configs/projects.txt; or -p group/project
graphrag parse                # offline: symbols, CI jobs, chunks, any problems
graphrag neo4j-check          # verify the connection, create constraints and indexes
graphrag load                 # parse, embed locally, write the graph
graphrag graph-stats          # node / relationship / index counts, no secrets
```

**Ingest** reads each project through MCP at a pinned commit and writes
`data/snapshots/<project>.jsonl`, one line per file with its permalink. Downloads are cached by
git blob SHA in `.cache/`, so a second run fetches only what changed. GitLab.com's Free plan
allows 100 API requests per minute and ingestion makes about one per file, so requests are
paced to `INGEST_REQUESTS_PER_MINUTE` (default 80) and a 429 pauses all workers. A 200-file
project takes a few minutes; if a run is interrupted, re-run it. The MCP server's log is in
`.cache/mcp-server.log`.

**Parse** extracts Python symbols and imports, GitLab CI stages, jobs, `needs`, `extends` and
includes, and Markdown sections, then cuts every file into line-range chunks that carry a
permalink. `--show gitlab-ci` prints the details of files whose path contains that text.

**Load** is idempotent per project (its nodes are deleted and rewritten), so re-running after a
new commit leaves nothing stale. The first run downloads the embedding model (about 130 MB).
`--no-embed` loads without vectors; `--only <project>` reloads one project. AuraDB Free allows
200k nodes and 400k relationships; the four sample projects use a small fraction of that.

### Ask

```bash
graphrag ask "which CI jobs extend a template?" --explain
graphrag ask "how does the python library read its configuration?"
graphrag search "which CI jobs run in the test stage?" --explain   # retrieval only
graphrag serve                                                     # http://127.0.0.1:8000/docs
```

```bash
curl -s localhost:8000/ask -H 'content-type: application/json' \
  -d '{"question": "which jobs run in the test stage?", "explain": true}'
```

`--explain` prints the parsed intent, the Cypher filter and its parameters, the evidence shown
to the model, and per-stage timings. A question takes roughly 8 to 15 seconds on the free
Gemini tier, most of it the two LLM calls. The first search downloads the reranker (about
80 MB). `--no-rerank` turns it off.

### Example

```bash
graphrag ask "which CI jobs extend a template?" --explain
```

The answer ends with the sources it cited, each a permalink at the pinned commit with the line
range (this is real output, shortened to the sources block):

```text
Sources:
[1] to-be-continuous/python / templates/gitlab-ci-python.yml:1711-1725 (ci_job py-isort)
    https://gitlab.com/to-be-continuous/python/-/blob/575e72993a57943a6ae2829c79a462a896f562e4/templates/gitlab-ci-python.yml#L1711-1725
[2] to-be-continuous/python / templates/gitlab-ci-python.yml:1591-1612 (ci_job .python-test)
    https://gitlab.com/to-be-continuous/python/-/blob/575e72993a57943a6ae2829c79a462a896f562e4/templates/gitlab-ci-python.yml#L1591-1612
[3] graph query: py-unittest
    https://gitlab.com/to-be-continuous/python/-/blob/575e72993a57943a6ae2829c79a462a896f562e4/templates/gitlab-ci-python.yml#L1861-1880
[4] graph query: py-pytest
    https://gitlab.com/to-be-continuous/python/-/blob/575e72993a57943a6ae2829c79a462a896f562e4/templates/gitlab-ci-python.yml#L1881-1896
[5] graph query: py-nosetests
    https://gitlab.com/to-be-continuous/python/-/blob/575e72993a57943a6ae2829c79a462a896f562e4/templates/gitlab-ci-python.yml#L1897-1912
```

Items 3 to 5 come from the guarded graph query (the structural step), items 1 and 2 from hybrid
retrieval; the long hash in each URL is the commit the graph was built from, so the links keep
pointing at the same lines.

## Evaluate

```bash
graphrag eval --check-labels        # every expected file in eval/questions.yaml exists in the graph
graphrag eval                       # all variants, writes eval/results.md
graphrag eval -v hybrid -v full --no-answers
graphrag eval --delay 6             # space questions out if Gemini rate-limits
```

`eval/questions.yaml` holds labelled questions (code, CI, lookup and structural), each with the
files a correct answer must come from. The report is an ablation: BM25, vector, hybrid, plus
rerank, plus the Cypher filter, and the full pipeline, with Hit@1/3/k, MRR, hit rate by question
type, latency, and, for the full pipeline, how often the answer cites an expected file, has valid
citations, and cites every claim-sized sentence.

### Results

Three question sets over the four repositories; a question is a hit when one of its expected
files is in the top 8. All numbers below are from the final pipeline. The reports are in
`eval/` (`results.md`, `results-v1-rerun.md`, `results-heldout-v2.md`, and the first held-out
run, `results-heldout.md`).

| Set | What it is |
|---|---|
| Development (16) | written while building; the pipeline was tuned on it |
| Held-out v1 (14) | written from the file list before running; its first run exposed a weakness and the pipeline was changed, so it is a development set too |
| Held-out v2 (15) | written after that change, with different target files; run once, nothing changed afterwards |

**Held-out v2, the clean test**

| Variant | Hit@1 | Hit@3 | Hit@8 | MRR | Median |
|---|---|---|---|---|---|
| BM25 only | 47% | 47% | 60% | 0.49 | 0.5 s |
| Vector only | 53% | 73% | 73% | 0.62 | 0.4 s |
| Hybrid (BM25 + vector, RRF) | 47% | 67% | 87% | 0.59 | 0.6 s |
| Hybrid + cross-encoder rerank | 53% | 60% | 80% | 0.60 | 4.1 s |
| Hybrid + rerank + Cypher filter | 53% | 67% | 87% | 0.62 | 6.4 s |
| Full pipeline (intent, filter, rerank) | 60% | 80% | 93% | 0.72 | 7.9 s |

**Development set**

| Variant | Hit@1 | Hit@3 | Hit@8 | MRR | Median |
|---|---|---|---|---|---|
| BM25 only | 56% | 88% | 88% | 0.68 | 0.4 s |
| Vector only | 62% | 81% | 88% | 0.72 | 0.4 s |
| Hybrid (BM25 + vector, RRF) | 75% | 81% | 94% | 0.79 | 0.6 s |
| Hybrid + cross-encoder rerank | 81% | 81% | 94% | 0.83 | 2.9 s |
| Hybrid + rerank + Cypher filter | 50% | 88% | 94% | 0.67 | 6.6 s |
| Full pipeline (intent, filter, rerank) | 62% | 94% | 94% | 0.76 | 8.2 s |

**Full pipeline against plain hybrid search, across sets**

| Set | Hybrid Hit@1 / Hit@8 / MRR | Full pipeline Hit@1 / Hit@8 / MRR |
|---|---|---|
| Development (16) | 75% / 94% / 0.79 | 62% / 94% / 0.76 |
| Held-out v1, rerun (14) | 57% / 86% / 0.62 | 64% / 79% / 0.68 |
| Held-out v2 (15) | 47% / 87% / 0.59 | 60% / 93% / 0.72 |
| All 45 questions | 27 of 45 / 40 of 45 | 28 of 45 / 40 of 45 |

How to read this, honestly:

- **Hybrid search is a strong baseline, and the extra retrieval stages do not reliably beat it.**
  Over the 45 questions both reach the right file in the top 8 for 40 of them (89%). The full
  pipeline puts it first slightly more often on two of three sets and less often on the third.
  One question is 6 to 7 points, so these gaps are within noise.
- **Fusing BM25 and vector search beats either alone** (held-out v2: 87% against 60% and
  73% at Hit@8). BM25 is stronger on exact names, vectors on descriptions.
- **The intent, filter and graph stages earn their place on specific kinds of question**, not
  on aggregate retrieval. Structural questions ("which jobs extend a template") reach 100% only
  through them (67% in plain hybrid), and in held-out v2 the CI-scoped question was found only
  with the filter (0% to 100% for the CI type). The same stages also produce the cited answers
  and the refusals.
- **The cross-encoder reranker is not a reliable gain.** Hit@1 moved +6, -7 and +6 points on the
  three sets and Hit@8 fell on two, for 2 to 3.5 s of extra latency. `RERANK_ENABLED=false` (or
  `--no-rerank`) is a reasonable setting.
- **Answers.** In the full pipeline, citations were valid (at least one `[n]`, every `[n]` points
  at evidence that exists) for 94%, 86% and 93% of answers on the three sets; between 86% and
  100% of them cited every claim-sized sentence (mean coverage 98% to 100%); 6% to 14% were
  refused, mostly where the right file had not been retrieved. Validity and coverage are not
  support: whether the cited text actually backs each claim is **not measured**.

**Known failures.**

- `renovate.json` was never retrieved by any variant: the question says "dependency updating"
  and never names Renovate, and the file has almost no matching words.
- `runtime.txt` and `tox.ini` are found at rank 1 by plain hybrid search and lost once the filter
  stage is added. The first held-out run showed that a wrongly inferred language filter ("Python
  runtime" read as a language) could do this, and the soft scope was then down-weighted for
  lookup questions and the intent prompt tightened. The parser still returned `python` as a
  language afterwards, so the prompt rule did not stop the guess, and `runtime.txt` is still lost
  with or without the reranker. Filter and full search with the parser's rewritten query inside
  one project, plain hybrid with the raw question over the whole graph; that difference is the
  leading suspect, but it was not confirmed, so the cause is not diagnosed.
- `.gitlab-ci.py`, the library's own pipeline, is a Python script that generates the YAML. It
  is correctly tagged as Python, not CI, and only plain hybrid search finds it.
- The answer text is not graded; a hit means the right file was retrieved.

**How the held-out protocol went.** Held-out v1 was run once and showed Hit@8 of 86% and MRR
0.58 for the full pipeline against 94% and 0.80 on the development set. Its `--explain` output
confirmed one cause for one miss, the pipeline was changed in response (weight of inferred
attributes by question type: 1.0 for structural questions and 0.05 for lookups; and a rule in
the intent prompt that a topic word is not a language filter, which did not stop the parser from
guessing a language), and v1 became a development set.
Held-out v2 was then written and run once, with no change afterwards. Its set deliberately
over-represents small non-code files, so compare it with v1 overall, not by category. The
author also built the system, so these are checks against tuning to specific questions, not an
independent benchmark.

## Safety and limits

This is a local demonstration, not a production service.

**What is in place**
- **Read-only everywhere.** The PAT has read scopes only, the MCP server runs read-only, and
  every query runs in a Neo4j READ transaction. Generated Cypher is also checked: one
  statement, no writes, procedures or comments, `LIMIT` at most 200, a 10 second timeout. The
  check is a denylist, so the read-only transaction is what actually guarantees it.
- **Secrets stay out of storage.** Secret-looking file names are never downloaded. Downloaded
  content is scanned before anything is written; a file that matches is not cached or
  ingested, and only a marker (blob id and reason, no content) is kept so it is not fetched
  again. Cache entries written by an older version are purged on the next ingest.
- **The scanner is a best-effort screen, not a secret scanner.** It matches a handful of
  well-known formats (private key blocks, GitLab, GitHub, AWS, Google, Slack, Stripe and
  `sk-` style tokens). Passwords, connection strings and unusual tokens are not caught. Do not
  ingest private or regulated repositories without a proper scanner and a review.
- **The MCP server gets an allowlisted environment** (PATH, home and temp directories, proxy
  and certificate settings, npm configuration), not your whole shell environment. Name extra
  variables in `MCP_PASSTHROUGH_ENV` if a setup needs them.
- **Public projects by default.** Private ones need `--include-private`.
- **Repository text is untrusted.** The answer prompt tells the model to ignore instructions
  inside the evidence, and the citation validator still applies. This reduces prompt-injection
  risk; it does not remove it.

**What is not in place** (needed before any shared or production use)
- **The API has no authentication, rate limiting, per-repository access control, request
  logging or monitoring.** It binds to `127.0.0.1` by default and `graphrag serve` warns
  when asked to bind elsewhere. Anyone who can reach `/ask` can query everything indexed and
  spend the LLM quota, which matters most if private repositories are ingested. Errors return a
  generic 502 and keep detail in the server log.
- **No claim of semantic grounding.** Citation validity and coverage are checked; whether the
  cited text supports a statement is not.
- **Dependencies are not locked.** `pyproject.toml` sets lower bounds only. To reproduce an
  exact environment, run `pip freeze > constraints.txt` in a working virtualenv and install
  with `pip install -c constraints.txt -e ".[dev]"`.
- **Scoped BM25.** The fulltext index cannot be restricted to a scope, so a scoped query
  over-fetches (300, doubling up to 2400) and filters. In a much larger graph a very selective
  scope could still miss hits.
- **Evaluation limits.** The 16 development questions were written while building the system,
  and the soft-filter fix was a response to them. The first held-out set (14 questions) exposed
  another weakness and the pipeline was changed in response, so it is a development set too.
  The clean test is held-out v2 (15 questions), run once, with no change afterwards; see
  `docs/design.md`. The samples are
  small (one question is 6 to 7 points), the author wrote the questions and built the system, and a
  hit means the right file was retrieved, not that the answer text was graded.
- **Free-tier realities.** Gemini's free tier is rate limited and a question takes seconds.
  AuraDB Free pauses idle instances.

## Development

```bash
make check    # ruff + pytest
```

Branches follow `feat/...`, `fix/...`, `docs/...`, `chore/...`; commits follow Conventional
Commits; changes land through pull requests with CI green (Python 3.11 and 3.12).
