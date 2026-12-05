from gitlab_graphrag.graph import rows as r
from gitlab_graphrag.ingest.models import SourceFile
from gitlab_graphrag.parse.project import parse_project

SHA = "d" * 40
WEB = "https://gitlab.com/g/p"


def src(path, content, language):
    return SourceFile(
        project="g/p",
        commit_sha=SHA,
        path=path,
        blob_id="b" * 40,
        size=len(content),
        language=language,
        url=f"{WEB}/-/blob/{SHA}/{path}",
        content=content,
    )


CI = """\
stages: [build, test]
include:
  - local: ci/extra.yml
  - project: other/group
    file: tpl.yml
.base:
  image: python:3.12
build:
  extends: .base
  stage: build
  script: [make]
test:
  stage: test
  needs: [build]
  trigger:
    include: ci/child.yml
  script: [pytest]
"""


def build():
    files = [
        src(
            "app/main.py",
            "import os\nimport requests\nfrom app import util\n\n"
            "def run():\n    return util.go()\n",
            "python",
        ),
        src("app/util.py", "def go():\n    return 1\n", "python"),
        src(".gitlab-ci.yml", CI, "yaml"),
        src("ci/extra.yml", "lint:\n  script: [ruff]\n", "yaml"),
        src("ci/child.yml", "child:\n  script: [echo]\n", "yaml"),
    ]
    header = {"project": "g/p", "commit_sha": SHA, "web_url": WEB, "default_branch": "main"}
    return r.build_rows(parse_project(header, files))


def test_keys_are_stable_and_unique_per_label():
    rows = build()
    assert "g/p|app/main.py" in rows.nodes["File"]
    assert "g/p|app/main.py|run" in rows.nodes["Symbol"]
    assert "g/p|.gitlab-ci.yml|build" in rows.nodes["Job"]
    assert "g/p|build" in rows.nodes["Stage"]


def test_repo_contains_every_file():
    rows = build()
    assert len(rows.rels[r.CONTAINS]) == len(rows.nodes["File"]) == 5


def test_imports_resolved_vs_external_and_stdlib_flag():
    rows = build()
    assert ("g/p|app/main.py", "g/p|app/util.py") in rows.rels[r.IMPORTS]
    pkgs = rows.nodes["Package"]
    assert pkgs["os"]["stdlib"] is True
    assert pkgs["requests"]["stdlib"] is False
    assert ("g/p|app/main.py", "requests") in rows.rels[r.IMPORTS_EXTERNAL]


def test_ci_graph_edges():
    rows = build()
    ci = "g/p|.gitlab-ci.yml"
    assert (f"{ci}|build", f"{ci}|.base") in rows.rels[r.EXTENDS]
    assert (f"{ci}|test", f"{ci}|build") in rows.rels[r.NEEDS]
    assert (f"{ci}|test", "g/p|ci/child.yml") in rows.rels[r.TRIGGERS]
    assert (ci, "g/p|ci/extra.yml") in rows.rels[r.INCLUDES]
    assert (f"{ci}|build", "g/p|build") in rows.rels[r.IN_STAGE]
    assert rows.nodes["File"][ci]["is_ci"] is True


def test_unresolved_include_becomes_external_ref_with_target_project():
    rows = build()
    refs = list(rows.nodes["ExternalRef"].values())
    assert [x["ref_project"] for x in refs] == ["other/group"]
    assert refs[0]["target"] == "tpl.yml"


def test_chunks_link_to_file_and_to_their_symbol_or_job():
    rows = build()
    chunk = next(c for c in rows.nodes["Chunk"].values() if c["symbol"] == "run")
    assert ("g/p|app/main.py", chunk["key"]) in rows.rels[r.FILE_HAS_CHUNK]
    assert ("g/p|app/main.py|run", chunk["key"]) in rows.rels[r.SYMBOL_HAS_CHUNK]
    assert "#L" in chunk["url"] and SHA in chunk["url"]
    job_chunk = next(c for c in rows.nodes["Chunk"].values() if c["job"] == "build")
    assert ("g/p|.gitlab-ci.yml|build", job_chunk["key"]) in rows.rels[r.JOB_HAS_CHUNK]


def test_every_node_and_relationship_endpoint_exists():
    rows = build()
    for spec, edges in rows.rels.items():
        for a, b in edges:
            assert a in rows.nodes[spec.src], (spec, a)
            assert b in rows.nodes[spec.dst], (spec, b)


def test_split_identifiers_and_search_text():
    assert r.split_identifiers("parseConfig load_user_data HTTPServer") == (
        "parse config load user data http server"
    )
    text = r.search_text("src/app/main.py", "run_job", "function", "def run_job(): pass")
    assert "src app main py" in text and "run job" in text
    assert len(r.search_text("a", "b", "c", "x" * 20000)) <= r.MAX_SEARCH_TEXT


def test_job_urls_point_at_line_ranges():
    rows = build()
    job = rows.nodes["Job"]["g/p|.gitlab-ci.yml|test"]
    assert job["url"].startswith(f"{WEB}/-/blob/{SHA}/.gitlab-ci.yml#L")
