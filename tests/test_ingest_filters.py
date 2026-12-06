import pytest

from gitlab_graphrag.ingest.filters import (
    classify,
    contains_secret,
    language_of,
    priority,
)
from gitlab_graphrag.ingest.urls import blob_url


@pytest.mark.parametrize(
    "path",
    [
        "app.py",
        "src/pkg/mod.py",
        "README.md",
        ".gitlab-ci.yml",
        "templates/gitlab-ci-python.yml",
        "Dockerfile",
        "docker/Dockerfile.dev",
        "Makefile",
        "Procfile",
        ".env.example",
        "pyproject.toml",
    ],
)
def test_useful_files_are_kept(path):
    assert classify(path).keep, path


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        (".env", "secret-looking-name"),
        ("config/.env.production", "secret-looking-name"),
        ("deploy/server.pem", "secret-looking-name"),
        ("id_rsa", "secret-looking-name"),
        ("package-lock.json", "lockfile"),
        ("node_modules/x/index.js", "denied-directory"),
        ("static/app.min.js", "minified"),
        ("logo.png", "not-text-like"),
        ("data.bin", "not-text-like"),
    ],
)
def test_risky_or_useless_files_are_skipped(path, reason):
    decision = classify(path)
    assert not decision.keep
    assert decision.reason == reason


def test_secret_content_detection():
    assert contains_secret("-----BEGIN RSA PRIVATE KEY-----\nabc")
    assert contains_secret("token = glpat-" + "a" * 20)
    assert contains_secret("AKIA" + "A" * 16)
    assert not contains_secret("def add(a, b):\n    return a + b\n")


def test_language_detection():
    assert language_of("a/b.py") == "python"
    assert language_of("Dockerfile") == "dockerfile"
    assert language_of("docker/Dockerfile.dev") == "dockerfile"
    assert language_of(".gitlab-ci.yml") == "yaml"


def test_ci_and_readme_sort_first():
    paths = ["src/a.py", "README.md", ".gitlab-ci.yml", "docs/x.rst"]
    assert sorted(paths, key=priority)[:2] == [".gitlab-ci.yml", "README.md"]


def test_blob_url_builds_permalinks():
    base = "https://gitlab.com/group/proj"
    assert blob_url(base, "abc", "src/a b.py") == f"{base}/-/blob/abc/src/a%20b.py"
    assert blob_url(base + "/", "abc", "a.py", 3) == f"{base}/-/blob/abc/a.py#L3"
    assert blob_url(base, "abc", "a.py", 3, 9) == f"{base}/-/blob/abc/a.py#L3-9"
    assert blob_url(base, "abc", "a.py", 4, 4).endswith("#L4")


def test_more_common_token_formats_are_caught_and_ordinary_text_is_not():
    for token in (
        "AIza" + "a" * 35,
        "xoxb-" + "1" * 12,
        "github_pat_" + "a" * 30,
        "ghs_" + "a" * 36,
        "sk_live_" + "a" * 24,
        "sk-" + "a" * 40,
    ):
        assert contains_secret(f"key = {token}"), token
    assert not contains_secret("see the task-queue docs and risk-assessment notes")
    assert not contains_secret("password: ${DB_PASSWORD}")  # a reference, not a value
