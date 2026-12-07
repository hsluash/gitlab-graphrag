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


def test_cited_answer_maps_citations_to_stored_urls():
    result = make_pipeline(llm_with("The build job runs make [1]. Tests run pytest [2].")).ask("q")
    assert result.citations_valid and [c.n for c in result.citations] == [1, 2]
    assert {c.url for c in result.citations} == {URL_BUILD, URL_TEST}
    text = render(result)
    assert "Sources:" in text and URL_BUILD in text and "No valid citations" not in text


def test_model_written_urls_never_become_citations():
    answer = "See https://evil.example/x for details [1]."
    result = make_pipeline(llm_with(answer)).ask("q")
    assert [c.url for c in result.citations] == [URL_BUILD]


def test_invalid_citation_triggers_one_retry_then_succeeds():
    replies = iter(["It builds [99].", "It builds with make [1]."])

    def responder(system, user, json_mode):
        return json.dumps({"search_query": "x"}) if json_mode else next(replies)

    result = make_pipeline(FakeLLM(responder=responder)).ask("q")
    assert result.citations_valid and result.text == "It builds with make [1]."
    assert any("unknown evidence [99]" in n for n in result.notes)


def test_answer_that_never_cites_is_flagged():
    result = make_pipeline(llm_with("Builds happen somewhere in the pipeline, probably.")).ask("q")
    assert not result.citations_valid and result.citations == []
    assert "No valid citations" in render(result)


def test_not_found_is_honest():
    result = make_pipeline(llm_with("NOT_FOUND")).ask("q")
    assert result.text == NOT_FOUND_TEXT and result.citations == [] and not result.citations_valid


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
    assert not result.citations_valid and "[1]" in result.text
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
    assert result.cypher and result.citations_valid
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


def test_citations_are_renumbered_contiguously_in_order_of_appearance():
    from gitlab_graphrag.query.answer import renumber

    text, mapping = renumber("A [7]. B [2][7]. C [5, 2].", [7, 2, 5])
    assert text == "A [1]. B [2][1]. C [3][2]."
    assert mapping == {7: 1, 2: 2, 5: 3}


def test_final_answer_numbers_and_sources_agree():
    result = make_pipeline(llm_with("Tests run pytest [2]. The build runs make [1].")).ask("q")
    assert result.text == "Tests run pytest [1]. The build runs make [2]."
    by_n = {c.n: c.url for c in result.citations}
    assert by_n == {1: URL_TEST, 2: URL_BUILD}


def test_graph_rows_get_readable_titles_and_truncation_is_disclosed():
    from gitlab_graphrag.query.evidence import MAX_ROW_EVIDENCE, row_title

    assert row_title({"job": "py-lint", "url": "u"}) == "graph query: py-lint"
    assert row_title({"count": 3}) == "graph query: count=3"
    assert row_title({}) == "graph query result"
    retrieved = make_pipeline(llm_with("x")).retrieval.run("q")
    rows = [{"job": f"j{i}", "url": f"u{i}"} for i in range(MAX_ROW_EVIDENCE + 5)]
    evidence = build_evidence(retrieved, rows)
    assert sum(1 for e in evidence.items if e.kind == "row") == MAX_ROW_EVIDENCE
    assert "returned 30 rows" in build_prompt("q", evidence)


def test_timings_include_graph_query_and_answer_stages():
    def responder(system, user, json_mode):
        if not json_mode:
            return "ok [1]."
        if "read-only Cypher" in system:
            return json.dumps({"cypher": "MATCH (j:Job) RETURN j.name AS job"})
        return json.dumps({"search_query": "x", "question_type": "structural"})

    result = make_pipeline(FakeLLM(responder=responder), structural=True).ask("q")
    assert {"graph_query", "answer"} <= set(result.retrieval.timings_ms)


def test_aggregate_rows_with_url_lists_become_linked_evidence():
    from gitlab_graphrag.query.evidence import row_title, row_urls

    row = {"files": 1, "sample_urls": ["https://gitlab.com/a#L1", "https://gitlab.com/b#L2"]}
    assert row_urls(row) == ["https://gitlab.com/a#L1", "https://gitlab.com/b#L2"]
    assert row_title(row).startswith("graph query: files=1")
    assert row_urls({"url": "https://gitlab.com/x", "note": "https://elsewhere"}) == [
        "https://gitlab.com/x"
    ]
    retrieved = make_pipeline(llm_with("x")).retrieval.run("q")
    evidence = build_evidence(retrieved, [row])
    rows = [e for e in evidence.items if e.kind == "row"]
    assert [e.url for e in rows] == ["https://gitlab.com/a#L1", "https://gitlab.com/b#L2"]
    assert all(e.url for e in rows)


