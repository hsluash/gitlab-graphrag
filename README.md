# gitlab-graphrag

A knowledge graph and GraphRAG assistant over GitLab repositories. It ingests code and CI
configuration through an MCP server, stores them in Neo4j, and answers natural-language
questions with citations that link to the exact file and lines.

Status: **M0 - scaffold and MCP spike.** See `docs/design.md` for the architecture and the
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

## Development

```bash
make check    # ruff + pytest
```

Branches follow `feat/...`, `fix/...`, `docs/...`, `chore/...`; commits follow Conventional
Commits; changes land through pull requests with CI green.
