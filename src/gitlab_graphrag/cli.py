"""Command line entry point: `graphrag ...`."""

from __future__ import annotations

import asyncio
import json
from typing import Annotated

import typer

from gitlab_graphrag.config import get_settings
from gitlab_graphrag.mcp_client import connect

app = typer.Typer(help="GitLab knowledge graph + GraphRAG assistant.", no_args_is_help=True)


async def _probe(call: str | None, args_json: str, max_chars: int) -> None:
    settings = get_settings()
    async with asyncio.timeout(settings.mcp_startup_timeout_s), connect(settings) as client:
        tools = await client.list_tools()
        typer.echo(f"{len(tools)} tools exposed by the MCP server:\n")
        for t in sorted(tools, key=lambda t: t.name):
            required = ", ".join(t.required) or "not declared"
            typer.echo(f"- {t.name}  (required: {required})")
            if t.properties:
                typer.echo(f"    args: {', '.join(t.properties)}")
            if t.description:
                typer.echo(f"    {t.description[:110]}")
        if call:
            arguments = json.loads(args_json)
            typer.echo(f"\n>>> {call}({arguments})")
            text = await client.call_tool(call, arguments)
            suffix = "\n... [truncated]" if len(text) > max_chars else ""
            typer.echo(text[:max_chars] + suffix)


@app.callback()
def main() -> None:
    """GitLab knowledge graph + GraphRAG assistant."""


@app.command("mcp-probe")
def mcp_probe(
    call: Annotated[
        str | None, typer.Option(help="Optionally call this tool after listing.")
    ] = None,
    args: Annotated[str, typer.Option(help="JSON arguments for --call.")] = "{}",
    max_chars: Annotated[int, typer.Option(help="Truncate printed tool output.")] = 3000,
) -> None:
    """List the tools of the configured GitLab MCP server (and optionally call one).

    This is the M0 spike: it shows which tools exist for listing projects, walking trees and
    reading files, so the ingester can be written against what the server really offers.
    """
    asyncio.run(_probe(call, args, max_chars))


if __name__ == "__main__":
    app()
