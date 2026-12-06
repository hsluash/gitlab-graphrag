"""Thin async wrapper around an MCP stdio client for the GitLab MCP server.

Everything that reads from GitLab goes through this class, so the rest of the code never
depends on a particular MCP server implementation. Tool names differ between servers, which
is why `list_tools` and `call_tool` are generic and the ingester maps names in one place.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gitlab_graphrag.config import Settings


@dataclass(frozen=True)
class ToolInfo:
    name: str
    description: str
    required: tuple[str, ...]
    properties: tuple[str, ...]


def _attr(obj: Any, snake: str, camel: str, default: Any = None) -> Any:
    """Read a field that is camelCase in mcp 1.x and snake_case in mcp 2.x."""
    value = getattr(obj, snake, None)
    if value is None:
        value = getattr(obj, camel, None)
    return default if value is None else value


def summarize_tool(tool: Any) -> ToolInfo:
    """Reduce an MCP Tool object to the few fields we need to choose and call tools."""
    schema = _attr(tool, "input_schema", "inputSchema", {})
    description = (getattr(tool, "description", "") or "").strip().splitlines()
    return ToolInfo(
        name=tool.name,
        description=description[0] if description else "",
        required=tuple(schema.get("required", [])),
        properties=tuple(sorted(schema.get("properties", {}))),
    )


def result_text(result: Any) -> str:
    """Join the text blocks of a tool result. Raises if the server flagged an error."""
    parts = [block.text for block in result.content if getattr(block, "type", "") == "text"]
    text = "\n".join(parts)
    if _attr(result, "is_error", "isError", False):
        raise RuntimeError(f"MCP tool error: {text[:500]}")
    return text


# The MCP server is a third-party process, so it gets an allowlist, not the whole environment:
# what npx and node need to run (PATH, home and temp directories, proxy and certificate
# settings, npm configuration, Windows system variables, locale), and nothing else. Any other
# variable it genuinely needs can be named in MCP_PASSTHROUGH_ENV.
_PASSED = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "LANG", "TZ", "TMPDIR", "TMP", "TEMP",
    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
    "PATHEXT", "OS", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
}  # fmt: skip
_PASSED_PREFIXES = ("LC_", "NODE_", "NPM_CONFIG_", "NVM_", "XDG_", "VOLTA_", "FNM_", "ASDF_")


def server_env(settings: Settings) -> dict[str, str]:
    """Environment for the MCP subprocess. Read-only mode is forced on."""
    extra = {
        name.strip().upper() for name in settings.mcp_passthrough_env.split(",") if name.strip()
    }
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in _PASSED or k.upper() in extra or k.upper().startswith(_PASSED_PREFIXES)
    }
    env.update(
        {
            "GITLAB_PERSONAL_ACCESS_TOKEN": settings.require_gitlab_token(),
            "GITLAB_API_URL": settings.gitlab_api_url,
            "GITLAB_PERMISSION_MODE": "readonly",
        }
    )
    return env


class GitLabMCP:
    def __init__(self, session: ClientSession) -> None:
        self._session = session

    async def list_tools(self) -> list[ToolInfo]:
        response = await self._session.list_tools()
        return [summarize_tool(t) for t in response.tools]

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> str:
        result = await self._session.call_tool(name, arguments or {})
        return result_text(result)

    async def call_json(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        """Call a tool whose text result is JSON."""
        return json.loads(await self.call_tool(name, arguments))


@asynccontextmanager
async def connect(settings: Settings) -> AsyncIterator[GitLabMCP]:
    """Start the MCP server as a subprocess and yield an initialised client.

    The server's own log output goes to `<cache_dir>/mcp-server.log` instead of the
    terminal, where it would bury our messages.
    """
    params = StdioServerParameters(
        command=settings.mcp_command,
        args=settings.mcp_args_list,
        env=server_env(settings),
    )
    log_path = Path(settings.cache_dir) / "mcp-server.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as errlog:
        async with (
            stdio_client(params, errlog=errlog) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield GitLabMCP(session)
