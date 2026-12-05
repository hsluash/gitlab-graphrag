from gitlab_graphrag.query.intent import PropertyFilter
from gitlab_graphrag.query.postfilter import apply_to_neighbors, hit_passes
from gitlab_graphrag.query.traverse import Edge, Subgraph, expand

from fakes import FakeReader


def job(key, stage, image="python:3.12"):
    return {"key": key, "label": "Job", "name": key, "stage": stage, "image": image}


def test_hit_must_satisfy_filters_through_chunk_or_owner():
    chunk = {"kind": "ci_job", "language": "yaml", "path": ".gitlab-ci.yml"}
    owner = job("j", "test")
    stage_test = [PropertyFilter(property="stage", value="test")]
    assert hit_passes(chunk, owner, stage_test)
    assert not hit_passes(chunk, job("j", "build"), stage_test)
    # a Python chunk has no stage at all, so it is not what "jobs in the test stage" asks for
    py_chunk = {"kind": "function", "language": "python", "path": "a.py"}
    py_owner = {"label": "Symbol", "key": "s", "name": "f", "kind": "function"}
    assert not hit_passes(py_chunk, py_owner, stage_test)


def test_filter_operators_are_case_insensitive_and_typed():
    chunk = {"kind": "ci_job", "language": "yaml", "path": "x"}
    assert hit_passes(
        chunk,
        job("j", "test", "Python:3.12"),
        [PropertyFilter(property="image", op="contains", value="python")],
    )
    assert hit_passes(
        chunk, job("j", "test"), [PropertyFilter(property="stage", op="not_eq", value="build")]
    )
    hidden = {**job("j", "test"), "hidden": True}
    assert hit_passes(chunk, hidden, [PropertyFilter(property="hidden", value="true")])
    missing = job("j", "test", None)
    missing.pop("image")
    assert not hit_passes(chunk, missing, [PropertyFilter(property="image", op="eq", value="x")])


def test_neighbors_failing_a_supported_filter_are_dropped_with_their_edges():
    graph = Subgraph(
        nodes={
            "seed": job("seed", "test"),
            "ok": job("ok", "test"),
            "bad": job("bad", "build"),
            "pkg": {"key": "pkg", "label": "Package", "name": "os"},
        },
        edges=[Edge("seed", "NEEDS", "ok"), Edge("seed", "NEEDS", "bad"), Edge("seed", "X", "pkg")],
    )
    apply_to_neighbors(graph, {"seed"}, [PropertyFilter(property="stage", value="test")])
    assert set(graph.nodes) == {"seed", "ok", "pkg"}
    assert graph.edges == [Edge("seed", "NEEDS", "ok"), Edge("seed", "X", "pkg")]


def test_expand_maps_chunks_to_owners_and_collects_directed_edges():
    reader = FakeReader(
        [
            (
                "OPTIONAL MATCH (o)",
                [
                    {"chunk": "c1", "owner": "g|ci|build", "label": "Job"},
                    {"chunk": "c2", "owner": None, "label": "File"},
                ],
            ),
            (
                "RETURN s {",
                [
                    {
                        "node": {"key": "g|ci|build", "name": "build", "stage": "build"},
                        "labels": ["Job"],
                    }
                ],
            ),
            (
                "MATCH (s)-[r]-(n)",
                [
                    {
                        "seed": "g|ci|build",
                        "rel": "EXTENDS",
                        "outgoing": True,
                        "labels": ["Job"],
                        "node": {"key": "g|ci|.base", "name": ".base"},
                    },
                    {
                        "seed": "g|ci|build",
                        "rel": "NEEDS",
                        "outgoing": False,
                        "labels": ["Job"],
                        "node": {"key": "g|ci|test", "name": "test"},
                    },
                ],
            ),
        ]
    )
    graph = expand(reader, ["c1", "c2"], ["EXTENDS", "NEEDS", "BOGUS"])
    assert graph.owner_of == {"c1": "g|ci|build"}
    assert Edge("g|ci|build", "EXTENDS", "g|ci|.base") in graph.edges
    assert Edge("g|ci|test", "NEEDS", "g|ci|build") in graph.edges
    assert graph.nodes["g|ci|build"]["label"] == "Job"
    rels = next(p["rels"] for q, p in reader.calls if "MATCH (s)-[r]-(n)" in q)
    assert rels == ["EXTENDS", "NEEDS"]


def test_expand_caps_neighbors_per_seed():
    rows = [
        {
            "seed": "s",
            "rel": "IMPORTS",
            "outgoing": True,
            "labels": ["File"],
            "node": {"key": f"n{i}"},
        }
        for i in range(30)
    ]
    reader = FakeReader(
        [
            ("OPTIONAL MATCH (o)", [{"chunk": "c", "owner": "s", "label": "File"}]),
            ("RETURN s {", [{"node": {"key": "s"}, "labels": ["File"]}]),
            ("MATCH (s)-[r]-(n)", rows),
        ]
    )
    graph = expand(reader, ["c"], ["IMPORTS"])
    assert len(graph.edges) == 10