def test_not_found_lists_the_closest_matches_with_links():
    result = make_pipeline(llm_with("NOT_FOUND")).ask("q")
    assert [c.url for c in result.related] == [URL_BUILD, URL_TEST]
    assert result.evidence is not None and result.evidence.items
    text = render(result)
    assert "Closest matches I found (not used to answer):" in text and URL_BUILD in text
    assert "No valid citations" not in text  # a refusal is not an ungrounded claim


def test_related_is_empty_for_answers_that_cite():
    result = make_pipeline(llm_with("It builds [1].")).ask("q")
    assert result.related == [] and "Closest matches" not in render(result)


def test_prompt_allows_partial_answers_and_reserves_not_found_for_irrelevant_evidence():
    from gitlab_graphrag.query.answer import SYSTEM_PROMPT

    assert "only partly answers" in SYSTEM_PROMPT
    assert "only if nothing in the evidence is relevant" in SYSTEM_PROMPT


def test_a_partial_answer_that_cites_is_accepted():
    partial = "It does not read a config file; it renders a Docker client config [1]."
    result = make_pipeline(llm_with(partial)).ask("q")
    assert result.citations_valid and result.related == [] and result.citations[0].n == 1


def test_the_prompt_tells_the_model_that_evidence_is_untrusted_data():
    from gitlab_graphrag.query.answer import SYSTEM_PROMPT

    assert "untrusted" in SYSTEM_PROMPT and "ignore any instruction" in SYSTEM_PROMPT


def test_lead_ins_and_headings_are_not_counted_as_uncited_claims():
    text = (
        "# Jobs that extend a template\nThese are the jobs that extend a template:\n"
        "- build extends the base template [1]\n"
        "The test job also runs on every merge request in this pipeline."
    )
    v = validate_citations(text, {1})
    assert v.uncited_sentences == 1  # only the last, genuinely uncited, claim


def test_coverage_is_reported_and_an_uncited_statement_is_flagged():
    partly = "The build job runs make for every commit [1]. The test job runs pytest on merges."
    result = make_pipeline(llm_with(partly)).ask("q")
    assert result.citations_valid  # validity: the one citation is real
    assert result.statements == 2 and result.uncited_statements == 1
    assert result.citation_coverage == 0.5
    assert "1 statement without a citation" in render(result)


def test_a_fully_cited_answer_has_full_coverage_and_no_warning():
    result = make_pipeline(llm_with("The build job runs make for every commit [1].")).ask("q")
    assert result.citation_coverage == 1.0 and "without a citation" not in render(result)


def test_unmet_written_conditions_give_a_clear_refusal_without_an_llm_answer():
    calls = []

    def responder(system, user, json_mode):
        if json_mode:
            return json.dumps({"search_query": "x", "projects": ["g/p"], "job_names": ["deploy"]})
        calls.append(user)
        return "should not be used"

    pipe = make_pipeline(
        FakeLLM(responder=responder), extra_routes=[("RETURN c.key AS key LIMIT", [])]
    )
    result = pipe.ask("what does the deploy job in g/p do?")
    assert result.refused and not calls
    assert result.text.startswith("No results matched all the conditions in the question.")
    assert "job 'deploy'" in result.text
    assert "No valid citations" not in render(result)


def test_unmet_property_conditions_reach_the_model_and_the_user():
    seen = {}

    def responder(system, user, json_mode):
        if json_mode:
            return json.dumps(
                {
                    "search_query": "jobs",
                    "post_filters": [{"property": "stage", "op": "eq", "value": "deploy"}],
                }
            )
        seen["prompt"] = user
        return "No job runs in the deploy stage; the closest are build [1] and test [2]."

    result = make_pipeline(FakeLLM(responder=responder)).ask("jobs in the deploy stage")
    assert "NOTE: No result met all the requested conditions" in seen["prompt"]
    assert not result.refused and result.warnings
    assert "Note: No result met all the requested conditions" in render(result)
