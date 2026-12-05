"""Parse an ingested snapshot into a ParsedProject."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

from gitlab_graphrag.ingest.models import SourceFile
from gitlab_graphrag.parse.chunking import FileCtx, markdown_chunks, window_chunks
from gitlab_graphrag.parse.gitlab_ci import is_ci_path, parse_ci
from gitlab_graphrag.parse.models import ParsedFile, ParsedProject
from gitlab_graphrag.parse.python_code import parse_python
from gitlab_graphrag.parse.resolve import ModuleIndex, resolve_imports


def read_snapshot(path: Path) -> tuple[dict, list[SourceFile]]:
    """Read a snapshot file: a project header line followed by one line per file."""
    header: dict = {}
    files: list[SourceFile] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            record = json.loads(line)
            if record.get("type") == "project":
                header = record
            else:
                files.append(SourceFile.model_validate(record))
    if not header:
        raise ValueError(f"{path} has no project header line")
    return header, files


def snapshot_files(directory: Path) -> Iterator[Path]:
    yield from sorted(directory.glob("*.jsonl"))


def parse_project(header: dict, files: list[SourceFile]) -> ParsedProject:
    known_paths = {f.path for f in files}
    index = ModuleIndex(known_paths)
    parsed: list[ParsedFile] = []

    for source in files:
        parsed_file = parse_file(source, header["web_url"], known_paths)
        resolve_imports(parsed_file.imports, source.path, index)
        parsed.append(parsed_file)

    return ParsedProject(
        project=header["project"],
        commit_sha=header["commit_sha"],
        web_url=header["web_url"],
        default_branch=header.get("default_branch"),
        files=parsed,
    )


def parse_file(source: SourceFile, web_url: str, known_paths: set[str]) -> ParsedFile:
    lines = source.content.splitlines()
    ctx = FileCtx(
        project=source.project,
        commit_sha=source.commit_sha,
        web_url=web_url,
        path=source.path,
        language=source.language,
        lines=lines,
    )
    result = ParsedFile(
        path=source.path,
        language=source.language,
        blob_id=source.blob_id,
        url=source.url,
        size=source.size,
        line_count=len(lines),
    )

    if source.language == "python":
        result.symbols, result.imports, result.chunks, result.parse_error = parse_python(ctx)
    elif source.language == "yaml":
        _parse_yaml(ctx, source, known_paths, result)
    elif source.language in {"markdown", "rst"}:
        result.chunks = (
            markdown_chunks(ctx) if source.language == "markdown" else window_chunks(ctx)
        )
    else:
        result.chunks = window_chunks(ctx)
    return result


def _parse_yaml(
    ctx: FileCtx, source: SourceFile, known_paths: set[str], result: ParsedFile
) -> None:
    ci, chunks, error = parse_ci(ctx, known_paths)
    if ci is not None:
        result.ci, result.chunks = ci, chunks
        return
    # Not CI (or unparseable): keep it searchable, and only report an error for files that
    # are named like CI configuration, where a failure matters.
    result.chunks = window_chunks(ctx)
    if is_ci_path(source.path) and error:
        result.parse_error = error
