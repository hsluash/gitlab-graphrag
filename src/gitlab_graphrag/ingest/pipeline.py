"""Ingest one project: pin a commit, choose files, download them, write a JSONL snapshot.

The snapshot decouples reading from GitLab (slow, rate limited) from everything after it,
so parsing and graph building can be developed and re-run offline.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from gitlab_graphrag.ingest.cache import BlobCache
from gitlab_graphrag.ingest.filters import classify, contains_secret, language_of, priority
from gitlab_graphrag.ingest.models import FileContent, ProjectInfo, SourceFile, TreeEntry
from gitlab_graphrag.ingest.source import FileUnavailable, GitLabSource
from gitlab_graphrag.ingest.urls import blob_url

log = logging.getLogger(__name__)


class PrivateProjectError(Exception):
    """Raised for a non-public project when private ingestion was not explicitly enabled."""


@dataclass
class IngestOptions:
    out_dir: Path
    cache_dir: Path
    max_file_bytes: int = 200_000
    max_files: int = 500
    concurrency: int = 6
    include_private: bool = False


@dataclass
class IngestStats:
    project: str
    commit_sha: str = ""
    written: int = 0
    cache_hits: int = 0
    downloaded: int = 0
    skipped: Counter[str] = field(default_factory=Counter)

    def summary(self) -> str:
        skipped = ", ".join(f"{k}={v}" for k, v in sorted(self.skipped.items())) or "none"
        return (
            f"{self.project} @ {self.commit_sha[:8]}: {self.written} files written "
            f"({self.downloaded} downloaded, {self.cache_hits} cached); skipped: {skipped}"
        )


def snapshot_path(out_dir: Path, project_path: str) -> Path:
    return out_dir / f"{project_path.replace('/', '__')}.jsonl"


async def ingest_project(
    source: GitLabSource,
    project_path: str,
    options: IngestOptions,
    progress: Callable[[str], None] | None = None,
) -> IngestStats:
    project = await source.get_project(project_path)
    if not project.is_public and not options.include_private:
        raise PrivateProjectError(
            f"{project.path_with_namespace} is {project.visibility}. Private code would be stored "
            "in Neo4j and sent to the LLM; pass --include-private to allow that deliberately."
        )

    sha = await source.pin_commit(project)
    stats = IngestStats(project=project.path_with_namespace, commit_sha=sha)

    entries = await source.list_blobs(project.path_with_namespace, sha)
    kept = _select(entries, options.max_files, stats)

    cache = BlobCache(options.cache_dir)
    gate = asyncio.Semaphore(options.concurrency)

    done = 0
    say = progress or (lambda _msg: None)
    say(f"{project.path_with_namespace}: {len(kept)} files selected from {len(entries)}")

    async def load(entry: TreeEntry) -> SourceFile | None:
        nonlocal done
        async with gate:
            result = await _load_one(source, cache, project, sha, entry, options, stats)
        done += 1
        if done % 25 == 0 or done == len(kept):
            say(f"{project.path_with_namespace}: {done}/{len(kept)} files processed")
        return result

    loaded = await asyncio.gather(*(load(e) for e in kept))
    files = sorted((f for f in loaded if f is not None), key=lambda f: f.path)

    _write_snapshot(
        snapshot_path(options.out_dir, project.path_with_namespace), project, sha, files
    )
    stats.written = len(files)
    return stats


def _select(entries: list[TreeEntry], max_files: int, stats: IngestStats) -> list[TreeEntry]:
    candidates: list[TreeEntry] = []
    for entry in entries:
        decision = classify(entry.path)
        if decision.keep:
            candidates.append(entry)
        else:
            stats.skipped[decision.reason] += 1
    candidates.sort(key=lambda e: (priority(e.path), e.path))
    if len(candidates) > max_files:
        stats.skipped["over-file-cap"] += len(candidates) - max_files
        candidates = candidates[:max_files]
    return candidates


async def _load_one(
    source: GitLabSource,
    cache: BlobCache,
    project: ProjectInfo,
    sha: str,
    entry: TreeEntry,
    options: IngestOptions,
    stats: IngestStats,
) -> SourceFile | None:
    if reason := cache.rejection(entry.blob_id):
        stats.skipped[reason] += 1
        return None

    content: FileContent | None = cache.get(entry.blob_id)
    if content is not None:
        stats.cache_hits += 1
    else:
        try:
            content = await source.read_file(
                project.path_with_namespace, entry.path, sha, entry.blob_id
            )
        except FileUnavailable as exc:
            log.warning("skipping %s", exc)
            stats.skipped["unreadable-or-binary"] += 1
            return None
        stats.downloaded += 1

    # Scan before anything is kept: a credential must not be written to the cache either.
    if contains_secret(content.content):
        log.warning("skipping %s: looks like it contains a credential", entry.path)
        cache.reject(entry.blob_id, "contains-secret")  # also purges an older cached copy
        stats.skipped["contains-secret"] += 1
        return None
    if cache.get(entry.blob_id) is None:
        cache.put(content)

    if content.size > options.max_file_bytes:
        stats.skipped["too-large"] += 1
        return None

    return SourceFile(
        project=project.path_with_namespace,
        commit_sha=sha,
        path=entry.path,
        blob_id=entry.blob_id,
        size=content.size,
        language=language_of(entry.path),
        url=blob_url(project.web_url, sha, entry.path),
        content=content.content,
    )


def _write_snapshot(path: Path, project: ProjectInfo, sha: str, files: list[SourceFile]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = {
        "type": "project",
        "project": project.path_with_namespace,
        "id": project.id,
        "web_url": project.web_url,
        "default_branch": project.default_branch,
        "commit_sha": sha,
        "ingested_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(header) + "\n")
        for f in files:
            fh.write(f.model_dump_json() + "\n")
    os.replace(tmp, path)
