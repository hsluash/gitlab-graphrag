"""Guarded text-to-Cypher for questions about the graph's shape.

"Which jobs extend .python-test?" or "how many files import X?" are better answered by
following relationships than by ranking text. The model proposes one read-only Cypher
statement; this module refuses anything that is not a plain read, limits its size and runtime,
runs it in a READ transaction, and gives the model one chance to repair an error.
The result is only ever extra evidence, so a failure falls back to normal retrieval.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from gitlab_graphrag.graph.reader import GraphReader
from gitlab_graphrag.graph.rows import ALL_RELS, NODE_LABELS
from gitlab_graphrag.llm import LLM, LLMError, parse_json_object

log = logging.getLogger(__name__)

MAX_LIMIT = 200
TIMEOUT_S = 10.0
MAX_ROWS = 50

_FORBIDDEN = re.compile(
    r"\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|LOAD|FOREACH|CALL|GRANT|DENY|REVOKE|"
    r"START|STOP|TERMINATE|ALTER|RENAME|USE|SHOW|INSERT|YIELD)\b",
    re.IGNORECASE,
)
_NAMESPACES = re.compile(r"\b(apoc|db|dbms|gds|genai)\s*\.", re.IGNORECASE)
_STRING = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|`[^`]*`")
_STARTS = re.compile(r"^\s*(MATCH|OPTIONAL\s+MATCH|WITH|UNWIND)\b", re.IGNORECASE)
_LIMIT = re.compile(r"\bLIMIT\s+(\d+)", re.IGNORECASE)


class UnsafeCypher(ValueError):
    pass


def check_cypher(query: str) -> str:
    """Return the query ready to run, or raise UnsafeCypher with a reason the model can act on."""
    text = query.strip().rstrip(";").strip()
    if not text:
        raise UnsafeCypher("empty query")
    if ";" in text:
        raise UnsafeCypher("only one statement is allowed")
    if "//" in text or "/*" in text:
        raise UnsafeCypher("comments are not allowed")
    bare = _STRING.sub("''", text)  # keywords inside string literals are harmless
    if not _STARTS.match(bare):
        raise UnsafeCypher("the query must start with MATCH, OPTIONAL MATCH, WITH or UNWIND")
    if m := _FORBIDDEN.search(bare):
        raise UnsafeCypher(f"{m.group(1).upper()} is not allowed; the query must be read-only")
    if _NAMESPACES.search(bare):
        raise UnsafeCypher("procedures and function libraries are not allowed")
    if not re.search(r"\bRETURN\b", bare, re.IGNORECASE):
        raise UnsafeCypher("the query must RETURN something")
    limits = [int(n) for n in _LIMIT.findall(bare)]
    if any(n > MAX_LIMIT for n in limits):
        raise UnsafeCypher(f"LIMIT may not exceed {MAX_LIMIT}")
    if not limits:
        text += f" LIMIT {MAX_LIMIT}"
    return text


def schema_description() -> str:
    props = {
        "Repo": "project, name, web_url, commit_sha, default_branch, url",
        "File": "project, path, language, size, line_count, is_ci, url (extra label Pipeline "
        "on CI files)",
        "Symbol": "project, path, name, qualname, kind (function|method|class), signature, "
        "docstring, start_line, end_line, url",
        "Chunk": "project, path, kind, name, start_line, end_line, text, language, url",
        "Job": "project, path, name, hidden, stage, image, script, needs, extends, triggers, "
        "tags, start_line, end_line, url",
        "Stage": "project, name",
        "Package": "name, stdlib",
        "ExternalRef": "project, path, kind, target, ref_project, ref",
    }
    nodes = "\n".join(f"- ({label}) properties: {props[label]}" for label in NODE_LABELS)
    rels = "\n".join(f"- (:{s.src})-[:{s.type}]->(:{s.dst})" for s in dict.fromkeys(ALL_RELS))
    return f"NODES\n{nodes}\n\nRELATIONSHIPS\n{rels}"


SYSTEM_PROMPT = """You write one read-only Cypher query (Neo4j 5) that answers a question about \
a graph of GitLab repositories. Reply with JSON only: {{"cypher": "..."}}.

{schema}

