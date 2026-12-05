import json

from gitlab_graphrag.ingest.models import ProjectInfo, SourceFile
from gitlab_graphrag.parse.chunking import FileCtx, markdown_chunks, window_chunks
from gitlab_graphrag.parse.models import ImportRef
from gitlab_graphrag.parse.project import parse_project, read_snapshot
from gitlab_graphrag.parse.resolve import ModuleIndex, resolve_imports

SHA = "c" * 40
WEB = "https://gitlab.com/g/p"


def source(path, content, language):
    return SourceFile(
        project="g/p",
        commit_sha=SHA,
        path=path,
        blob_id="a" * 40,
        size=len(content),
        language=language,
        url=f"{WEB}/-/blob/{SHA}/{path}",
        content=content,
    )


def md_ctx(text):
    return FileCtx("g/p", SHA, WEB, "README.md", "markdown", text.splitlines())


def test_markdown_sections_follow_headings_and_ignore_fenced_hashes():
    text = (
        "intro line\n# Title\ntext\n## Install\n```bash\n# not a heading\npip install x\n```\n"
        "## Usage\nrun it\n"
    )
    chunks = markdown_chunks(md_ctx(text))
    assert [c.name for c in chunks] == ["(intro)", "Title", "Title > Install", "Title > Usage"]
    install = chunks[2]
    assert "# not a heading" in install.text and install.start_line == 4 and install.end_line == 8


def test_markdown_without_headings_is_one_section():
    chunks = markdown_chunks(md_ctx("just text\nmore text\n"))
    assert len(chunks) == 1 and chunks[0].kind == "section"


def test_window_chunks_cover_the_whole_file():
    text = "\n".join(f"line {i}" for i in range(130))
    ctx = FileCtx("g/p", SHA, WEB, "notes.txt", "text", text.splitlines())
    chunks = window_chunks(ctx)
    assert chunks[0].start_line == 1 and chunks[-1].end_line == 130
    assert all(c.kind == "window" for c in chunks)


def idx(*paths):
    return ModuleIndex(paths)


def resolve(imp, importer, *paths):
    resolve_imports([imp], importer, idx(*paths))
    return imp.resolved_paths


def test_absolute_imports_resolve_in_src_layouts():
    paths = ["src/pkg/__init__.py", "src/pkg/util.py", "src/pkg/sub/mod.py", "app.py"]
    assert resolve(ImportRef(module="pkg.util", names=["f"]), "app.py", *paths) == [
        "src/pkg/util.py"
    ]
    assert resolve(ImportRef(module="pkg"), "app.py", *paths) == ["src/pkg/__init__.py"]


def test_from_package_import_submodule_resolves_to_the_submodule():
    paths = ["pkg/__init__.py", "pkg/util.py", "app.py"]
    assert resolve(ImportRef(module="pkg", names=["util"]), "app.py", *paths) == ["pkg/util.py"]


def test_third_party_and_stdlib_imports_stay_unresolved():
    assert resolve(ImportRef(module="os"), "app.py", "app.py") == []
    assert resolve(ImportRef(module="requests", names=["get"]), "app.py", "app.py") == []


def test_relative_imports():
    paths = ["pkg/__init__.py", "pkg/a.py", "pkg/b.py", "pkg/sub/c.py", "pkg/sub/__init__.py"]
    assert resolve(ImportRef(module="b", level=1), "pkg/a.py", *paths) == ["pkg/b.py"]
    assert resolve(ImportRef(module="", names=["b"], level=1), "pkg/a.py", *paths) == ["pkg/b.py"]
    assert resolve(ImportRef(module="a", names=["func"], level=2), "pkg/sub/c.py", *paths) == [
        "pkg/a.py"
    ]
    # attributes of a package come from its __init__
    assert resolve(ImportRef(module="", names=["CONST"], level=1), "pkg/a.py", *paths) == [
        "pkg/__init__.py"
    ]


def test_ambiguous_module_names_prefer_the_nearest_directory():
    paths = ["svc_a/utils.py", "svc_b/utils.py", "svc_b/main.py"]
    assert resolve(ImportRef(module="utils"), "svc_b/main.py", *paths) == ["svc_b/utils.py"]


def test_a_file_never_resolves_to_itself():
    assert resolve(ImportRef(module="mod"), "pkg/mod.py", "pkg/mod.py") == []


def test_parse_project_end_to_end(tmp_path):
    files = [
        source(
            "app/main.py", "from app import util\n\n\ndef run():\n    return util.go()\n", "python"
        ),
        source("app/util.py", "def go():\n    return 1\n", "python"),
        source(".gitlab-ci.yml", "test:\n  script:\n    - pytest\n", "yaml"),
        source("config.yml", "key: value\n", "yaml"),
        source("README.md", "# Title\nbody\n", "markdown"),
        source("broken.py", "def (:\n", "python"),
    ]
    header = ProjectInfo(
        id="1", path_with_namespace="g/p", web_url=WEB, default_branch="main", visibility="public"
    )
    snapshot = tmp_path / "g__p.jsonl"
    head = {
        "type": "project",
        "project": header.path_with_namespace,
        "web_url": WEB,
        "default_branch": "main",
        "commit_sha": SHA,
    }
    snapshot.write_text(
        "\n".join([json.dumps(head), *(f.model_dump_json() for f in files)]) + "\n",
        encoding="utf-8",
    )

    loaded_header, loaded = read_snapshot(snapshot)
    project = parse_project(loaded_header, loaded)
    by_path = {f.path: f for f in project.files}

    assert by_path["app/main.py"].imports[0].resolved_paths == ["app/util.py"]
    assert [s.qualname for s in by_path["app/main.py"].symbols] == ["run"]
    assert by_path[".gitlab-ci.yml"].ci.jobs[0].name == "test"
    assert by_path["config.yml"].ci is None and by_path["config.yml"].chunks[0].kind == "window"
    assert by_path["README.md"].chunks[0].name == "Title"
    assert by_path["broken.py"].parse_error and by_path["broken.py"].chunks
    assert all(c.url.startswith(WEB) for f in project.files for c in f.chunks)
