"""Post-filter hits and their neighbours on node properties named in the intent.

Cypher pre-filtering narrows the search to the right region of the graph. This step applies
property conditions ("jobs in the test stage", "using a python image") to what was actually
retrieved, including nodes reached by traversal, which the pre-filter never saw.
"""

from __future__ import annotations

from gitlab_graphrag.query.intent import FILTERABLE, PropertyFilter
from gitlab_graphrag.query.traverse import Subgraph


def _norm(value: object) -> object:
    if isinstance(value, str):
        low = value.strip().lower()
        return {"true": True, "false": False}.get(low, low)
    return value


def _matches(actual: object, flt: PropertyFilter) -> bool:
    if actual is None:
        return flt.op == "not_eq"
    wanted = _norm(flt.value)
    candidates = actual if isinstance(actual, list) else [actual]
    values = [_norm(v) for v in candidates]
    if flt.op == "contains":
        return any(isinstance(v, str) and isinstance(wanted, str) and wanted in v for v in values)
    equal = any(v == wanted for v in values)
    return equal if flt.op == "eq" else not equal


def has_property(label: str, prop: str) -> bool:
    return prop in FILTERABLE.get(label, ())


def hit_passes(chunk: dict, owner: dict | None, filters: list[PropertyFilter]) -> bool:
    """A hit is the chunk plus its owner node. Each filter must be satisfiable by one of them;
    if neither carries the property, the hit is not the kind of thing the user asked for."""
    entities = [("Chunk", chunk)] + ([(owner["label"], owner)] if owner else [])
    for flt in filters:
        judged = [props for label, props in entities if has_property(label, flt.property)]
        if not any(_matches(props.get(flt.property), flt) for props in judged):
            return False
    return True


def apply_to_neighbors(graph: Subgraph, protected: set[str], filters: list[PropertyFilter]) -> None:
    """Drop neighbour nodes (not the hits' owners) that fail a filter their label supports."""
    if not filters:
        return
    removed = set()
    for key, node in graph.nodes.items():
        if key in protected:
            continue
        for flt in filters:
            if has_property(node["label"], flt.property) and not _matches(
                node.get(flt.property), flt
            ):
                removed.add(key)
                break
    for key in removed:
        del graph.nodes[key]
    graph.edges[:] = [e for e in graph.edges if e.src not in removed and e.dst not in removed]
