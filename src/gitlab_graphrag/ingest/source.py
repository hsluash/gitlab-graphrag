"""Read repositories through MCP tools.

The tool names and argument shapes of the GitLab MCP server live here and nowhere else,
so switching servers means editing this one module.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from gitlab_graphrag.ingest.models import FileContent, ProjectInfo, TreeEntry
from gitlab_graphrag.ingest.ratelimit import RateLimiter

log = logging.getLogger(__name__)
T = TypeVar("T")

_TRANSIENT = ("429", "502", "503", "504", "timed out", "timeout", "econnreset", "rate limit")
_RATE_LIMITED = ("429", "rate limit")
# GitLab's per-minute quotas reset on a one-minute window, so waiting must outlast it:
# 2+4+8+16+32 seconds of backoff plus the shared cooldown below.
_RETRY_ATTEMPTS = 6
_RATE_LIMIT_COOLDOWN_S = 30.0
_MAX_TREE_PAGES = 500


class McpCaller(Protocol):
    async def call_json(self, name: str, arguments: dict[str, Any] | None = None) -> Any: ...


@dataclass(frozen=True)
class ToolNames:
    get_project: str = "get_project"
    get_branch: str = "get_branch"
    get_tree: str = "get_repository_tree"
    get_file: str = "get_file_contents"
    list_projects: str = "list_projects"


class FileUnavailable(Exception):
    """A file could not be used (missing, a directory, or binary)."""


async def with_retries(
    fn: Callable[[], Awaitable[T]], attempts: int = 4, base_delay: float = 1.0
) -> T:
    """Retry transient failures (rate limits, gateway errors) with exponential backoff."""
    for attempt in range(1, attempts + 1):
        try:
            return await fn()
        except RuntimeError as exc:
            transient = any(marker in str(exc).lower() for marker in _TRANSIENT)
            if not transient or attempt == attempts:
                raise
            delay = base_delay * 2 ** (attempt - 1)
            log.warning("transient MCP error (%s); retry %d in %.1fs", exc, attempt, delay)
            await asyncio.sleep(delay)
    raise AssertionError("unreachable")


class GitLabSource:
    def __init__(
        self,
        client: McpCaller,
        tools: ToolNames | None = None,
        page_size: int = 100,
        limiter: RateLimiter | None = None,
        retry_base_delay: float = 2.0,
    ) -> None:
        self._client = client
        self._tools = tools or ToolNames()
        self._page_size = page_size
        self._limiter = limiter or RateLimiter(0)  # no pacing unless one is supplied
        self._retry_base_delay = retry_base_delay

    async def _call(self, tool: str, arguments: dict[str, Any]) -> Any:
        async def attempt() -> Any:
            await self._limiter.acquire()
            try:
                return await self._client.call_json(tool, arguments)
            except RuntimeError as exc:
                if any(marker in str(exc).lower() for marker in _RATE_LIMITED):
                    self._limiter.penalize(_RATE_LIMIT_COOLDOWN_S)  # pause all workers
                raise

        return await with_retries(
            attempt, attempts=_RETRY_ATTEMPTS, base_delay=self._retry_base_delay
        )

    async def get_project(self, path: str) -> ProjectInfo:
        data = await self._call(self._tools.get_project, {"project_id": path})
        return ProjectInfo.model_validate(data)

    async def discover_member_projects(self, per_page: int = 100) -> list[ProjectInfo]:
        """Projects the token is a member of. Only used by the explicit --membership mode."""
        found: list[ProjectInfo] = []
        page = 1
        while True:
            data = await self._call(
                self._tools.list_projects,
                {"membership": True, "archived": False, "per_page": per_page, "page": page},
            )
            if not data:
                break
            found.extend(ProjectInfo.model_validate(item) for item in data)
            if len(data) < per_page:
                break
            page += 1
        return found

    async def pin_commit(self, project: ProjectInfo) -> str:
        """Resolve the default branch to a commit SHA so every citation is a permalink."""
        if not project.default_branch:
            raise ValueError(f"{project.path_with_namespace} has no default branch (empty repo?)")
        data = await self._call(
            self._tools.get_branch,
            {"project_id": project.path_with_namespace, "branch_name": project.default_branch},
        )
        return str(data["commit"]["id"])

    async def list_blobs(self, project_path: str, sha: str) -> list[TreeEntry]:
        """All files (not directories) at the commit, following pagination."""
        args: dict[str, Any] = {
            "project_id": project_path,
            "ref": sha,
            "recursive": True,
            "per_page": self._page_size,
            "pagination": "keyset",
        }
        entries: list[TreeEntry] = []
        seen_tokens: set[str] = set()
        for _ in range(_MAX_TREE_PAGES):
            data = await self._call(self._tools.get_tree, args)
            # Without pagination opt-in the server returns a bare list.
            items = data if isinstance(data, list) else data.get("items", [])
            entries.extend(
                TreeEntry(path=item["path"], blob_id=item["id"])
                for item in items
                if item.get("type") == "blob"
            )
            token = None if isinstance(data, list) else data.get("next_page_token")
            next_page = None if isinstance(data, list) else data.get("next_page")
            if token and token not in seen_tokens:
                seen_tokens.add(token)
                args = {**args, "page_token": token}
            elif next_page:
                # The server fell back to offset pagination.
                args = {k: v for k, v in args.items() if k not in {"page_token", "pagination"}}
                args["page"] = int(next_page)
            else:
                return entries
        raise RuntimeError(f"tree for {project_path} exceeded {_MAX_TREE_PAGES} pages")

    async def read_file(self, project_path: str, path: str, sha: str, blob_id: str) -> FileContent:
        try:
            data = await self._call(
                self._tools.get_file, {"project_id": project_path, "file_path": path, "ref": sha}
            )
        except RuntimeError as exc:
            raise FileUnavailable(f"{path}: {exc}") from exc
        if isinstance(data, list):
            raise FileUnavailable(f"{path} is a directory")
        if data.get("encoding") != "utf8" or not isinstance(data.get("content"), str):
            raise FileUnavailable(f"{path} is not UTF-8 text")
        content = data["content"]
        return FileContent(
            path=path,
            blob_id=blob_id,  # the tree's id: it is the cache key
            size=int(data.get("size", len(content.encode("utf-8")))),
            content=content,
        )
