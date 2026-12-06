import asyncio

import pytest

from gitlab_graphrag.ingest.cache import BlobCache
from gitlab_graphrag.ingest.models import FileContent
from gitlab_graphrag.ingest.source import FileUnavailable, GitLabSource, with_retries

from fakes import FakeGitLab, blob_sha

FILES = {"a.py": "x = 1\n", "b.py": "y = 2\n", "c.md": "# c\n", "d.yml": "k: v\n", "e.py": "z\n"}


def run(coro):
    return asyncio.run(coro)


def test_list_blobs_follows_keyset_pagination_and_skips_directories():
    fake = FakeGitLab(FILES, page_size=2)
    entries = run(GitLabSource(fake).list_blobs("grp/proj", "c" * 40))
    assert sorted(e.path for e in entries) == sorted(FILES)
    assert fake.count("get_repository_tree") == 3  # 5 files / 2 per page
    first_args = fake.calls[0][1]
    assert first_args["pagination"] == "keyset" and first_args["recursive"] is True


def test_list_blobs_accepts_the_legacy_bare_list_response():
    class Legacy:
        async def call_json(self, name, arguments=None):
            return [{"id": "a" * 40, "type": "blob", "path": "x.py"}]

    entries = run(GitLabSource(Legacy()).list_blobs("p", "sha"))
    assert [e.path for e in entries] == ["x.py"]


def test_list_blobs_falls_back_to_offset_pagination():
    pages = [
        {"items": [{"id": "a" * 40, "type": "blob", "path": "1.py"}], "next_page": "2"},
        {"items": [{"id": "b" * 40, "type": "blob", "path": "2.py"}]},
    ]
    seen = []

    class Offset:
        async def call_json(self, name, arguments=None):
            seen.append(dict(arguments))
            return pages[len(seen) - 1]

    entries = run(GitLabSource(Offset()).list_blobs("p", "sha"))
    assert [e.path for e in entries] == ["1.py", "2.py"]
    assert seen[1]["page"] == 2 and "pagination" not in seen[1]


def test_pin_commit_returns_the_branch_head_sha():
    fake = FakeGitLab(FILES)
    source = GitLabSource(fake)
    project = run(source.get_project("grp/proj"))
    assert run(source.pin_commit(project)) == "c" * 40


def test_read_file_returns_text_and_uses_tree_blob_id():
    fake = FakeGitLab(FILES)
    got = run(GitLabSource(fake).read_file("grp/proj", "a.py", "c" * 40, blob_sha(FILES["a.py"])))
    assert got.content == "x = 1\n" and got.blob_id == blob_sha(FILES["a.py"])


def test_read_file_rejects_binary_missing_and_directories():
    fake = FakeGitLab({"img.dat": "zz"}, binary={"img.dat"})
    source = GitLabSource(fake)
    with pytest.raises(FileUnavailable, match="not UTF-8"):
        run(source.read_file("grp/proj", "img.dat", "s", "a" * 40))
    with pytest.raises(FileUnavailable, match="not found"):
        run(source.read_file("grp/proj", "missing.py", "s", "a" * 40))

    class Dir:
        async def call_json(self, name, arguments=None):
            return [{"name": "x"}]

    with pytest.raises(FileUnavailable, match="directory"):
        run(GitLabSource(Dir()).read_file("p", "d", "s", "a" * 40))


def test_retries_only_transient_errors():
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("MCP tool error: 429 Too Many Requests")
        return "ok"

    assert run(with_retries(flaky, attempts=4, base_delay=0)) == "ok"
    assert calls["n"] == 3

    async def permanent():
        calls["n"] += 1
        raise RuntimeError("MCP tool error: 404 not found")

    calls["n"] = 0
    with pytest.raises(RuntimeError):
        run(with_retries(permanent, attempts=4, base_delay=0))
    assert calls["n"] == 1


def test_blob_cache_round_trip_and_rejects_bad_ids(tmp_path):
    cache = BlobCache(tmp_path)
    blob = "ab" + "c" * 38
    assert cache.get(blob) is None
    cache.put(FileContent(path="a.py", blob_id=blob, size=3, content="abc"))
    assert cache.get(blob).content == "abc"
    assert cache.get("../../etc/passwd") is None
    with pytest.raises(ValueError):
        cache.put(FileContent(path="x", blob_id="../evil", size=1, content="x"))


def test_blob_cache_treats_corrupt_entry_as_miss(tmp_path):
    cache = BlobCache(tmp_path)
    blob = "ab" + "d" * 38
    path = tmp_path / "blobs" / "ab" / f"{blob}.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    assert cache.get(blob) is None


def test_discover_member_projects_pages_through_membership_results():
    def project(n):
        return {
            "id": n,
            "path_with_namespace": f"g/p{n}",
            "web_url": f"https://gitlab.com/g/p{n}",
            "default_branch": "main",
            "visibility": "public" if n % 2 else "private",
        }

    pages = {1: [project(1), project(2)], 2: [project(3)]}
    seen = []

    class Client:
        async def call_json(self, name, arguments=None):
            seen.append((name, dict(arguments)))
            return pages.get(arguments["page"], [])

    found = run(GitLabSource(Client()).discover_member_projects(per_page=2))
    assert [p.path_with_namespace for p in found] == ["g/p1", "g/p2", "g/p3"]
    assert [p.is_public for p in found] == [True, False, True]
    assert all(args["membership"] is True and args["archived"] is False for _, args in seen)
    assert [args["page"] for _, args in seen] == [1, 2]
