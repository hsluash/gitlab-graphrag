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

16 labelled questions over four public repositories; a question is a hit when one of its
expected files is in the top 8 (`eval/results.md` has the full report, including the rank per
question).

| Variant | Hit@1 | Hit@3 | Hit@8 | MRR | Median |
|---|---|---|---|---|---|
| BM25 only | 56% | 88% | 88% | 0.68 | 0.4 s |
| Vector only | 62% | 81% | 88% | 0.72 | 0.4 s |
| Hybrid (BM25 + vector, RRF) | 75% | 81% | 94% | 0.79 | 0.5 s |
| Hybrid + cross-encoder rerank | 81% | 81% | 94% | 0.83 | 2.8 s |
| Full pipeline (intent, filter, rerank) | 69% | 94% | 94% | 0.80 | 7.7 s |

In the full pipeline, 94% of answers had **valid citations** (at least one `[n]`, and every
`[n]` points at evidence that exists) and 88% cited an expected file; one question was refused.
Validity is not support: it does not show that the cited text backs the statement, or that
every statement is cited. The evaluation now also reports citation coverage (the share of
claim-sized sentences that carry a citation); that figure comes with the next `graphrag eval`
run. Whether the cited evidence actually supports each claim is **not measured**: it needs a
human read or a separate judge, and neither has been done.

What the ablation shows:

- Fusing BM25 and vector search beats either alone (94% against 88% at Hit@8). BM25 is stronger
  on exact names, vectors on descriptions.
- The Cypher filter matters for structural questions ("which jobs extend a template"), which go
  from 67% to 100%. On lookup questions it can move the right file from rank 1 to 2 or 3.
- The first run showed the filter lowering Hit@8 from 94% to 75%, because attributes the parser
  guessed (CI only, language, chunk kind) excluded the answer. Those are now soft: they boost
  matching chunks and cannot exclude. The reranker's order is likewise fused with the retrieval
  order instead of replacing it. See `docs/design.md`.

Limits to keep in mind. There are 16 questions, so one question is 6 points and gaps of one or
two questions are ties. I wrote the questions after exploring these repositories, and the soft
filter was a response to this same set, so the numbers are partly in-sample. A hit means the right
file was retrieved; it does not grade the wording of the answer. One known miss: the library's own
pipeline is defined in `.gitlab-ci.py`, a Python script that generates the YAML. It is correctly
tagged as Python, not CI, and the reranker scores it poorly against "CI pipeline", so only plain
hybrid search finds it.

### Held-out results

`eval/heldout.yaml` has 14 further questions, written from the list of file paths alone before
the system was run on them, and run once with no changes afterwards (`eval/results-heldout.md`
has the full report).

| Variant | Hit@1 | Hit@3 | Hit@8 | MRR |
|---|---|---|---|---|
| BM25 only | 36% | 50% | 64% | 0.45 |
| Vector only | 57% | 71% | 86% | 0.67 |
| Hybrid (BM25 + vector, RRF) | 57% | 57% | 86% | 0.62 |
| Hybrid + cross-encoder rerank | 50% | 57% | 79% | 0.56 |
| Full pipeline | 50% | 57% | 86% | 0.58 |

Compared with the development set (Hit@8 94%, MRR 0.80 for the full pipeline), retrieval is
weaker on unseen questions, as expected. One question is 7 points here, so read the gaps loosely.

- **Code questions hold up:** 100% Hit@8 for hybrid and for the full pipeline. The CI question
  is found by every variant.
- **Lookup questions are the weak spot** (60% for the full pipeline), where the answer lives in
  a small or non-code file. `renovate.json` is never retrieved by any variant: the question
  says "dependency updating" and the file has almost no matching words. `runtime.txt` is rank 1
  in hybrid but missing once the Cypher filter is applied. `--explain` shows why: the parser
  read "Python" in "Python runtime version" as a language filter (`python`, `yaml`), and the
  chunks that fit it, which appear in both the scoped and the broad ranking, outscored a file
  that is only rank 1 in the broad one. So the soft scope still lets a wrong guess push the
  right file out of the top 8; it no longer excludes it outright. The answer step then
  refused rather than guess a version, which is the intended failure mode.
- **Two development-set conclusions did not replicate.** Vector alone beats hybrid on MRR here
  (0.67 against 0.62), and the cross-encoder lowers Hit@1 and MRR where it raised them on the
  development set. Across both sets it is roughly neutral for about 2.5 s extra, so treat it
  as optional (`RERANK_ENABLED=false`, or `--no-rerank`).
- **Answers:** 86% have valid citations, 82% cite every claim-sized sentence, mean citation
  coverage is 92%, and 14% were refused, most likely the two questions whose files were not
  retrieved; refusing is the intended behaviour when the evidence lacks the answer.

**What changed afterwards, and what that does to this set.** The `runtime.txt` miss showed that
the soft scope could still outrank the best broad hit. In response, inferred attributes are now
weighted by question type (full weight for structural questions, a small nudge of 0.05 for
lookups, so they only reorder neighbouring ranks), and the intent prompt no longer lets a
topic word such as "Python runtime" become a language filter. Because the pipeline was
changed in response to these 14 questions, they are now a second development set. The clean
test is `eval/heldout_v2.yaml`: 15 new questions, written from the file list with different
target files, run once with no tuning afterwards:

```bash
graphrag eval --check-labels --questions eval/heldout_v2.yaml
graphrag eval --questions eval/heldout_v2.yaml --out eval/results-heldout-v2.md
```

It deliberately over-represents small, non-code files (policies, configs, templates), the weak
spot found above, so compare it with the first held-out run as a whole, not category by
category. Its results are not reported here until it has been run.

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
  The clean test is held-out v2 (15 questions), run once; see `docs/design.md`. The samples are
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
