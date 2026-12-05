"""A fake MCP client that answers like the real GitLab MCP server (v3.1.2 response shapes)."""

from __future__ import annotations

import hashlib
from typing import Any


def blob_sha(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()  # noqa: S324 - mimics git, not security


class FakeGitLab:
    def __init__(
        self,
        files: dict[str, str],
        visibility: str = "public",
        project: str = "grp/proj",
        page_size: int = 2,
        binary: set[str] | None = None,
    ) -> None:
        self.files = files
        self.visibility = visibility
        self.project = project
        self.page_size = page_size
        self.binary = binary or set()
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def count(self, tool: str) -> int:
        return sum(1 for name, _ in self.calls if name == tool)

    async def call_json(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        args = arguments or {}
        self.calls.append((name, args))
        handler = getattr(self, f"_{name}", None)
        if handler is None:
            raise RuntimeError(f"unknown tool {name}")
        return handler(args)

    def _get_project(self, args):
        return {
            "id": "123",
            "path_with_namespace": self.project,
            "web_url": f"https://gitlab.com/{self.project}",
            "default_branch": "main",
            "visibility": self.visibility,
        }

    def _get_branch(self, args):
        return {"name": "main", "commit": {"id": "c" * 40}}

    def _get_repository_tree(self, args):
        paths = sorted(self.files)
        start = int(args["page_token"]) if args.get("page_token") else 0
        chunk = paths[start : start + self.page_size]
        items = [
            {"id": blob_sha(self.files[p]), "name": p.split("/")[-1], "type": "blob", "path": p}
            for p in chunk
        ]
        # a directory entry the ingester must ignore
        items.append({"id": "d" * 40, "name": "dir", "type": "tree", "path": "dir"})
        nxt = start + self.page_size
        result: dict[str, Any] = {"items": items}
        if nxt < len(paths):
            result["next_page_token"] = str(nxt)
        return result

    def _get_file_contents(self, args):
        path = args["file_path"]
        if path not in self.files:
            raise RuntimeError(f"File not found: {path}")
        text = self.files[path]
        if path in self.binary:
            return {"file_path": path, "encoding": "base64", "content": "AAEC", "size": 3}
        return {
            "file_path": path,
            "encoding": "utf8",
            "content": text,
            "size": len(text.encode()),
            "blob_id": blob_sha(text),
        }


class FakeReader:
    """Stands in for GraphReader: answers by substring of the query and records every call."""

    def __init__(self, routes=None):
        self.routes = routes or []  # list of (substring, rows or callable(params) -> rows)
        self.calls = []

    def run(self, query, **params):
        self.calls.append((query, params))
        for needle, answer in self.routes:
            if needle in query:
                return answer(params) if callable(answer) else answer
        return []

    def queries(self):
        return [q for q, _ in self.calls]


class FakeLLM:
    """Replies with a fixed string, or with responder(system, user, json_mode) when given."""

    def __init__(self, reply="{}", error=None, responder=None):
        self.reply, self.error, self.responder, self.prompts = reply, error, responder, []

    def complete(self, system, user, *, json_mode=False):
        self.prompts.append((system, user))
        if self.error:
            raise self.error
        if self.responder:
            return self.responder(system, user, json_mode)
        return self.reply


class FakeEmbedder:
    dim = 3

    def embed(self, texts):
        return [[1.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]
