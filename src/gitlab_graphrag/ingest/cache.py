"""On-disk cache of file contents keyed by git blob SHA.

A blob SHA identifies the exact bytes of a file, so a cache hit is always correct and
re-running ingestion only downloads files that changed.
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
