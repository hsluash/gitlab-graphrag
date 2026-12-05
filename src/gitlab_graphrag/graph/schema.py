"""Constraints and indexes. All statements are idempotent (IF NOT EXISTS)."""

from __future__ import annotations

from gitlab_graphrag.graph.rows import NODE_LABELS

FULLTEXT_INDEX = "chunk_fulltext"
VECTOR_INDEX = "chunk_embedding"

# Properties the Cypher filter compiler will constrain on, so lookups stay index-backed.
_RANGE_INDEXES = {
    "File": ("project", "path", "language", "is_ci"),
    "Symbol": ("project", "name", "kind"),
    "Chunk": ("project", "kind", "language"),
    "Job": ("project", "name", "stage"),
    "Stage": ("project", "name"),
    "ExternalRef": ("project", "ref_project"),
    "Repo": ("name",),
}


def schema_statements(embedding_dim: int) -> list[str]:
    statements = [
        f"CREATE CONSTRAINT {label.lower()}_key IF NOT EXISTS "
        f"FOR (n:{label}) REQUIRE n.key IS UNIQUE"
        for label in NODE_LABELS
    ]
    for label, props in _RANGE_INDEXES.items():
        for prop in props:
            statements.append(
                f"CREATE INDEX {label.lower()}_{prop} IF NOT EXISTS FOR (n:{label}) ON (n.{prop})"
            )
    statements.append(
        f"CREATE FULLTEXT INDEX {FULLTEXT_INDEX} IF NOT EXISTS "
        "FOR (c:Chunk) ON EACH [c.search_text]"
    )
    statements.append(
        f"CREATE VECTOR INDEX {VECTOR_INDEX} IF NOT EXISTS FOR (c:Chunk) ON (c.embedding) "
        f"OPTIONS {{indexConfig: {{`vector.dimensions`: {int(embedding_dim)}, "
        "`vector.similarity_function`: 'cosine'}}"
    )
    return statements
