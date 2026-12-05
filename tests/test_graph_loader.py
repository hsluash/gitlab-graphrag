import re

import pytest

from gitlab_graphrag.graph import rows as r
from gitlab_graphrag.graph.embed import embed_in_batches, embedding_text
from gitlab_graphrag.graph.loader import GraphLoader, chunked, node_statement, rel_statement
from gitlab_graphrag.graph.schema import FULLTEXT_INDEX, VECTOR_INDEX, schema_statements


class FakeResult:
    def __init__(self, data):
        self._data = data

    def single(self):
        return self._data[0] if self._data else None

    def data(self):
        return self._data

    def consume(self):
        return None


class FakeSession:
    def __init__(self, log, responder):
        self.log, self.responder = log, responder

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, query, params=None, **kwargs):
        self.log.append((query, {**(params or {}), **kwargs}))
        return FakeResult(self.responder(query))

    def execute_write(self, fn):
        return fn(self)


class FakeDriver:
    def __init__(self, responder=lambda q: []):
        self.log, self.responder = [], responder

    def session(self, database=None):
        return FakeSession(self.log, self.responder)

    def queries(self):
        return [q for q, _ in self.log]


def small_rows():
    rows = r.GraphRows()
    rows.add_node("Repo", "g/p", project="g/p")
    rows.add_node("File", "g/p|a.py", project="g/p", is_ci=False)
    rows.add_rel(r.CONTAINS, "g/p", "g/p|a.py")
    return rows


def test_schema_has_key_constraint_per_label_and_both_search_indexes():
    statements = "\n".join(schema_statements(384))
    for label in r.NODE_LABELS:
        assert f"FOR (n:{label}) REQUIRE n.key IS UNIQUE" in statements
    assert f"CREATE FULLTEXT INDEX {FULLTEXT_INDEX}" in statements
    assert f"CREATE VECTOR INDEX {VECTOR_INDEX}" in statements
    assert "`vector.dimensions`: 384" in statements
    assert all("IF NOT EXISTS" in s for s in schema_statements(384))


def test_statements_only_use_whitelisted_labels():
    for label in r.NODE_LABELS:
        assert node_statement(label).count(label) == 1
    for spec in r.ALL_RELS:
        assert re.search(rf"\[r:{spec.type}\]", rel_statement(spec))
    with pytest.raises(AssertionError):
        node_statement("Evil) DETACH DELETE (x")
    with pytest.raises(AssertionError):
        rel_statement(r.RelSpec("X", "File", "File"))


def test_load_deletes_then_writes_nodes_then_rels_and_uses_parameters():
    driver = FakeDriver()
    GraphLoader(driver).load_project("g/p", small_rows())
    queries = driver.queries()
    first_write = next(i for i, q in enumerate(queries) if q.startswith("UNWIND"))
    assert all("DETACH DELETE" in q or "DELETE p" in q for q in queries[:first_write])
    node_idx = next(i for i, q in enumerate(queries) if "MERGE (n:File" in q)
    rel_idx = next(i for i, q in enumerate(queries) if "MERGE (a)-[r:CONTAINS]" in q)
    assert node_idx < rel_idx
    assert any("SET f:Pipeline" in q for q in queries)
    # values never appear in query text
    assert not any("a.py" in q for q in queries)
    params = next(p for q, p in driver.log if "MERGE (n:File" in q)
    assert params["rows"][0] == {
        "key": "g/p|a.py",
        "props": {"key": "g/p|a.py", "project": "g/p", "is_ci": False},
    }


def test_delete_loops_until_a_short_batch():
    answers = iter([{"deleted": 1000}, {"deleted": 3}])

    def responder(query):
        if "DETACH DELETE n" in query and "MATCH (n:Repo" in query:
            return [next(answers)]
        return [{"deleted": 0}] if "DETACH DELETE n" in query else []

    driver = FakeDriver(responder)
    assert GraphLoader(driver).delete_project("g/p") == 1003


def test_embeddings_are_written_via_vector_procedure():
    driver = FakeDriver()
    GraphLoader(driver).load_project("g/p", small_rows(), {"c1": [0.1, 0.2]})
    query, params = next((q, p) for q, p in driver.log if "setNodeVectorProperty" in q)
    assert params["rows"] == [{"key": "c1", "embedding": [0.1, 0.2]}]


def test_batches_split_large_loads():
    rows = r.GraphRows()
    for i in range(7):
        rows.add_node("File", f"k{i}", project="p")
    driver = FakeDriver()
    GraphLoader(driver, batch_size=3).load_project("p", rows)
    batches = [p["rows"] for q, p in driver.log if "MERGE (n:File" in q]
    assert [len(b) for b in batches] == [3, 3, 1]


def test_chunked_and_embed_in_batches():
    assert list(chunked([1, 2, 3, 4, 5], 2)) == [[1, 2], [3, 4], [5]]

    class Dummy:
        dim = 2

        def embed(self, texts):
            return [[float(len(t)), 0.0] for t in texts]

    seen = []
    out = embed_in_batches(
        Dummy(), ["a", "bb", "ccc"], batch_size=2, progress=lambda d, t: seen.append((d, t))
    )
    assert out == [[1.0, 0.0], [2.0, 0.0], [3.0, 0.0]]
    assert seen == [(2, 3), (3, 3)]


def test_embedding_text_is_bounded_and_carries_location():
    text = embedding_text("src/x.py", "run", "y" * 5000)
    assert text.startswith("src/x.py - run\n") and len(text) == 2000


def test_stats_collects_counts_from_the_database():
    def responder(query):
        if "RETURN label" in query:
            return [{"label": "File", "count": 2}]
        if "RETURN type(r)" in query:
            return [{"type": "CONTAINS", "count": 2}]
        if "SHOW INDEXES" in query:
            return [{"name": "chunk_fulltext", "type": "FULLTEXT", "state": "ONLINE"}]
        if "missing" in query:
            return [{"missing": 0}]
        return [{"project": "g/p", "commit": "abcdef12", "files": 2}]

    stats = GraphLoader(FakeDriver(responder)).stats()
    assert stats["labels"][0]["count"] == 2
    assert stats["chunks_without_embedding"] == 0
    assert stats["repos"][0]["project"] == "g/p"


def test_empty_database_name_selects_the_home_database():
    seen = []

    class Recording(FakeDriver):
        def session(self, database=None):
            seen.append(database)
            return super().session(database)

    GraphLoader(Recording()).stats()
    GraphLoader(Recording(), database="ab12cd34").stats()
    assert seen == [None, "ab12cd34"]


def test_driver_is_created_with_server_notifications_off(monkeypatch):
    import neo4j

    from gitlab_graphrag.config import Settings
    from gitlab_graphrag.graph.loader import connect_driver

    captured = {}
    monkeypatch.setattr(
        neo4j.GraphDatabase, "driver", lambda uri, **kw: captured.update(uri=uri, **kw)
    )
    settings = Settings(
        _env_file=None,
        neo4j_uri="neo4j+s://x.databases.neo4j.io",
        neo4j_user="neo4j",
        neo4j_password="pw",
    )
    connect_driver(settings)
    assert captured["notifications_min_severity"] == "OFF"
    assert captured["auth"] == ("neo4j", "pw")
