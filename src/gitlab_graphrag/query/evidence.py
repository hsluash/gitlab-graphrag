"""Number the evidence the answer may cite.

Every citable item gets a number [n]; the answer model may only cite those numbers, and the
validator checks it. Links never come from the model: each number maps to a URL that was
stored in the graph at ingestion (a permalink at the pinned commit).
"""

from __future__ import annotations

from dataclasses import dataclass

from gitlab_graphrag.query.pipeline import Retrieval

CHUNK_CHARS = 1200
NODE_SCRIPT_LINES = 3
MAX_NODE_EVIDENCE = 20
MAX_ROW_EVIDENCE = 25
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

    for row in (rows or [])[:MAX_ROW_EVIDENCE]:
        number += 1
        url = next((str(v) for k, v in row.items() if k.lower() == "url" and v), None)
        items.append(Evidence(number, "row", "graph query result", row_text(row), url))
    return EvidenceSet(items, relations)
