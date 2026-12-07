import json

from gitlab_graphrag.query.catalog import Catalog
from gitlab_graphrag.query.intent import Intent
from gitlab_graphrag.query.pipeline import RetrievalPipeline

from fakes import FakeEmbedder, FakeLLM, FakeReader

CATALOG = Catalog(
    projects=["g/p"],
    languages=["python", "yaml"],
    chunk_kinds=["ci_job", "function"],
    stages=["test"],
)


def chunk(key, kind="ci_job", job_name="build"):
    start = 1 if job_name == "build" else 10  # distinct line ranges: overlapping hits are merged
    return {
        "key": key,
        "project": "g/p",
        "path": ".gitlab-ci.yml",
        "kind": kind,
        "name": job_name,
        "start_line": start,
        "end_line": start + 4,
        "text": f"{job_name}:\n  script: [make]",
        "url": f"https://gitlab.com/g/p/-/blob/{'a' * 40}/.gitlab-ci.yml#L{start}-{start + 4}",
        "language": "yaml",
        "symbol": None,
        "job": job_name,
        "commit_sha": "a" * 40,
    }


def routes(allowed=("c1", "c2")):
    return [
        ("r.web_url AS web", [{"web": "https://gitlab.com/g/p", "sha": "a" * 40}]),
        ("RETURN c.key AS key LIMIT", [{"key": k} for k in allowed]),
        ("fulltext.queryNodes", [{"key": "c1", "score": 3.0}, {"key": "c2", "score": 1.0}]),
        ("vector.similarity.cosine", [{"key": "c2", "score": 0.9}, {"key": "c1", "score": 0.5}]),
        (
            "MATCH (c:Chunk) WHERE c.key IN $keys RETURN",
            [{"chunk": chunk("c1")}, {"chunk": chunk("c2", job_name="test")}],
        ),
        (
            "OPTIONAL MATCH (o)",
            [
                {"chunk": "c1", "owner": "g/p|.gitlab-ci.yml|build", "label": "Job"},
                {"chunk": "c2", "owner": "g/p|.gitlab-ci.yml|test", "label": "Job"},
            ],
        ),
        (
            "RETURN s {",
            [
                {
                    "node": {"key": "g/p|.gitlab-ci.yml|build", "name": "build", "stage": "build"},
                    "labels": ["Job"],
                },
                {
                    "node": {"key": "g/p|.gitlab-ci.yml|test", "name": "test", "stage": "test"},
                    "labels": ["Job"],
                },
            ],
        ),
    ]


class ReverseReranker:
    def rerank(self, query, documents):
        return [float(i) for i in range(len(documents))]  # last candidate scores highest


def pipeline(llm_reply, reader=None, reranker=None):
    return RetrievalPipeline(
        reader or FakeReader(routes()),
        FakeEmbedder(),
        FakeLLM(llm_reply),
        reranker,
        CATALOG,
    )


def test_full_pipeline_scopes_searches_reranks_and_numbers_hits():
    reply = json.dumps({"search_query": "ci jobs", "projects": ["g/p"], "chunk_kinds": ["ci_job"]})
    reader = FakeReader(routes())
    result = pipeline(reply, reader, ReverseReranker()).run("what ci jobs exist?", k=5)

    assert result.intent.projects == ["g/p"] and result.candidate_count == 2
    # BM25 and vector disagree, so RRF ties (c1 first by key); the reranker's reversal ties
    # again once fused with that order, so the fused order stands
    assert [h.chunk["key"] for h in result.hits] == ["c1", "c2"]
    assert [h.n for h in result.hits] == [1, 2]
    assert all(h.url.startswith("https://gitlab.com/g/p/-/blob/") for h in result.hits)
    assert set(result.timings_ms) == {"intent", "search", "rerank", "traverse"}
    # the filter query received the scope as parameters
    filter_params = next(p for q, p in reader.calls if "RETURN c.key AS key LIMIT" in q)
    assert filter_params["projects"] == ["g/p"]


def test_without_a_reranker_the_fused_order_is_kept():
    result = pipeline(json.dumps({"search_query": "ci jobs"})).run("q")
    assert [h.chunk["key"] for h in result.hits] == ["c1", "c2"]


def test_post_filter_keeps_only_matching_owner_nodes():
    reply = json.dumps(
        {
            "search_query": "jobs",
            "post_filters": [{"property": "stage", "op": "eq", "value": "test"}],
        }
    )
    result = pipeline(reply).run("jobs in the test stage")
    assert [h.chunk["job"] for h in result.hits] == ["test"]


def test_property_filters_that_match_nothing_return_closest_matches_with_a_warning():
    reply = json.dumps(
        {
            "search_query": "jobs",
            "post_filters": [{"property": "stage", "op": "eq", "value": "deploy"}],
        }
    )
    result = pipeline(reply).run("jobs in the deploy stage")
    assert len(result.hits) == 2  # still shown, but not as if they met the condition
    assert len(result.warnings) == 1
    assert "stage is 'deploy'" in result.warnings[0]
    assert "closest matches" in result.warnings[0]


def test_written_conditions_that_match_nothing_are_never_relaxed():
    """Project g/p plus a job the question names: if nothing matches both, nothing is searched,
    so an answer can never come from another project."""
    reply = json.dumps({"search_query": "x", "projects": ["g/p"], "job_names": ["deploy"]})
    reader = FakeReader(
        [("RETURN DISTINCT n.name", [{"name": "deploy-prod"}, {"name": "build"}])]
        + routes(allowed=())
    )
    result = pipeline(reply, reader).run("what does the deploy job in g/p do?")
    assert result.hits == [] and result.scope_empty and result.candidate_count == 0
    assert not any("queryNodes" in q for q in reader.queries())  # no unscoped search
    assert "project g/p" in result.warnings[0] and "job 'deploy'" in result.warnings[0]
    assert "Closest names: deploy-prod" in result.warnings[0]


