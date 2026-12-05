"""Expand hits into a small subgraph along whitelisted relationships.

Each hit chunk is mapped to its owner (the Symbol or Job it covers, else its File). From the
owners we follow only the relationships the intent asked for, one hop, capped, so the context
stays focused and the response size is bounded.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from gitlab_graphrag.graph.reader import GraphReader
from gitlab_graphrag.graph.rows import NODE_LABELS
from gitlab_graphrag.query.intent import EXPANDABLE

MAX_NEIGHBORS_PER_SEED = 10
MAX_ROWS = 500

NODE_PROJECTION = (
    "{.key, .name, .path, .project, .url, .stage, .image, .kind, .language, .hidden, "
    ".start_line, .end_line, .script, .is_ci, .stdlib, .target, .ref_project, .qualname, "
    ".signature, .triggers, .environment, .tags}"
)


@dataclass(frozen=True)
class Edge:
    src: str
    rel: str
    dst: str


@dataclass
class Subgraph:
    nodes: dict[str, dict] = field(default_factory=dict)  # key -> props incl. "label"
    edges: list[Edge] = field(default_factory=list)
    owner_of: dict[str, str] = field(default_factory=dict)  # chunk key -> owner node key


def _label(labels: list[str]) -> str:
    return next((label for label in NODE_LABELS if label in labels), labels[0] if labels else "?")


def _node(props: dict, labels: list[str]) -> dict:
    return {**{k: v for k, v in props.items() if v is not None}, "label": _label(labels)}


def expand(reader: GraphReader, chunk_keys: list[str], relations: list[str]) -> Subgraph:
    graph = Subgraph()
    if not chunk_keys:
        return graph
    rels = [r for r in relations if r in EXPANDABLE]

    owners = reader.run(
        "MATCH (c:Chunk) WHERE c.key IN $keys "
        "OPTIONAL MATCH (o)-[:HAS_CHUNK]->(c) WHERE o:Symbol OR o:Job "
        "OPTIONAL MATCH (f:File {key: c.project + '|' + c.path}) "
        "RETURN c.key AS chunk, coalesce(o.key, f.key) AS owner, "
        "CASE WHEN o IS NOT NULL THEN labels(o)[0] ELSE 'File' END AS label",
        keys=chunk_keys,
    )
    by_label: dict[str, list[str]] = {}
    for row in owners:
        if row["owner"] is None:
            continue
        graph.owner_of[row["chunk"]] = row["owner"]
        by_label.setdefault(row["label"], []).append(row["owner"])

    for label, keys in by_label.items():
        if label not in NODE_LABELS:  # labels are interpolated below; whitelist them
            continue
        unique = sorted(set(keys))
        for row in reader.run(
            f"MATCH (s:{label}) WHERE s.key IN $keys "
            f"RETURN s {NODE_PROJECTION} AS node, labels(s) AS labels",
            keys=unique,
        ):
            graph.nodes[row["node"]["key"]] = _node(row["node"], row["labels"])
        if not rels:
            continue
        taken: dict[str, int] = {}
        for row in reader.run(
            f"MATCH (s:{label}) WHERE s.key IN $keys MATCH (s)-[r]-(n) WHERE type(r) IN $rels "
            f"RETURN s.key AS seed, type(r) AS rel, startNode(r) = s AS outgoing, "
            f"labels(n) AS labels, n {NODE_PROJECTION} AS node LIMIT {MAX_ROWS}",
            keys=unique,
            rels=rels,
        ):
            seed = row["seed"]
            if taken.get(seed, 0) >= MAX_NEIGHBORS_PER_SEED:
                continue
            taken[seed] = taken.get(seed, 0) + 1
            node = row["node"]
            graph.nodes.setdefault(node["key"], _node(node, row["labels"]))
            a, b = (seed, node["key"]) if row["outgoing"] else (node["key"], seed)
            edge = Edge(a, row["rel"], b)
            if edge not in graph.edges:
                graph.edges.append(edge)
    return graph
