# gitlab-graphrag

A knowledge graph and GraphRAG assistant over GitLab repositories. It ingests code and CI
configuration through an MCP server, stores them in Neo4j, and answers natural-language
questions with citations that link to the exact file and lines.

Status: **M4 - evaluation.** See `docs/design.md` for the architecture and the
reasons behind each choice.

## Setup

Requirements: Python 3.11+, Node.js (for `npx`), a GitLab.com account, a free Neo4j AuraDB
instance, and a Gemini API key.

```bash
python -m venv .venv && source .venv/bin/activate
make install
cp .env.example .env     # then fill in the values below
```

### 1. GitLab token
GitLab.com > avatar > Edit profile > Access tokens > Add new token. Scopes: `read_api` and
`read_repository` only. Put it in `.env` as `GITLAB_PERSONAL_ACCESS_TOKEN`. Never commit it.

### 2. Neo4j AuraDB Free
Create a free instance at console.neo4j.io. Save the generated password immediately (it is
shown once). Copy the `neo4j+s://...` URI into `NEO4J_URI`.

### 3. LLM key
Create a key in Google AI Studio and set `GEMINI_API_KEY`.

## M0 check: which tools does the MCP server expose?

```bash
make probe
graphrag mcp-probe --call list_projects --args '{"membership": true, "per_page": 5}'
```

The tool names printed here decide how the ingester is written in the next milestone.

## Ingest repositories

```bash
graphrag ingest                       # projects listed in configs/projects.txt
graphrag ingest -p group/project      # or name projects explicitly
```

This reads each project through MCP at a pinned commit and writes
`data/snapshots/<project>.jsonl` (one line per file, with a permalink for citations).
Downloads are cached by git blob SHA in `.cache/`, so a second run only fetches what changed.

Rate limits: GitLab.com's Free plan allows 100 API requests per minute per user, and ingestion
makes about one request per file. Requests are paced to `INGEST_REQUESTS_PER_MINUTE` (default
80), a 429 pauses all workers, and progress is printed. A project of 200 files therefore takes
a few minutes. If a run is interrupted, re-run it: downloaded files are cached, so it resumes.
The MCP server's own log is written to `.cache/mcp-server.log`.

Safety defaults:
- **Public projects only.** Private code would be stored in Neo4j and sent to the LLM, and its
  citation links would not open for a reviewer. `--include-private` overrides this on purpose.
- **Secret-looking files are never ingested**: `.env`, keys, credentials, and any file whose
  content contains a private key or an access token.
- `--membership` also ingests every project your token can see (still public-only unless
  combined with `--include-private`).

## Parse

```bash
graphrag parse                      # symbols, CI jobs, chunks and any problems per project
graphrag parse --show gitlab-ci     # details of files whose path contains this text
```

Parsing reads the snapshots offline (no GitLab, no network). It extracts Python symbols and
imports, GitLab CI stages/jobs/`needs`/`extends`/includes, and Markdown sections, and cuts every
file into line-range chunks that carry a permalink. Imports and CI includes that point at files
in the same repository are resolved; anything else is recorded as external.

## Load the graph into Neo4j

```bash
graphrag neo4j-check      # verifies the connection, creates constraints and indexes
graphrag load             # parses snapshots, embeds chunks locally, writes the graph
graphrag graph-stats      # node / relationship / index counts, no secrets in the output
```

The first `load` downloads the embedding model (about 130 MB) once. `--no-embed` loads the
graph without vectors, `--only <project>` reloads a single project. Loads are idempotent per
project: its nodes are deleted and rewritten, so re-running after a new commit leaves nothing
stale. AuraDB Free allows 200k nodes and 400k relationships; the four sample projects use a
small fraction of that.

## Search (retrieval only)

```bash
graphrag search "which CI jobs extend a template and run in the test stage?" --explain
graphrag search "how does the library read its configuration?" --no-rerank
```

Prints the hits with `file:lines` and a GitLab permalink at the pinned commit, plus the
traversed subgraph. `--explain` shows the parsed intent, the Cypher filter and its parameters,
and per-stage timings. The first run downloads the reranker (about 80 MB).
Answer generation with citations is the next milestone.

## Ask a question

```bash
graphrag ask "which CI jobs extend a template?" --explain
graphrag ask "how does the python library read its configuration?"
graphrag serve                     # HTTP API on http://127.0.0.1:8000, docs at /docs
```

```bash
curl -s localhost:8000/ask -H 'content-type: application/json' \
  -d '{"question": "which jobs run in the test stage?", "explain": true}'
```

Answers cite their evidence as `[n]`; each number maps to a GitLab permalink at the pinned
commit (file and line range). Citations to evidence that does not exist are removed, and an
answer with no valid citation is flagged as not grounded.

## Evaluate

```bash
graphrag eval --check-labels        # every expected file in eval/questions.yaml exists in the graph
graphrag eval                       # all variants, writes eval/results.md
graphrag eval -v hybrid -v full --no-answers
```

`eval/questions.yaml` holds labelled questions (code, CI, lookup and structural), each with the
files a correct answer must come from. The report is an ablation: BM25, vector, hybrid, plus
rerank, plus the Cypher filter, and the full pipeline, with Hit@1/3/k, MRR, hit rate by question
type, latency, and, for the full pipeline, how often the answer cites an expected file and is
grounded. The free Gemini tier is rate limited, so questions are spaced by `--delay`.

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

In the full pipeline, 94% of answers were grounded (every `[n]` resolves to evidence), 88% cited
an expected file, and one question was refused.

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

## Development

```bash
make check    # ruff + pytest
```

Branches follow `feat/...`, `fix/...`, `docs/...`, `chore/...`; commits follow Conventional
Commits; changes land through pull requests with CI green.
