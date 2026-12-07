import json

import pytest

from gitlab_graphrag.llm import LLMError, parse_json_object
from gitlab_graphrag.query.catalog import Catalog
from gitlab_graphrag.query.filters import compile_filter
from gitlab_graphrag.query.intent import DEFAULT_EXPAND, Intent, build_system_prompt, parse_intent

from fakes import FakeLLM

CATALOG = Catalog(
    projects=["dbsystel/gitlab-ci-python-library", "to-be-continuous/python"],
    languages=["python", "yaml", "markdown"],
    chunk_kinds=["function", "ci_job", "section"],
    stages=["build", "test"],
)


def test_parse_json_object_handles_fences_and_prose():
    assert parse_json_object('{"a": 1}') == {"a": 1}
    assert parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_object('Sure! {"a": {"b": 2}} hope that helps') == {"a": {"b": 2}}
    for bad in ("no json here", "[1, 2]", "{broken"):
        with pytest.raises(LLMError):
            parse_json_object(bad)


def test_prompt_lists_the_graphs_real_values():
    prompt = build_system_prompt(CATALOG)
    assert "to-be-continuous/python" in prompt and "ci_job" in prompt and "EXTENDS" in prompt


def test_intent_is_grounded_against_the_catalog():
    reply = json.dumps(
        {
            "search_query": "python test jobs",
            "projects": ["to-be-continuous/python", "continuous/python", "nonexistent/x"],
            "languages": ["Python", "cobol"],
            "stages": ["TEST", "deploy"],
            "chunk_kinds": ["ci_job"],
            "expand": ["extends", "DROP_TABLE"],
            "post_filters": [
                {"property": "image", "op": "contains", "value": "python"},
                {"property": "password", "op": "eq", "value": "x"},
            ],
        }
    )
    intent = parse_intent("python jobs in the test or deploy stage", FakeLLM(reply), CATALOG)
    assert intent.projects == ["to-be-continuous/python"]
    assert intent.languages == ["python"]
    assert intent.stages == ["test"]
    assert intent.expand == ["EXTENDS"]
    assert [f.property for f in intent.post_filters] == ["image"]
    joined = " ".join(intent.notes)
    assert "nonexistent/x" in joined and "cobol" in joined and "deploy" in joined
    assert "password" in joined


def test_null_and_scalar_fields_are_coerced():
    reply = json.dumps({"search_query": "x", "projects": None, "stages": "test", "ci_only": True})
    intent = parse_intent("jobs in the test stage", FakeLLM(reply), CATALOG)
    assert intent.projects == [] and intent.stages == ["test"] and intent.ci_only is True
    assert intent.expand == list(DEFAULT_EXPAND)


@pytest.mark.parametrize("llm", [FakeLLM(error=LLMError("down")), FakeLLM("not json")])
def test_failure_degrades_to_plain_search(llm):
    intent = parse_intent("how are tests run?", llm, CATALOG)
    assert intent.search_query == "how are tests run?"
    assert not intent.has_scope and intent.notes


def test_unscoped_intent_compiles_to_no_filter():
    assert compile_filter(Intent(search_query="x")) is None


def test_filter_uses_parameters_only():
    intent = Intent(
        search_query="x",
        projects=["g/p'; MATCH (n) DETACH DELETE n //"],
        languages=["python"],
        path_contains=["tests"],
        symbol_names=["Run"],
        job_names=["Build"],
        stages=["test"],
        chunk_kinds=["function"],
        ci_only=False,
    )
    compiled = compile_filter(intent)
    assert compiled
    assert "DETACH DELETE" not in compiled.cypher
    assert "g/p" not in compiled.cypher and "tests" not in compiled.cypher
    assert compiled.params["symbols"] == ["run"] and compiled.params["jobs"] == ["build"]
    assert compiled.params["ci_only"] is False
    assert compiled.cypher.startswith("MATCH (c:Chunk) WHERE ")
    assert "SET " not in compiled.cypher and "CREATE" not in compiled.cypher


def test_hard_only_filter_leaves_out_the_guessable_attributes():
    from gitlab_graphrag.query.filters import has_soft_scope

    intent = Intent(search_query="x", languages=["yaml"], chunk_kinds=["ci_job"], ci_only=True)
    assert has_soft_scope(intent) and compile_filter(intent, hard_only=True) is None
    named = intent.model_copy(update={"projects": ["g/p"]})
    hard = compile_filter(named, hard_only=True)
    assert hard and hard.params == {"projects": ["g/p"]}
    assert "language" not in hard.cypher and "is_ci" not in hard.cypher


def test_the_prompt_says_a_topic_word_is_not_a_language_filter():
    from gitlab_graphrag.query.intent import SYSTEM_PROMPT

    assert "Python runtime version" in SYSTEM_PROMPT and "not a language filter" in SYSTEM_PROMPT


def test_names_the_question_does_not_contain_are_not_filters():
    reply = json.dumps(
        {
            "search_query": "deployment",
            "job_names": ["deploy", "py-lint"],
            "symbol_names": ["load_config"],
            "stages": ["test"],
        }
    )
    intent = parse_intent("How does the py-lint job deploy things?", FakeLLM(reply), CATALOG)
    assert intent.job_names == ["deploy", "py-lint"]  # both words are in the question
    assert intent.symbol_names == [] and intent.stages == []
    joined = " ".join(intent.notes)
    assert "load_config" in joined and "stage 'test'" in joined
