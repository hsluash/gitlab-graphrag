"""On-disk cache of file contents keyed by git blob SHA.

A blob SHA identifies the exact bytes of a file, so a cache hit is always correct and
re-running ingestion only downloads files that changed.

Content that must not be kept (it looks like a credential) is never written. A small marker
with the reason is stored instead, keyed by the same blob SHA, so the file is not downloaded
again on the next run.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from gitlab_graphrag.ingest.models import FileContent

_BLOB_ID = re.compile(r"^[0-9a-f]{40,64}$")


class BlobCache:
    def __init__(self, root: Path) -> None:
        self._root = root

    def _path(self, blob_id: str) -> Path:
        # blob ids come from a remote server: never let one choose an arbitrary path.
        if not _BLOB_ID.match(blob_id):
            raise ValueError(f"invalid blob id: {blob_id!r}")
        return self._root / "blobs" / blob_id[:2] / f"{blob_id}.json"

    def get(self, blob_id: str) -> FileContent | None:
        try:
            path = self._path(blob_id)
        except ValueError:
            return None
        if not path.is_file():
            return None
        try:
            return FileContent.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None  # a corrupt entry is just a miss

    def put(self, file: FileContent) -> None:
        path = self._path(file.blob_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(file.model_dump_json(), encoding="utf-8")
        os.replace(tmp, path)

    def _marker(self, blob_id: str) -> Path:
        return self._path(blob_id).with_suffix(".rejected")

    def rejection(self, blob_id: str) -> str | None:
        """The reason this blob was refused earlier, or None."""
        try:
            marker = self._marker(blob_id)
            return marker.read_text(encoding="utf-8").strip() or None if marker.is_file() else None
        except (OSError, ValueError):
            return None

    def reject(self, blob_id: str, reason: str) -> None:
        """Remember that a blob was refused, without keeping its content. Also removes any
        content cached for it earlier (for instance by a version that scanned after caching)."""
        marker = self._marker(blob_id)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(reason, encoding="utf-8")
        self._path(blob_id).unlink(missing_ok=True)
