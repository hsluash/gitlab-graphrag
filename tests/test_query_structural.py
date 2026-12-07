import json

import pytest

from gitlab_graphrag.query.structural import (
    MAX_LIMIT,
    StructuralQuery,
    UnsafeCypher,
    check_cypher,
    schema_description,
)

from fakes import FakeLLM, FakeReader


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (n) DETACH DELETE n",
        "MATCH (n) SET n.x = 1 RETURN n",
        "MATCH (n) REMOVE n.x RETURN n",
        "MATCH (n) RETURN n; MATCH (m) RETURN m",
        "CREATE (n:Job) RETURN n",
        "MATCH (n) MERGE (m:X) RETURN m",
        "CALL db.index.fulltext.queryNodes('a','b') YIELD node RETURN node",
        "MATCH (n) WITH n CALL { WITH n RETURN 1 AS x } RETURN x",
        "MATCH (n) RETURN apoc.text.join(['a'], ',')",
        "MATCH (n) RETURN n // trailing comment",
        "MATCH (n) RETURN n LIMIT 5000",
        "RETURN 1",
        "LOAD CSV FROM 'http://x' AS row RETURN row",
        "MATCH (n) RETURN n.name AS name UNION CREATE (x) RETURN x",
        "",
    ],
)
def test_unsafe_or_invalid_queries_are_refused(query):
    with pytest.raises(UnsafeCypher):
        check_cypher(query)


def test_harmless_keywords_inside_strings_and_names_are_allowed():
    query = "MATCH (j:Job) WHERE j.name = 'set up delete' RETURN j.start_line AS start_line"
    assert check_cypher(query).endswith(f"LIMIT {MAX_LIMIT}")
    assert (
        check_cypher("MATCH (j:Job) RETURN j.name LIMIT 5;")
        == "MATCH (j:Job) RETURN j.name LIMIT 5"
    )


def test_schema_description_lists_labels_and_relationships():
    text = schema_description()
    assert "(Job) properties" in text and "(:Job)-[:EXTENDS]->(:Job)" in text


def reply(cypher):
    return json.dumps({"cypher": cypher})


def test_runs_a_safe_query_read_only_with_a_timeout():
    reader = FakeReader([("EXTENDS", [{"job": "py-pytest", "url": "u"}])])
    llm = FakeLLM(reply("MATCH (j:Job)-[:EXTENDS]->(t:Job) RETURN j.name AS job, j.url AS url"))
    result = StructuralQuery(llm, reader).run("which jobs extend a template?")
    assert result.rows == [{"job": "py-pytest", "url": "u"}]
    assert result.cypher.endswith(f"LIMIT {MAX_LIMIT}")
    assert reader.calls[0][1]["timeout"] > 0


def test_unsafe_query_gets_one_repair_attempt_with_the_reason():
    replies = iter(
        [reply("MATCH (n) DETACH DELETE n"), reply("MATCH (j:Job) RETURN j.name AS job LIMIT 3")]
    )
    prompts = []

    def responder(system, user, json_mode):
        prompts.append(user)
        return next(replies)

    reader = FakeReader([("MATCH (j:Job)", [{"job": "a"}])])
    result = StructuralQuery(FakeLLM(responder=responder), reader).run("q")
    assert result.rows == [{"job": "a"}]
    assert "DETACH is not allowed" in prompts[1]
    assert len(result.notes) == 1 and len(reader.calls) == 1  # the unsafe query never ran


def test_gives_up_after_two_failures_without_raising():
    llm = FakeLLM(reply("not json"))
    result = StructuralQuery(llm, FakeReader()).run("q")
    assert result.cypher is None and result.rows == [] and len(result.notes) == 2


def test_database_errors_are_reported_to_the_model_for_repair():
    class Broken(FakeReader):
        def run(self, query, **params):
            raise RuntimeError("Syntax error near FOO")

    llm = FakeLLM(reply("MATCH (j:Job) RETURN j.name"))
    result = StructuralQuery(llm, Broken()).run("q")
    assert result.rows == [] and "Syntax error" in result.notes[0]


def test_links_that_do_not_point_into_the_graph_are_removed():
    sha = "a" * 40
    good = f"https://gitlab.com/g/p/-/blob/{sha}/ci.yml#L1-5"
    reader = FakeReader(
        [
            ("r.web_url AS web", [{"web": "https://gitlab.com/g/p", "sha": sha}]),
            (
                "MATCH (j:Job)",
                [
                    {"job": "a", "url": good},
                    {"job": "b", "url": "https://evil.example/x"},
                    {"job": "c", "url": f"https://gitlab.com/g/p/-/blob/{'b' * 40}/ci.yml"},
                    {"n": 2, "sample_urls": [good, "https://evil.example/y"]},
                ],
            ),
        ]
    )
    llm = FakeLLM(reply("MATCH (j:Job) RETURN j.name AS job, j.url AS url"))
    result = StructuralQuery(llm, reader).run("q")
    assert [r.get("url") for r in result.rows[:3]] == [good, None, None]  # wrong commit too
    assert result.rows[3]["sample_urls"] == [good]
    assert any("removed 3 link(s)" in n for n in result.notes)


def test_rows_without_links_need_no_repository_lookup():
    reader = FakeReader([("MATCH (j:Job)", [{"job": "a", "count": 3}])])
    StructuralQuery(FakeLLM(reply("MATCH (j:Job) RETURN j.name AS job")), reader).run("q")
    assert not any("r.web_url" in q for q in reader.queries())
