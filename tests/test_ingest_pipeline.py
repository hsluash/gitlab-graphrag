import asyncio
import json

import pytest

from gitlab_graphrag.cli import read_projects_file
from gitlab_graphrag.ingest.pipeline import (
    IngestOptions,
    PrivateProjectError,
    ingest_project,
    snapshot_path,
)
from gitlab_graphrag.ingest.source import GitLabSource

from fakes import FakeGitLab

FILES = {
    ".gitlab-ci.yml": "test:\n  script: pytest\n",
    ".env": "SECRET=1\n",
    "app/main.py": "def main():\n    return 1\n",
    "README.md": "# Demo\n",
    "logo.png": "binary",
    "package-lock.json": "{}",
    "keys.txt": "-----BEGIN RSA PRIVATE KEY-----\nabc\n",
    "big.py": "x = 1\n" * 100,
}


def options(tmp_path, **kw):
    return IngestOptions(out_dir=tmp_path / "snap", cache_dir=tmp_path / "cache", **kw)


def run_ingest(fake, tmp_path, **kw):
    opts = options(tmp_path, **kw)
    stats = asyncio.run(ingest_project(GitLabSource(fake), fake.project, opts))
    return stats, snapshot_path(opts.out_dir, fake.project)


def read_lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_snapshot_contains_only_safe_useful_files(tmp_path):
    fake = FakeGitLab(FILES, page_size=3)
    stats, path = run_ingest(fake, tmp_path, max_file_bytes=200)
    lines = read_lines(path)
    header, files = lines[0], lines[1:]

    assert header["type"] == "project" and header["commit_sha"] == "c" * 40
    assert [f["path"] for f in files] == [".gitlab-ci.yml", "README.md", "app/main.py"]
    # the committed .env, the private key and the lockfile never reach the snapshot
    assert not any(f["path"] in {".env", "keys.txt", "package-lock.json"} for f in files)
    assert stats.skipped["secret-looking-name"] == 1
    assert stats.skipped["lockfile"] == 1
    assert stats.skipped["not-text-like"] == 1  # logo.png
    assert stats.skipped["contains-secret"] == 1  # keys.txt (a .txt with a private key)
    assert stats.skipped["too-large"] == 1  # big.py is 600 bytes
    assert stats.written == 3


def test_snapshot_lines_carry_permalinks_and_language(tmp_path):
    fake = FakeGitLab({"app/main.py": "x = 1\n"})
    _, path = run_ingest(fake, tmp_path)
    file_line = read_lines(path)[1]
    assert file_line["url"] == f"https://gitlab.com/grp/proj/-/blob/{'c' * 40}/app/main.py"
    assert file_line["language"] == "python"
    assert file_line["blob_id"] and file_line["content"] == "x = 1\n"


def test_second_run_is_served_from_the_cache(tmp_path):
    fake = FakeGitLab({"a.py": "x = 1\n", "b.py": "y = 2\n"})
    first, _ = run_ingest(fake, tmp_path)
    assert first.downloaded == 2 and first.cache_hits == 0
    reads_before = fake.count("get_file_contents")

    second, _ = run_ingest(fake, tmp_path)
    assert second.downloaded == 0 and second.cache_hits == 2
    assert fake.count("get_file_contents") == reads_before


def test_private_projects_are_refused_by_default(tmp_path):
    fake = FakeGitLab({"a.py": "x"}, visibility="private")
    with pytest.raises(PrivateProjectError, match="--include-private"):
        run_ingest(fake, tmp_path)
    assert fake.count("get_repository_tree") == 0  # refused before reading any code


def test_private_projects_can_be_allowed_explicitly(tmp_path):
    fake = FakeGitLab({"a.py": "x"}, visibility="private")
    stats, _ = run_ingest(fake, tmp_path, include_private=True)
    assert stats.written == 1


def test_file_cap_keeps_ci_and_readme_first(tmp_path):
    files = {f"src/m{i}.py": f"v = {i}\n" for i in range(10)}
    files[".gitlab-ci.yml"] = "job:\n  script: x\n"
    files["README.md"] = "# r\n"
    stats, path = run_ingest(FakeGitLab(files), tmp_path, max_files=3)
    kept = [f["path"] for f in read_lines(path)[1:]]
    assert ".gitlab-ci.yml" in kept and "README.md" in kept
    assert stats.skipped["over-file-cap"] == 9


def test_unreadable_files_are_skipped_not_fatal(tmp_path):
    fake = FakeGitLab({"ok.py": "x = 1\n", "weird.py": "zz"}, binary={"weird.py"})
    stats, path = run_ingest(fake, tmp_path)
    assert [f["path"] for f in read_lines(path)[1:]] == ["ok.py"]
    assert stats.skipped["unreadable-or-binary"] == 1


def test_read_projects_file_ignores_comments_and_blanks(tmp_path):
    f = tmp_path / "projects.txt"
    f.write_text("# header\n\ngrp/a\n  grp/b  # trailing\n", encoding="utf-8")
    assert read_projects_file(f) == ["grp/a", "grp/b"]


def cache_bytes(tmp_path):
    return b"".join(f.read_bytes() for f in (tmp_path / "cache").rglob("*") if f.is_file())


def test_content_that_looks_like_a_credential_is_never_written_to_the_cache(tmp_path):
    fake = FakeGitLab({"keys.txt": "-----BEGIN RSA PRIVATE KEY-----\nabc\n", "a.py": "x = 1\n"})
    stats, _ = run_ingest(fake, tmp_path)
    assert stats.skipped["contains-secret"] == 1
    assert b"PRIVATE KEY" not in cache_bytes(tmp_path)
    assert b"x = 1" in cache_bytes(tmp_path)  # ordinary files are still cached


def test_a_refused_file_is_not_downloaded_again(tmp_path):
    fake = FakeGitLab({"keys.txt": "-----BEGIN RSA PRIVATE KEY-----\nabc\n"})
    run_ingest(fake, tmp_path)
    reads = fake.count("get_file_contents")
    second, _ = run_ingest(fake, tmp_path)
    assert fake.count("get_file_contents") == reads
    assert second.skipped["contains-secret"] == 1 and second.downloaded == 0


def test_a_credential_cached_by_an_older_version_is_purged_on_the_next_run(tmp_path):
    from gitlab_graphrag.ingest.cache import BlobCache
    from gitlab_graphrag.ingest.models import FileContent

    from fakes import blob_sha

    text = "-----BEGIN RSA PRIVATE KEY-----\nabc\n"
    fake = FakeGitLab({"keys.txt": text})
    BlobCache(tmp_path / "cache").put(
        FileContent(path="keys.txt", blob_id=blob_sha(text), size=len(text), content=text)
    )
    assert b"PRIVATE KEY" in cache_bytes(tmp_path)  # the leftover from before the fix

    stats, _ = run_ingest(fake, tmp_path)
    assert stats.skipped["contains-secret"] == 1
    assert b"PRIVATE KEY" not in cache_bytes(tmp_path)
