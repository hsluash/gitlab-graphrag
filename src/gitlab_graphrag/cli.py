"""Command line entry point: `graphrag ...`."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Annotated

import typer

from gitlab_graphrag.config import get_settings
from gitlab_graphrag.ingest.pipeline import IngestOptions, PrivateProjectError, ingest_project
from gitlab_graphrag.ingest.ratelimit import RateLimiter
from gitlab_graphrag.ingest.source import GitLabSource
from gitlab_graphrag.mcp_client import connect
from gitlab_graphrag.parse.project import parse_project, read_snapshot, snapshot_files

log = logging.getLogger(__name__)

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


def read_projects_file(path: Path) -> list[str]:
    """One project path per line; blank lines and # comments are ignored."""
    lines = (
        line.split("#", 1)[0].strip() for line in path.read_text(encoding="utf-8").splitlines()
    )
    return [line for line in lines if line]


async def _ingest(projects: list[str], membership: bool, include_private: bool) -> int:
    settings = get_settings()
    options = IngestOptions(
        out_dir=Path(settings.data_dir) / "snapshots",
        cache_dir=Path(settings.cache_dir),
        max_file_bytes=settings.ingest_max_file_bytes,
        max_files=settings.ingest_max_files,
        concurrency=settings.ingest_concurrency,
        include_private=include_private,
    )
    failures = 0
    async with connect(settings) as client:
        source = GitLabSource(client, limiter=RateLimiter(settings.ingest_requests_per_minute))
        if membership:
            found = await source.discover_member_projects()
            typer.echo(f"{len(found)} projects visible to the token via membership.")
            projects = [p.path_with_namespace for p in found] + projects
        for path in dict.fromkeys(projects):  # de-duplicate, keep order
            try:
                stats = await ingest_project(
                    source, path, options, progress=lambda m: typer.echo(m, err=True)
                )
                typer.echo(stats.summary())
            except PrivateProjectError as exc:
                failures += 1
                typer.echo(f"SKIPPED {path}: {exc}", err=True)
            except Exception as exc:  # one bad project must not stop the others
                failures += 1
                log.exception("failed to ingest %s", path)
                typer.echo(f"FAILED {path}: {exc}", err=True)
    return failures


@app.callback()
def main() -> None:
    """GitLab knowledge graph + GraphRAG assistant."""
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")


@app.command("ingest")
def ingest(
    project: Annotated[
        list[str] | None, typer.Option("--project", "-p", help="Project path; repeatable.")
    ] = None,
    projects_file: Annotated[Path, typer.Option(help="File listing project paths.")] = Path(
        "configs/projects.txt"
    ),
    membership: Annotated[
        bool, typer.Option(help="Also ingest every project the token is a member of.")
    ] = False,
    include_private: Annotated[
        bool, typer.Option(help="Allow private projects (their code goes to Neo4j and the LLM).")
    ] = False,
) -> None:
    """Read projects through MCP and write a JSONL snapshot under data/snapshots/."""
    if project:
        paths = project
    elif projects_file.exists():
        paths = read_projects_file(projects_file)
    else:
        paths = []
    if not paths and not membership:
        raise typer.BadParameter(f"No projects given and {projects_file} is missing or empty.")
    failures = asyncio.run(_ingest(paths, membership, include_private))
    raise typer.Exit(code=1 if failures else 0)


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


@app.command("parse")
def parse(
    show: Annotated[
        str | None, typer.Option(help="Print the parsed details of files whose path contains this.")
    ] = None,
) -> None:
    """Parse the ingested snapshots and report symbols, CI jobs, chunks and any problems."""
    settings = get_settings()
    directory = Path(settings.data_dir) / "snapshots"
    paths = list(snapshot_files(directory))
    if not paths:
        raise typer.BadParameter(f"No snapshots in {directory}. Run `graphrag ingest` first.")
    problems = 0
    for path in paths:
        header, files = read_snapshot(path)
        project = parse_project(header, files)
        symbols = sum(len(f.symbols) for f in project.files)
        chunks = sum(len(f.chunks) for f in project.files)
        ci_files = [f for f in project.files if f.ci]
        jobs = sum(len(f.ci.jobs) for f in ci_files if f.ci)
        includes = [i for f in ci_files if f.ci for i in f.ci.includes]
        unresolved = sum(1 for i in includes if not i.resolved)
        typer.echo(
            f"{project.project}: {len(project.files)} files, {symbols} symbols, "
            f"{chunks} chunks, {len(ci_files)} CI files with {jobs} jobs, "
            f"{len(includes)} includes ({unresolved} external)"
        )
        for f in project.files:
            if f.parse_error:
                problems += 1
                typer.echo(f"  PARSE ISSUE {f.path}: {f.parse_error}", err=True)
            if show and show in f.path:
                typer.echo(f.model_dump_json(indent=2, exclude={"chunks"}))
                typer.echo(f"  ({len(f.chunks)} chunks)")
    typer.echo(f"{len(paths)} projects parsed, {problems} files with issues.")


if __name__ == "__main__":
    app()
