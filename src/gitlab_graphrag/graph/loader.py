"""Write graph rows to Neo4j.

Design points:
- Labels and relationship types are interpolated into Cypher, so they only ever come from the
  whitelists in rows.py; all values travel as parameters.
- Loads are idempotent per project: the project's nodes are deleted, then re-created, so a
  re-run after a new commit never leaves stale files behind.
- Writes go through `execute_write`, which retries transient errors, in batches that fit
  comfortably in the free tier's memory.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from gitlab_graphrag.config import Settings
from gitlab_graphrag.graph.rows import ALL_RELS, NODE_LABELS, PROJECT_LABELS, GraphRows, RelSpec
from gitlab_graphrag.graph.schema import schema_statements

DELETE_BATCH = 1000


def connect_driver(settings: Settings):
    """Create a Neo4j driver from settings, with a clear message when they are missing."""
    from neo4j import GraphDatabase

    password = settings.neo4j_password.get_secret_value()
    if not settings.neo4j_uri or not password:
        raise ValueError(
            "NEO4J_URI and NEO4J_PASSWORD must be set in .env "
            "(AuraDB console -> your instance -> connection details)."
        )
    # Server notifications (deprecation hints, "property does not exist" for properties that
    # are legitimately absent) would otherwise be logged on every query.
    return GraphDatabase.driver(
        settings.neo4j_uri,
        auth=(settings.neo4j_user, password),
        notifications_min_severity="OFF",
    )


def chunked(items: list, size: int):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def node_statement(label: str) -> str:
    assert label in NODE_LABELS
    return f"UNWIND $rows AS row MERGE (n:{label} {{key: row.key}}) SET n += row.props"


def rel_statement(spec: RelSpec) -> str:
    assert spec in ALL_RELS
    return (
        f"UNWIND $rows AS row "
        f"MATCH (a:{spec.src} {{key: row.from}}) MATCH (b:{spec.dst} {{key: row.to}}) "
        f"MERGE (a)-[r:{spec.type}]->(b) SET r += row.props"
    )


EMBEDDING_STATEMENT = (
    "UNWIND $rows AS row MATCH (c:Chunk {key: row.key}) "
    "CALL db.create.setNodeVectorProperty(c, 'embedding', row.embedding)"
)
PIPELINE_LABEL_STATEMENT = "MATCH (f:File {project: $project}) WHERE f.is_ci SET f:Pipeline"
LINK_EXTERNAL_STATEMENT = (
    "MATCH (e:ExternalRef) WHERE e.ref_project IS NOT NULL "
    "MATCH (r:Repo {project: e.ref_project}) MERGE (e)-[:REFERS_TO]->(r)"
)
ORPHAN_PACKAGES_STATEMENT = "MATCH (p:Package) WHERE NOT (p)--() DELETE p"


class GraphLoader:
    def __init__(
        self,
        driver: Any,
        database: str = "",
        embedding_dim: int = 384,
        batch_size: int = 500,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self.driver = driver
        self.database = database
        self.embedding_dim = embedding_dim
        self.batch_size = batch_size
        self._progress = progress or (lambda _msg: None)

    def _session(self):
        # An empty name selects the server's home database.
        return self.driver.session(database=self.database or None)

    # -- schema -------------------------------------------------------------------------
    def ensure_schema(self) -> int:
        statements = schema_statements(self.embedding_dim)
        with self._session() as session:
            for statement in statements:
                session.run(statement).consume()
            session.run("CALL db.awaitIndexes(300)").consume()
        return len(statements)

    # -- load ---------------------------------------------------------------------------
    def delete_project(self, project: str) -> int:
        """Delete everything belonging to one project, in batches; returns nodes deleted."""
        total = 0
        with self._session() as session:
            for label in PROJECT_LABELS:
                query = (
                    f"MATCH (n:{label} {{project: $project}}) WITH n LIMIT {DELETE_BATCH} "
                    "DETACH DELETE n RETURN count(*) AS deleted"
                )
                while True:
                    record = session.execute_write(
                        lambda tx, q=query: tx.run(q, project=project).single()
                    )
                    deleted = record["deleted"] if record else 0
                    total += deleted
                    if deleted < DELETE_BATCH:
                        break
            session.execute_write(lambda tx: tx.run(ORPHAN_PACKAGES_STATEMENT).consume())
        return total

    def load_project(
        self,
        project: str,
        rows: GraphRows,
        embeddings: Mapping[str, list[float]] | None = None,
    ) -> dict[str, int]:
        self.delete_project(project)
        with self._session() as session:
            for label in NODE_LABELS:
                self._write(session, node_statement(label), rows.node_rows(label), label)
            for spec in ALL_RELS:
                self._write(session, rel_statement(spec), rows.rel_rows(spec), spec.type)
            session.execute_write(
                lambda tx: tx.run(PIPELINE_LABEL_STATEMENT, project=project).consume()
            )
            if embeddings:
                vectors = [{"key": k, "embedding": v} for k, v in embeddings.items()]
                self._write(session, EMBEDDING_STATEMENT, vectors, "embeddings")
        return rows.counts()

    def link_external_refs(self) -> None:
        """Connect CI includes of other projects to those projects when both are loaded."""
        with self._session() as session:
            session.execute_write(lambda tx: tx.run(LINK_EXTERNAL_STATEMENT).consume())

    def _write(self, session: Any, statement: str, rows: list[dict], what: str) -> None:
        if not rows:
            return
        for batch in chunked(rows, self.batch_size):
            session.execute_write(lambda tx, b=batch: tx.run(statement, rows=b).consume())
        self._progress(f"  wrote {len(rows)} {what}")

    # -- inspection ---------------------------------------------------------------------
    def server_info(self) -> dict[str, str]:
        with self._session() as session:
            record = session.run(
                "CALL dbms.components() YIELD name, versions, edition "
                "RETURN name, versions[0] AS version, edition"
            ).single()
        return dict(record) if record else {}

    def stats(self) -> dict[str, Any]:
        with self._session() as session:
            labels = session.run(
                "MATCH (n) UNWIND labels(n) AS label RETURN label, count(*) AS count ORDER BY label"
            ).data()
            rels = session.run(
                "MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS count ORDER BY type"
            ).data()
            indexes = session.run(
                "SHOW INDEXES YIELD name, type, state WHERE type IN ['FULLTEXT', 'VECTOR'] "
                "RETURN name, type, state ORDER BY name"
            ).data()
            missing = session.run(
                "MATCH (c:Chunk) WHERE c.embedding IS NULL RETURN count(c) AS missing"
            ).single()
            repos = session.run(
                "MATCH (r:Repo) OPTIONAL MATCH (r)-[:CONTAINS]->(f:File) "
                "RETURN r.project AS project, substring(r.commit_sha, 0, 8) AS commit, "
                "count(f) AS files ORDER BY project"
            ).data()
        return {
            "labels": labels,
            "relationships": rels,
            "indexes": indexes,
            "chunks_without_embedding": missing["missing"] if missing else 0,
            "repos": repos,
        }
