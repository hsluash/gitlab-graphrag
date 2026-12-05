import json

from gitlab_graphrag.llm import LLMError
from gitlab_graphrag.query.answer import (
    NOT_FOUND_TEXT,
    AnswerPipeline,
    build_prompt,
    render,
    validate_citations,
)
from gitlab_graphrag.query.catalog import Catalog
from gitlab_graphrag.query.evidence import build_evidence
from gitlab_graphrag.query.pipeline import RetrievalPipeline
from gitlab_graphrag.query.structural import StructuralQuery
from test_query_pipeline import CATALOG, routes

from fakes import FakeEmbedder, FakeLLM, FakeReader

URL_BUILD = f"https://gitlab.com/g/p/-/blob/{'a' * 40}/.gitlab-ci.yml#L1-5"
URL_TEST = f"https://gitlab.com/g/p/-/blob/{'a' * 40}/.gitlab-ci.yml#L10-14"


def test_validator_strips_unknown_citations_and_reports_them():
    v = validate_citations("Build runs make [1]. It needs lint [7][2, 9].", {1, 2})
    assert v.text == "Build runs make [1]. It needs lint [2]."
    assert v.cited == [1, 2] and v.invalid == [7, 9]


def test_validator_counts_uncited_factual_sentences():
    v = validate_citations("The build job runs the make command to compile everything. Done.", {1})
    assert v.cited == [] and v.uncited_sentences == 1


def make_pipeline(llm, extra_routes=(), structural=False):
    reader = FakeReader(list(extra_routes) + routes())
    retrieval = RetrievalPipeline(reader, FakeEmbedder(), llm, None, CATALOG)
    return AnswerPipeline(retrieval, llm, StructuralQuery(llm, reader) if structural else None)


def llm_with(answer, intent=None):
    intent = intent or {"search_query": "ci jobs"}

    def responder(system, user, json_mode):
        return json.dumps(intent) if json_mode else answer

    return FakeLLM(responder=responder)


def test_grounded_answer_maps_citations_to_stored_urls():
    result = make_pipeline(llm_with("The build job runs make [1]. Tests run pytest [2].")).ask("q")
    assert result.grounded and [c.n for c in result.citations] == [1, 2]
    assert {c.url for c in result.citations} == {URL_BUILD, URL_TEST}
    text = render(result)
    assert "Sources:" in text and URL_BUILD in text and "Not fully grounded" not in text


def test_model_written_urls_never_become_citations():
    answer = "See https://evil.example/x for details [1]."
    result = make_pipeline(llm_with(answer)).ask("q")
    assert [c.url for c in result.citations] == [URL_BUILD]


def test_invalid_citation_triggers_one_retry_then_succeeds():
    replies = iter(["It builds [99].", "It builds with make [1]."])

    def responder(system, user, json_mode):
        return json.dumps({"search_query": "x"}) if json_mode else next(replies)

    result = make_pipeline(FakeLLM(responder=responder)).ask("q")
    assert result.grounded and result.text == "It builds with make [1]."
    assert any("unknown evidence [99]" in n for n in result.notes)


def test_answer_that_never_cites_is_flagged_ungrounded():
    result = make_pipeline(llm_with("Builds happen somewhere in the pipeline, probably.")).ask("q")
    assert not result.grounded and result.citations == []
    assert "Not fully grounded" in render(result)


def test_not_found_is_honest():
    result = make_pipeline(llm_with("NOT_FOUND")).ask("q")
    assert result.text == NOT_FOUND_TEXT and result.citations == [] and not result.grounded


def test_no_evidence_means_no_llm_answer():
    llm = llm_with("should not be used")
    pipe = make_pipeline(llm, extra_routes=[("fulltext.queryNodes", []), ("cosine", [])])
    result = pipe.ask("q")
    assert result.text == NOT_FOUND_TEXT


def test_llm_failure_falls_back_to_listing_sources():
    def responder(system, user, json_mode):
        if json_mode:
            return json.dumps({"search_query": "x"})
        raise LLMError("quota")

    result = make_pipeline(FakeLLM(responder=responder)).ask("q")
    assert not result.grounded and "[1]" in result.text
    assert any("answer generation failed" in n for n in result.notes)


def test_structural_questions_add_graph_rows_as_citable_evidence():
    seen = {}

    def responder(system, user, json_mode):
        if not json_mode:
            seen["prompt"] = user
            return "py-pytest extends the template [3]."
        if "read-only Cypher" in system:
            return json.dumps({"cypher": "MATCH (j:Job) RETURN j.name AS job, j.url AS url"})
        return json.dumps({"search_query": "extends", "question_type": "structural"})

    rows = [("MATCH (j:Job) RETURN", [{"job": "py-pytest", "url": URL_TEST}])]
    result = make_pipeline(FakeLLM(responder=responder), rows, structural=True).ask("q")
    assert result.cypher and result.grounded
    assert [c.url for c in result.citations] == [URL_TEST]
    assert "job=py-pytest" in seen["prompt"]


def test_evidence_numbers_match_hit_numbers_and_relations_use_them():
    pipe = make_pipeline(llm_with("x [1]"))
    retrieved = pipe.retrieval.run("q")
    evidence = build_evidence(retrieved)
    assert [e.n for e in evidence.items[:2]] == [h.n for h in retrieved.hits]
    prompt = build_prompt("q", evidence)
    assert prompt.startswith("QUESTION: q") and "EVIDENCE:" in prompt


def test_catalog_import_is_used():
    assert isinstance(CATALOG, Catalog)