Rules:
- Read only: MATCH / OPTIONAL MATCH / WITH / UNWIND / RETURN / ORDER BY / LIMIT. No CALL.
- Use only the labels, relationship types and properties listed above.
- Always RETURN a `url` column (the node's url property) beside names, so answers can link to \
the exact file and lines. For counts, return the count and, if sensible, a sample of urls.
- Add LIMIT (at most {max_limit}). Match names with exact equality or toLower(...) CONTAINS.
- Hidden CI jobs whose names start with "." are templates that other jobs extend.

Examples:
Q: which jobs extend .python-test?
{{"cypher": "MATCH (j:Job)-[:EXTENDS]->(t:Job) WHERE t.name = '.python-test' RETURN j.name AS job, \
j.project AS project, j.path AS path, j.url AS url LIMIT 50"}}
Q: how many python files import requests?
{{"cypher": "MATCH (f:File)-[:IMPORTS_EXTERNAL]->(p:Package {{name: 'requests'}}) RETURN \
count(f) AS files, collect(f.url)[0..5] AS sample_urls"}}
"""


def _is_link(value: object) -> bool:
    return isinstance(value, str) and value.startswith("http")


def keep_known_links(rows: list[dict], known: Callable[[str], bool]) -> tuple[list[dict], int]:
    """Remove links that do not point into the graph's repositories.

    The model writes this query, so a row could carry a literal such as
    `RETURN 'https://...' AS url`. Links shown to the user must come from the graph, so any
    http value (alone or in a list) that `known` rejects is removed; other values are kept.
    Returns the cleaned rows and how many links were removed.
    """
    dropped = 0
    cleaned: list[dict] = []
    for row in rows:
        out = {}
        for key, value in row.items():
            if _is_link(value) and not known(value):
                dropped += 1
                value = None
            elif isinstance(value, list) and any(_is_link(v) for v in value):
                kept = [v for v in value if not _is_link(v) or known(v)]
                dropped += len(value) - len(kept)
                value = kept
            out[key] = value
        cleaned.append(out)
    return cleaned, dropped


def _has_links(rows: list[dict]) -> bool:
    return any(
        _is_link(v) or (isinstance(v, list) and any(_is_link(x) for x in v))
        for row in rows
        for v in row.values()
    )


@dataclass
class StructuralResult:
    cypher: str | None = None
    rows: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class StructuralQuery:
    def __init__(self, llm: LLM, reader: GraphReader) -> None:
        self.llm, self.reader = llm, reader
        self.system = SYSTEM_PROMPT.format(schema=schema_description(), max_limit=MAX_LIMIT)

    def _known_link(self) -> Callable[[str], bool]:
        """Links into an ingested repository at its pinned commit, or the repository itself."""
        repos = self.reader.run("MATCH (r:Repo) RETURN r.web_url AS web, r.commit_sha AS sha")
        prefixes = tuple(
            f"{r['web'].rstrip('/')}/-/blob/{r['sha']}/"
            for r in repos
            if r.get("web") and r.get("sha")
        )
        exact = {r["web"].rstrip("/") for r in repos if r.get("web")}
        return lambda url: url.startswith(prefixes) or url.rstrip("/") in exact

    def _keep_graph_links(self, rows: list[dict], notes: list[str]) -> list[dict]:
        if not _has_links(rows):
            return rows
        rows, dropped = keep_known_links(rows, self._known_link())
        if dropped:
            notes.append(
                f"removed {dropped} link(s) from the graph query that are not in the graph"
            )
        return rows

    def run(self, question: str) -> StructuralResult:
        result = StructuralResult()
        prompt = question
        for attempt in (1, 2):
            try:
                raw = parse_json_object(self.llm.complete(self.system, prompt, json_mode=True))
                query = check_cypher(str(raw.get("cypher", "")))
                result.cypher = query
                rows = self.reader.run(query, timeout=TIMEOUT_S)[:MAX_ROWS]
                result.rows = self._keep_graph_links(rows, result.notes)
                return result
            except (LLMError, UnsafeCypher) as exc:
                error = str(exc)
            except Exception as exc:  # database error: syntax, timeout, unknown function
                error = f"{type(exc).__name__}: {exc}"
            result.notes.append(f"graph query attempt {attempt} failed: {error[:200]}")
            log.warning("structural query attempt %d failed: %s", attempt, error)
            prompt = (
                f"{question}\n\nYour previous query was rejected or failed: {error[:300]}\n"
                "Write a corrected query."
            )
        result.cypher = None
        return result
