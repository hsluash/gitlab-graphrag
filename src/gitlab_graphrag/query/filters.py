"""Compile an Intent into a parameterised, read-only Cypher filter.

The compiler only ever emits fixed clause templates; every user- or model-derived value is a
parameter. It returns the keys of the chunks that satisfy the structural part of the intent,
so hybrid search can be restricted to them.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from gitlab_graphrag.query.intent import Intent

MAX_CANDIDATES = 5000


@dataclass
class CompiledFilter:
    cypher: str
    params: dict = field(default_factory=dict)


def has_soft_scope(intent: Intent) -> bool:
    """Whether the intent carries attributes the parser may have guessed (see compile_filter)."""
    return bool(
        intent.languages or intent.path_contains or intent.chunk_kinds or intent.ci_only is not None
    )


def compile_filter(intent: Intent, *, hard_only: bool = False) -> CompiledFilter | None:
    """None when there is nothing to scope by (search everything).

    Names the user spelled out (projects, symbols, jobs, stages) are hard conditions. Languages,
    chunk kinds, path fragments and ci_only are often inferred from the topic ("pages" -> CI),
    and a wrong guess would exclude the answer, so they are "soft": with hard_only=True they are
    left out and the pipeline uses them to boost rather than to exclude.
    """
    clauses: list[str] = []
    params: dict = {}

    if intent.projects:
        clauses.append("c.project IN $projects")
        params["projects"] = intent.projects
    if intent.languages and not hard_only:
        clauses.append("c.language IN $languages")
        params["languages"] = intent.languages
    if intent.chunk_kinds and not hard_only:
        clauses.append("c.kind IN $kinds")
        params["kinds"] = intent.chunk_kinds
    if intent.path_contains and not hard_only:
        clauses.append("any(p IN $path_contains WHERE toLower(c.path) CONTAINS toLower(p))")
        params["path_contains"] = intent.path_contains
    if intent.symbol_names:
        clauses.append(
            "(toLower(c.name) IN $symbols OR toLower(coalesce(c.symbol, '')) IN $symbols)"
        )
        params["symbols"] = [s.lower() for s in intent.symbol_names]
    if intent.job_names:
        clauses.append("toLower(coalesce(c.job, '')) IN $jobs")
        params["jobs"] = [j.lower() for j in intent.job_names]
    if intent.stages:
        clauses.append(
            "EXISTS { MATCH (j:Job {project: c.project, path: c.path, name: c.job}) "
            "WHERE j.stage IN $stages }"
        )
        params["stages"] = intent.stages
    if intent.ci_only is not None and not hard_only:
        clauses.append(
            "EXISTS { MATCH (f:File {key: c.project + '|' + c.path}) WHERE f.is_ci = $ci_only }"
        )
        params["ci_only"] = intent.ci_only

    if not clauses:
        return None
    cypher = (
        "MATCH (c:Chunk) WHERE "
        + " AND ".join(clauses)
        + f" RETURN c.key AS key LIMIT {MAX_CANDIDATES}"
    )
    return CompiledFilter(cypher, params)
