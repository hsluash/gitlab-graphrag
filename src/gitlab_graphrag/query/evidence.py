"""Number the evidence the answer may cite.

Every citable item gets a number [n]; the answer model may only cite those numbers, and the
validator checks it. Links never come from the model: each number maps to a URL that was
stored in the graph at ingestion (a permalink at the pinned commit).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from gitlab_graphrag.query.pipeline import Retrieval

CHUNK_CHARS = 1200
NODE_SCRIPT_LINES = 3
MAX_NODE_EVIDENCE = 20
MAX_ROW_EVIDENCE = 25
MAX_SAMPLE_URLS = 5
VALUE_CHARS = 160


@dataclass
class Evidence:
    n: int
    kind: str  # chunk | node | row
    title: str
    text: str
    url: str | None = None


@dataclass
class EvidenceSet:
    items: list[Evidence]
    relations: list[str]  # "[3] -[EXTENDS]-> [5]" lines
    notes: list[str] = field(default_factory=list)  # e.g. "showing 25 of 31 graph rows"

    def by_number(self) -> dict[int, Evidence]:
        return {e.n: e for e in self.items}


def chunk_title(chunk: dict) -> str:
    name = chunk.get("name") or ""
    return (
        f"{chunk['project']} / {chunk['path']}:{chunk['start_line']}-{chunk['end_line']} "
        f"({chunk['kind']} {name})".strip()
    )


def _clip(value: object, limit: int = VALUE_CHARS) -> str:
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def node_text(node: dict) -> str:
    label = node["label"]
    bits = [f"{label} {node.get('name') or node.get('path') or node['key']}"]
    for prop in ("stage", "image", "kind", "language", "signature"):
        if node.get(prop):
            bits.append(f"{prop}={_clip(node[prop])}")
    if node.get("hidden"):
        bits.append("hidden template job")
    script = node.get("script") or []
    if script:
        bits.append("script: " + " | ".join(_clip(x, 80) for x in script[:NODE_SCRIPT_LINES]))
    return "; ".join(bits)


_NAME_KEYS = ("job", "name", "file", "symbol", "path", "project")


def row_title(row: dict) -> str:
    """A readable citation title for a graph query row: its first name-like column."""
    for key in _NAME_KEYS:
        if row.get(key):
            return f"graph query: {_clip(row[key], 80)}"
    return f"graph query: {row_text(row)[:70]}" if row else "graph query result"


def row_urls(row: dict) -> list[str]:
    """Links in a result row: a `url` column or any `*_url` / `*_urls` column (string or list).
    Aggregates like count(...) usually return a sample of urls beside the number."""
    urls: list[str] = []
    for key, value in row.items():
        if not (key.lower() == "url" or key.lower().endswith(("_url", "_urls", "urls"))):
            continue
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str) and item.startswith("http") and item not in urls:
                urls.append(item)
    return urls


def row_text(row: dict) -> str:
    return "; ".join(f"{k}={_clip(v)}" for k, v in row.items() if v is not None)


def build_evidence(retrieval: Retrieval, rows: list[dict] | None = None) -> EvidenceSet:
    items: list[Evidence] = []
    by_url: dict[str, int] = {}

    for hit in retrieval.hits:
        c = hit.chunk
        items.append(Evidence(hit.n, "chunk", chunk_title(c), c["text"][:CHUNK_CHARS], c["url"]))
        by_url[c["url"]] = hit.n

    number = len(items)
    node_ref: dict[str, int] = {}
    for key, node in retrieval.subgraph.nodes.items():
        url = node.get("url")
        if not url:
            continue
        if url in by_url:  # the node is exactly a chunk that is already evidence
            node_ref[key] = by_url[url]
        elif len([i for i in items if i.kind == "node"]) < MAX_NODE_EVIDENCE:
            number += 1
            node_ref[key] = number
            items.append(
                Evidence(
                    number, "node", f"{node['label']} {node.get('name', key)}", node_text(node), url
                )
            )

    def ref(key: str) -> str:
        if key in node_ref:
            return f"[{node_ref[key]}]"
        node = retrieval.subgraph.nodes.get(key, {})
        return f"{node.get('label', 'node')} {node.get('name') or key}"

    relations = [
        f"{ref(e.src)} -[{e.rel}]-> {ref(e.dst)}"
        for e in retrieval.subgraph.edges
        if e.src in retrieval.subgraph.nodes and e.dst in retrieval.subgraph.nodes
    ]

    # Conditions the retrieval could not meet go to the model first, so it does not present
    # closest matches as if they satisfied the question.
    notes: list[str] = list(retrieval.warnings)
    rows = rows or []
    if len(rows) > MAX_ROW_EVIDENCE:
        notes.append(
            f"The graph query returned {len(rows)} rows; only the first {MAX_ROW_EVIDENCE} are "
            "shown below, so say 'at least' when counting from them."
        )
    for row in rows[:MAX_ROW_EVIDENCE]:
        number += 1
        urls = row_urls(row)
        items.append(
            Evidence(number, "row", row_title(row), row_text(row), urls[0] if urls else None)
        )
        for extra in urls[1:MAX_SAMPLE_URLS]:  # sample links from an aggregate row
            number += 1
            items.append(
                Evidence(
                    number,
                    "row",
                    f"graph query sample: {extra.rsplit('/', 1)[-1]}",
                    f"sample of the {row_title(row)} result",
                    extra,
                )
            )
    return EvidenceSet(items, relations, notes)
