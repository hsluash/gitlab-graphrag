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


def test_bm25_widens_the_fetch_until_a_scoped_query_has_enough_hits():
    def answer(params):
        # only a fetch of 1200+ reaches the in-scope chunks
        return [{"key": "k1", "score": 1.0}] * 3 if params["fetch"] >= 1200 else []

    reader = FakeReader([("fulltext.queryNodes", answer)])
    out = HybridSearch(reader, FakeEmbedder()).bm25("pytest", ["k1"], 3)
    assert len(out) == 3
    assert [p["fetch"] for _, p in reader.calls] == [300, 600, 1200]


def test_bm25_widening_stops_at_the_cap_and_never_for_unscoped_queries():
    reader = FakeReader([("fulltext.queryNodes", [])])
    HybridSearch(reader, FakeEmbedder()).bm25("pytest", ["k1"], 3)
    assert [p["fetch"] for _, p in reader.calls] == [300, 600, 1200, 2400]
    reader.calls.clear()
    HybridSearch(reader, FakeEmbedder()).bm25("pytest", None, 3)
    assert len(reader.calls) == 1


def test_blend_order_lets_the_cross_encoder_move_a_result_but_not_take_over():
    from gitlab_graphrag.query.rerank import blend_order

    # incoming order a,b,c,d; the cross-encoder loves c, then a, b, d
    assert blend_order([3.0, 2.0, 9.0, 1.0]) == [0, 2, 1, 3]
    assert blend_order([4.0, 3.0, 2.0, 1.0]) == [0, 1, 2, 3]  # agreement keeps the order


def test_fuse_rankings_rewards_a_chunk_that_ranks_well_in_both_scopes():
    from gitlab_graphrag.query.search import Candidate, fuse_rankings

    narrow = [Candidate("b"), Candidate("a")]
    broad = [Candidate("a"), Candidate("b"), Candidate("c")]
    fused = fuse_rankings([narrow, broad])
    assert [c.key for c in fused] == ["a", "b", "c"]  # a and b tie (both rank 1 and 2); c trails
    assert fused[0].rrf > fused[2].rrf


def test_a_small_soft_weight_keeps_the_best_broad_hit_in_the_top_results():
    from gitlab_graphrag.query.search import Candidate, fuse_rankings

    best = Candidate("best")  # rank 1 in the broad list only (the file the question is about)
    others = [Candidate(f"o{i}") for i in range(10)]  # fit the guessed scope and rank high too
    broad = [best, *others]
    narrow = list(others)

    def rank_of_best(weight):
        fused = fuse_rankings([narrow, broad], weights=[weight, 1.0])
        return [c.key for c in fused].index("best") + 1

    assert rank_of_best(1.0) > 8  # a full-weight wrong guess pushes it out of the top 8
    assert rank_of_best(0.05) <= 4  # a nudge only reorders its neighbours


def test_a_soft_only_match_still_surfaces_with_full_weight():
    from gitlab_graphrag.query.search import Candidate, fuse_rankings

    broad = [Candidate(f"b{i}") for i in range(10)]
    narrow = [Candidate("scoped")]
    fused = fuse_rankings([narrow, broad], weights=[1.0, 1.0])
    assert fused[0].key == "scoped" or fused[1].key == "scoped"