def test_inferred_attributes_that_match_nothing_still_fall_back():
    reply = json.dumps({"search_query": "x", "chunk_kinds": ["ci_job"]})
    reader = FakeReader([("c.kind IN $kinds", [])] + routes())
    result = pipeline(reply, reader).run("q")
    assert result.hits and not result.scope_empty and not result.warnings
    assert any("matched nothing; searched without it" in n for n in result.notes)


def test_runs_without_an_llm_as_plain_hybrid_search():
    result = RetrievalPipeline(FakeReader(routes()), FakeEmbedder(), None, None, CATALOG).run("q")
    assert result.hits and not result.intent.has_scope
    assert any("no LLM" in n for n in result.intent.notes)


def test_k_limits_the_hits():
    result = pipeline(json.dumps({"search_query": "x"})).run("q", k=1)
    assert len(result.hits) == 1


def test_subgraph_only_covers_the_returned_hits():
    build, test = "g/p|.gitlab-ci.yml|build", "g/p|.gitlab-ci.yml|test"

    def neighbours(params):
        return [
            {
                "seed": build,
                "rel": "EXTENDS",
                "outgoing": True,
                "labels": ["Job"],
                "node": {"key": "g/p|.gitlab-ci.yml|.base", "name": ".base"},
            },
            {
                "seed": test,
                "rel": "NEEDS",
                "outgoing": True,
                "labels": ["Job"],
                "node": {"key": "g/p|.gitlab-ci.yml|lint", "name": "lint"},
            },
        ]

    reader = FakeReader([("MATCH (s)-[r]-(n)", neighbours)] + routes())
    result = RetrievalPipeline(reader, FakeEmbedder(), None, None, CATALOG).run("q", k=1)
    assert [h.chunk["job"] for h in result.hits] == ["build"]
    assert {(e.src, e.rel) for e in result.subgraph.edges} == {(build, "EXTENDS")}
    assert "g/p|.gitlab-ci.yml|lint" not in result.subgraph.nodes


def test_noop_reranker_scores_are_not_shown_as_relevance():
    result = pipeline(json.dumps({"search_query": "x"})).run("q")
    assert all(h.rerank_score is None for h in result.hits)


def test_overlapping_hits_collapse_to_the_best_ranked():
    from gitlab_graphrag.query.pipeline import Hit, drop_overlapping, overlap_ratio

    def hit(n, start, end, path="a.md"):
        return Hit(n, {"project": "p", "path": path, "start_line": start, "end_line": end}, 0.0)

    a, b, c, d = hit(1, 41, 46), hit(2, 42, 46), hit(3, 60, 70), hit(4, 41, 46, path="b.md")
    assert overlap_ratio(a.chunk, b.chunk) == 1.0
    assert overlap_ratio(a.chunk, d.chunk) == 0.0
    assert drop_overlapping([a, b, c, d]) == [a, c, d]


def test_soft_attributes_boost_but_never_exclude():
    # The parser guessed chunk_kinds; only c2 satisfies it, yet c1 must still be returned.
    routes_ = [("c.kind IN $kinds", [{"key": "c2"}])] + routes()
    reader = FakeReader(routes_)
    reply = json.dumps({"search_query": "x", "projects": ["g/p"], "chunk_kinds": ["ci_job"]})
    result = pipeline(reply, reader).run("q")
    assert {h.chunk["key"] for h in result.hits} == {"c1", "c2"}
    assert result.candidate_count == 1
    scopes = [p["allowed"] for q, p in reader.calls if "fulltext.queryNodes" in q]
    assert ["c2"] in scopes and ["c1", "c2"] in scopes  # one search per scope


def test_hard_names_alone_run_a_single_scoped_search():
    reader = FakeReader(routes())
    pipeline(json.dumps({"search_query": "x", "projects": ["g/p"]}), reader).run("q")
    scopes = {tuple(p["allowed"]) for q, p in reader.calls if "fulltext.queryNodes" in q}
    assert scopes == {("c1", "c2")}


def test_inferred_attributes_are_trusted_only_for_structural_questions():
    from gitlab_graphrag.query.pipeline import (
        SOFT_WEIGHT_LOOKUP,
        SOFT_WEIGHT_STRUCTURAL,
        soft_weight,
    )

    assert (
        soft_weight(Intent(search_query="x", question_type="structural")) == SOFT_WEIGHT_STRUCTURAL
    )
    assert soft_weight(Intent(search_query="x", question_type="lookup")) == SOFT_WEIGHT_LOOKUP
    assert SOFT_WEIGHT_LOOKUP < SOFT_WEIGHT_STRUCTURAL


def test_the_pipeline_passes_the_soft_weight_for_the_question_type():
    """The weight must reach the search, not only exist: a lookup's inferred attributes get a
    small weight, a structural question's get full weight."""
    from gitlab_graphrag.query.pipeline import SOFT_WEIGHT_LOOKUP, SOFT_WEIGHT_STRUCTURAL

    for question_type, expected in (
        ("lookup", SOFT_WEIGHT_LOOKUP),
        ("structural", SOFT_WEIGHT_STRUCTURAL),
    ):
        reply = json.dumps(
            {"search_query": "x", "question_type": question_type, "chunk_kinds": ["ci_job"]}
        )
        p = pipeline(reply, FakeReader([("c.kind IN $kinds", [{"key": "c2"}])] + routes()))
        seen = []
        original = p.search.search_scoped

        def spy(*args, original=original, seen=seen, **kwargs):
            seen.append(kwargs.get("soft_weight"))
            return original(*args, **kwargs)

        p.search.search_scoped = spy
        p.run("q")
        assert seen == [expected], question_type
