from fastapi.testclient import TestClient

from gitlab_graphrag.api import create_app
from gitlab_graphrag.query.answer import Answer, Citation
from test_query_pipeline import pipeline


class StubPipeline:
    def __init__(self, error=None):
        self.error, self.asked = error, []

    def ask(self, question, k=8):
        self.asked.append((question, k))
        if self.error:
            raise self.error
        retrieval = pipeline('{"search_query": "x"}').run(question)
        return Answer(
            question,
            "It builds [1].",
            [Citation(1, "t", "https://gitlab.com/x")],
            True,
            retrieval,
            "MATCH (n) RETURN n",
            ["a note"],
        )


def client(stub):
    return TestClient(create_app(lambda: stub))


def test_health():
    assert client(StubPipeline()).get("/health").json() == {"status": "ok"}


def test_ask_returns_answer_with_links():
    stub = StubPipeline()
    body = client(stub).post("/ask", json={"question": "how is it built?", "k": 3}).json()
    assert body["answer"] == "It builds [1]." and body["citations_valid"] is True
    assert body["citations"] == [{"n": 1, "title": "t", "url": "https://gitlab.com/x"}]
    assert body["intent"] is None and stub.asked == [("how is it built?", 3)]


def test_explain_adds_intent_and_timings():
    body = client(StubPipeline()).post("/ask", json={"question": "abc", "explain": True}).json()
    assert body["intent"]["search_query"] == "x" and "search" in body["timings_ms"]


def test_validation_and_errors_are_clean():
    c = client(StubPipeline(error=RuntimeError("neo4j down")))
    assert c.post("/ask", json={"question": "a"}).status_code == 422
    assert c.post("/ask", json={"question": "abc", "k": 99}).status_code == 422
    response = c.post("/ask", json={"question": "abc"})
    detail = response.json()["detail"]
    assert response.status_code == 502 and "RuntimeError" in detail
    assert "neo4j down" not in detail  # internals stay in the server log


def test_root_redirects_to_the_docs():
    response = client(StubPipeline()).get("/", follow_redirects=False)
    assert response.status_code in (302, 307) and response.headers["location"] == "/docs"


def test_unmet_conditions_are_returned_as_warnings():
    stub = StubPipeline()
    original = stub.ask

    def ask(question, k=8):
        answer = original(question, k)
        answer.retrieval.warnings.append("No result met all the requested conditions (x).")
        return answer

    stub.ask = ask
    body = client(stub).post("/ask", json={"question": "abc"}).json()
    assert body["warnings"] == ["No result met all the requested conditions (x)."]
