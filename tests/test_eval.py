import json
from pathlib import Path

import pytest

from gitlab_graphrag.eval.metrics import QuestionResult, first_match_rank, summarise
from gitlab_graphrag.eval.questions import Expect, Question, QuestionSet, load_questions
from gitlab_graphrag.eval.report import render_report
from gitlab_graphrag.eval.runner import VARIANTS, EvalRunner, check_labels, run_all
from gitlab_graphrag.query.pipeline import RetrievalPipeline
from test_query_answer import llm_with, make_pipeline
from test_query_pipeline import CATALOG, ReverseReranker, routes

from fakes import FakeEmbedder, FakeLLM, FakeReader


def question(**kw):
    base = {
        "id": "q1",
        "question": "ci jobs",
        "type": "ci",
        "expect": [Expect(path=".gitlab-ci.yml")],
    }
    return Question(**{**base, **kw})


def test_expectation_matching_uses_project_and_path_substrings():
    q = question(expect=[Expect(path="a.py", project="grp/proj")])
    assert q.hit("grp/proj", "src/a.py")
    assert not q.hit("other/proj", "src/a.py")
    assert not q.hit("grp/proj", "src/b.py")
    assert q.hit(None, None, "https://gitlab.com/grp/proj/-/blob/abc/src/a.py#L1-5")


def test_question_set_rejects_duplicate_ids_and_missing_expectations():
    q = question()
    with pytest.raises(ValueError, match="duplicate"):
        QuestionSet(questions=[q, q])
    with pytest.raises(ValueError):
        question(expect=[])


def test_the_shipped_question_set_is_valid_and_varied():
    questions = load_questions(Path(__file__).parent.parent / "eval" / "questions.yaml")
    assert len(questions) >= 15
    assert {q.type for q in questions} == {"lookup", "code", "ci", "structural"}


def test_rank_and_summary_numbers_are_exact():
    assert first_match_rank([False, False, True]) == 3 and first_match_rank([False]) is None
    results = [
        QuestionResult("a", "code", 1, 100),
        QuestionResult("b", "code", 3, 200),
        QuestionResult("c", "ci", None, 300),
        QuestionResult("d", "ci", 2, 400, cited_hit=True, citations_valid=True, refused=False),
    ]
    s = summarise("v", results, k=3)
    assert (s.hit_at_1, s.hit_at_3, s.hit_at_k) == (0.25, 0.75, 0.75)
    assert s.mrr == pytest.approx((1 + 1 / 3 + 0 + 1 / 2) / 4)
    assert s.by_type == {"ci": 0.5, "code": 1.0}
    assert s.median_ms == 250 and s.cited_hit == 1.0 and s.evidence_hit is None


def vector_routes():
    ann = ("db.index.vector.queryNodes", [{"key": "c2", "score": 0.9}, {"key": "c1", "score": 0.5}])
    return [ann, *routes()]


def runner(llm=None, reranker=None):
    reader = FakeReader(vector_routes())
    retrieval = RetrievalPipeline(reader, FakeEmbedder(), llm, reranker, CATALOG)
    return EvalRunner(retrieval, None, k=8)


def test_variants_order_results_differently_and_rerank_is_fused_with_the_order():
    run = runner(reranker=ReverseReranker())
    first = lambda v: [c["key"] for c in run.chunks_for(v, "q")[0]]  # noqa: E731
    assert first("bm25") == ["c1", "c2"]
    assert first("vector") == ["c2", "c1"]
    assert first("hybrid") == ["c1", "c2"]  # RRF tie, broken by key
    # two results swapped by the reranker tie once fused with the incoming order
    assert first("rerank") == ["c1", "c2"]


def test_filter_variant_uses_the_intent_and_counts_its_latency():
    reply = json.dumps({"search_query": "ci jobs", "projects": ["g/p"]})
    run = runner(llm=FakeLLM(reply), reranker=ReverseReranker())
    chunks, llm_ms = run.chunks_for("filter", "q")
    assert [c["key"] for c in chunks] and llm_ms >= 0
    assert ("q" in run._intents) and run._intents["q"][0].projects == ["g/p"]


def test_run_scores_the_first_expected_hit_rank():
    run = runner(reranker=ReverseReranker())
    assert run.run("bm25", question()).first_rank == 1
    miss = question(expect=[Expect(path="nowhere.txt")])
    assert run.run("bm25", miss).first_rank is None


def test_full_variant_with_answers_reports_citation_and_grounding():
    llm = llm_with("The build job runs make [1].")
    pipeline = make_pipeline(llm)
    run = EvalRunner(pipeline.retrieval, pipeline, k=8)
    result = run.run("full", question())
    assert result.first_rank == 1 and result.evidence_hit is True
    assert result.cited_hit is True and result.citations_valid is True and result.refused is False


def test_full_variant_without_answers_still_checks_evidence():
    llm = llm_with("unused")
    pipeline = make_pipeline(llm)
    result = EvalRunner(pipeline.retrieval, None, k=8).run("full", question())
    assert result.evidence_hit is True and result.cited_hit is None


def test_run_all_and_report_cover_every_variant():
    run = runner(reranker=ReverseReranker())
    qs = [question(id="a"), question(id="b", type="code", expect=[Expect(path="zzz")])]
    results = run_all(run, qs, ["bm25", "vector", "hybrid", "rerank"])
    report = render_report(results, 8, {"LLM": "fake"})
    assert "2 labelled questions" in report and "| BM25 only |" in report
    assert (
        "| Hybrid + cross-encoder rerank |" in report and "| b | code | x | x | x | x |" in report
    )
    assert set(VARIANTS) >= set(results)


def test_check_labels_flags_files_missing_from_the_graph():
    reader = FakeReader([("MATCH (f:File)", lambda p: [{"n": 0 if "nope" in p["path"] else 2}])])
    qs = [question(id="ok"), question(id="bad", expect=[Expect(path="nope.py")])]
    assert check_labels(reader, qs) == [
        ("ok", "*:.gitlab-ci.yml", 2),
        ("bad", "*:nope.py", 0),
    ]


def test_validity_coverage_and_full_citation_are_reported_separately():
    results = [
        QuestionResult("a", "code", 1, 1, citations_valid=True, coverage=1.0),
        QuestionResult("b", "code", 1, 1, citations_valid=True, coverage=0.5),
        QuestionResult("c", "ci", 1, 1, citations_valid=False, coverage=0.0),
        QuestionResult("d", "ci", 1, 1, refused=True),  # a refusal has no coverage to score
    ]
    s = summarise("full", results, k=3)
    assert s.citations_valid == pytest.approx(2 / 3)
    assert s.fully_cited == pytest.approx(1 / 3)
    assert s.mean_coverage == pytest.approx(0.5)


def test_every_shipped_question_set_is_valid_and_ids_are_unique_across_sets():
    root = Path(__file__).parent.parent / "eval"
    sets = {
        f: load_questions(root / f) for f in ("questions.yaml", "heldout.yaml", "heldout_v2.yaml")
    }
    assert len(sets["heldout.yaml"]) == 14 and len(sets["heldout_v2.yaml"]) == 15
    ids = [q.id for qs in sets.values() for q in qs]
    assert len(ids) == len(set(ids))
