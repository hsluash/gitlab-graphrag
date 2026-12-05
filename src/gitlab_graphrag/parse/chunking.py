"""Chunk construction shared by all parsers.

Every chunk is a contiguous line range of one file, so a citation can always point at the
exact lines. Large ranges are split into overlapping windows rather than truncated.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from gitlab_graphrag.ingest.urls import blob_url
from gitlab_graphrag.parse.models import Chunk

MAX_CHUNK_CHARS = 2000
WINDOW_LINES = 60
WINDOW_OVERLAP = 8
HARD_CAP_CHARS = 6000  # a single absurdly long line (minified data) must not become a chunk


@dataclass
class FileCtx:
    project: str
    commit_sha: str
    web_url: str
    path: str
    language: str
    lines: list[str]

    def chunks(
        self,
        kind: str,
        name: str,
        start: int,
        end: int,
        symbol: str | None = None,
        job: str | None = None,
    ) -> list[Chunk]:
        """Chunks covering lines start..end (1-based, inclusive), split if too large."""
        out: list[Chunk] = []
        for s, e in split_range(self.lines, start, end):
            text = "\n".join(self.lines[s - 1 : e])[:HARD_CAP_CHARS]
            if not text.strip():
                continue
            out.append(
                Chunk(
                    id=chunk_id(self.project, self.commit_sha, self.path, kind, s, e),
                    project=self.project,
                    commit_sha=self.commit_sha,
                    path=self.path,
                    kind=kind,
                    name=name,
                    start_line=s,
                    end_line=e,
                    text=text,
                    language=self.language,
                    url=blob_url(self.web_url, self.commit_sha, self.path, s, e),
                    symbol=symbol,
                    job=job,
                )
            )
        return out


def chunk_id(project: str, sha: str, path: str, kind: str, start: int, end: int) -> str:
    raw = f"{project}|{sha}|{path}|{kind}|{start}-{end}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]  # noqa: S324 - an id, not security


def split_range(
    lines: list[str],
    start: int,
    end: int,
    max_lines: int = WINDOW_LINES,
    max_chars: int = MAX_CHUNK_CHARS,
    overlap: int = WINDOW_OVERLAP,
) -> list[tuple[int, int]]:
    """Split start..end into windows bounded by line count and character count."""
    ranges: list[tuple[int, int]] = []
    s = start
    while s <= end:
        e, chars = s, 0
        while (
            e <= end and (e - s) < max_lines and (chars + len(lines[e - 1]) <= max_chars or e == s)
        ):
            chars += len(lines[e - 1]) + 1
            e += 1
        e -= 1  # last line included
        ranges.append((s, e))
        if e >= end:
            break
        # Overlap gives context across a cut, but never more than a quarter of the window: with
        # very long lines a window holds only a few lines, and a fixed overlap would then
        # advance one line at a time and emit near-duplicate chunks.
        s = e + 1 - min(overlap, (e - s + 1) // 4)
    return ranges


def window_chunks(ctx: FileCtx, name: str = "") -> list[Chunk]:
    """Fallback for files without a dedicated parser."""
    if not ctx.lines:
        return []
    return ctx.chunks("window", name or ctx.path, 1, len(ctx.lines))


_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")


def markdown_chunks(ctx: FileCtx) -> list[Chunk]:
    """One chunk per heading section; '#' lines inside code fences are not headings."""
    headings: list[tuple[int, int, str]] = []  # (line, level, title)
    in_fence = False
    for number, line in enumerate(ctx.lines, start=1):
        if _FENCE.match(line):
            in_fence = not in_fence
        elif not in_fence and (m := _HEADING.match(line)):
            headings.append((number, len(m.group(1)), m.group(2)))

    total = len(ctx.lines)
    if not headings:
        return ctx.chunks("section", ctx.path, 1, total) if total else []

    chunks: list[Chunk] = []
    if headings[0][0] > 1:  # text before the first heading
        chunks += ctx.chunks("section", "(intro)", 1, headings[0][0] - 1)
    trail: list[tuple[int, str]] = []
    for index, (line, level, title) in enumerate(headings):
        while trail and trail[-1][0] >= level:
            trail.pop()
        trail.append((level, title))
        end = headings[index + 1][0] - 1 if index + 1 < len(headings) else total
        chunks += ctx.chunks("section", " > ".join(t for _, t in trail), line, end)
    return chunks
