import pytest

from gitlab_graphrag.query.search import HybridSearch, escape_lucene, fetch_chunks, rrf_fuse

from fakes import FakeEmbedder, FakeReader


def test_escape_lucene_neutralises_syntax_and_operators():
    assert escape_lucene('foo AND bar OR "baz" (x) a:b') == 'foo bar \\"baz\\" \\(x\\) a\\:b'
    assert escape_lucene("src/app/main.py") == "src\\/app\\/main.py"
    assert escape_lucene("AND OR NOT") == ""


def test_rrf_rewards_agreement_between_rankers():
    fused = rrf_fuse([("a", 9.0), ("b", 5.0)], [("b", 0.9), ("c", 0.8)])
    assert [c.key for c in fused] == ["b", "a", "c"]
    b = fused[0]
    assert b.bm25_rank == 2 and b.vector_rank == 1
    assert b.rrf == pytest.approx(1 / 62 + 1 / 61)


def test_rrf_is_deterministic_on_ties():
    fused = rrf_fuse([("b", 1.0)], [("a", 1.0)])
    assert [c.key for c in fused] == ["a", "b"]


def test_unfiltered_vector_search_uses_the_ann_index():
    reader = FakeReader([("db.index.vector.queryNodes", [{"key": "k1", "score": 0.9}])])
    out = HybridSearch(reader, FakeEmbedder()).vector("q", None, 5)
    assert out == [("k1", 0.9)]
    assert "chunk_embedding" in str(reader.calls[0][1].values())


def test_filtered_vector_search_is_exact_over_the_candidates():
    reader = FakeReader([("vector.similarity.cosine", [{"key": "k1", "score": 0.9}])])
    HybridSearch(reader, FakeEmbedder()).vector("q", ["k1", "k2"], 5)
    query, params = reader.calls[0]
    assert "queryNodes" not in query and params["allowed"] == ["k1", "k2"]


def test_bm25_passes_allowed_set_and_skips_empty_queries():
    reader = FakeReader([("fulltext.queryNodes", [{"key": "k1", "score": 2.0}])])
    search = HybridSearch(reader, FakeEmbedder())
    assert search.bm25("AND", None, 5) == [] and not reader.calls
    search.bm25("pytest job", ["k1"], 5)
    assert reader.calls[0][1]["allowed"] == ["k1"]
    assert reader.calls[0][1]["q"] == "pytest job"


def test_fetch_chunks_keys_by_chunk_key():
    reader = FakeReader([("MATCH (c:Chunk)", [{"chunk": {"key": "k1", "path": "a"}}])])
    assert fetch_chunks(reader, ["k1"]) == {"k1": {"key": "k1", "path": "a"}}
    assert fetch_chunks(reader, []) == {}
