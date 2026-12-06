"""Decide which files are worth ingesting, and keep secrets out of the graph.

Everything read from a repo is later stored in Neo4j and may be sent to an LLM, so the
default is conservative: an allow-list of text-like files, a deny-list of secret-looking
names, and a content scan for credentials.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import PurePosixPath

DENY_DIRS = {
    ".git",
    ".idea",
    ".vscode",
    ".venv",
    "venv",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    "__pycache__",
    "node_modules",
    "vendor",
    "dist",
    "build",
    "target",
    "site-packages",
}

LOCKFILES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "pipfile.lock",
    "uv.lock",
    "cargo.lock",
    "go.sum",
    "composer.lock",
    "gemfile.lock",
}

# Names that usually hold credentials. Template files such as .env.example are fine.
SECRET_NAME_PATTERNS = [
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.keystore",
    "*.kdbx",
    "id_rsa*",
    "id_ed25519*",
    "credentials*",
    "secrets.*",
    ".npmrc",
    ".pypirc",
    ".netrc",
]
SECRET_NAME_EXCEPTIONS = {".env.example", ".env.sample", ".env.template", ".env.dist"}

LANGUAGE_BY_SUFFIX = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".java": "java",
    ".kt": "kotlin",
    ".rb": "ruby",
    ".rs": "rust",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".php": "php",
    ".sh": "shell",
    ".bash": "shell",
    ".sql": "sql",
    ".md": "markdown",
    ".rst": "rst",
    ".txt": "text",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".toml": "toml",
    ".cfg": "ini",
    ".ini": "ini",
    ".json": "json",
    ".html": "html",
    ".css": "css",
}
LANGUAGE_BY_NAME = {
    "dockerfile": "dockerfile",
    "makefile": "make",
    "procfile": "procfile",
    "jenkinsfile": "groovy",
    "rakefile": "ruby",
}

_SECRET_CONTENT = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"glpat-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{36}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{22,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"[sr]k_live_[0-9A-Za-z]{24,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{32,}"),
]


@dataclass(frozen=True)
class Decision:
    keep: bool
    reason: str = "ok"


def language_of(path: str) -> str:
    name = PurePosixPath(path).name
    lowered = name.lower()
    if lowered in LANGUAGE_BY_NAME:
        return LANGUAGE_BY_NAME[lowered]
    if lowered.startswith("dockerfile"):
        return "dockerfile"
    return LANGUAGE_BY_SUFFIX.get(PurePosixPath(lowered).suffix, "text")


def classify(path: str) -> Decision:
    """Cheap decision from the path alone, before any file is downloaded."""
    p = PurePosixPath(path)
    name = p.name
    lowered = name.lower()

    if any(part in DENY_DIRS for part in p.parts[:-1]):
        return Decision(False, "denied-directory")
    if lowered in LOCKFILES:
        return Decision(False, "lockfile")
    if lowered not in SECRET_NAME_EXCEPTIONS and any(
        fnmatch(lowered, pattern) for pattern in SECRET_NAME_PATTERNS
    ):
        return Decision(False, "secret-looking-name")
    if lowered.endswith((".min.js", ".min.css", ".map")):
        return Decision(False, "minified")

    known_name = (
        lowered in LANGUAGE_BY_NAME
        or lowered.startswith("dockerfile")
        or lowered in SECRET_NAME_EXCEPTIONS
    )
    if not known_name and p.suffix.lower() not in LANGUAGE_BY_SUFFIX:
        return Decision(False, "not-text-like")
    return Decision(True)


def contains_secret(text: str) -> bool:
    """True if the text matches a known private-key or access-token format.

    This is a best-effort screen for the most common, high-precision formats. It is not a
    secret scanner: passwords, connection strings and unusual tokens will not be caught, so
    private repositories need a real scanner (and a review) before they are ingested.
    """
    return any(pattern.search(text) for pattern in _SECRET_CONTENT)


def priority(path: str) -> int:
    """Lower sorts first. Used so a per-project file cap keeps the most useful files."""
    name = PurePosixPath(path).name.lower()
    if name.startswith(".gitlab-ci") or name.startswith("gitlab-ci") or path.startswith(".gitlab/"):
        return 0
    if name.startswith("readme"):
        return 1
    if language_of(path) in {"python", "javascript", "typescript", "go", "java", "ruby", "rust"}:
        return 2
    if language_of(path) in {"markdown", "rst", "yaml", "toml", "dockerfile", "make"}:
        return 3
    return 4
