"""Permalinks into GitLab. Citations are built from these."""

from urllib.parse import quote


def blob_url(
    web_url: str, sha: str, path: str, start: int | None = None, end: int | None = None
) -> str:
    """Link to a file (and optionally a line range) at an exact commit."""
    url = f"{web_url.rstrip('/')}/-/blob/{sha}/{quote(path, safe='/')}"
    if start is not None:
        url += f"#L{start}" if end is None or end == start else f"#L{start}-{end}"
    return url
