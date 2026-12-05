"""Resolve imports to files inside the same repository.

Only files in the repository are resolved; imports of third-party or standard-library
modules stay unresolved and become no edge in the graph.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import PurePosixPath

from gitlab_graphrag.parse.models import ImportRef


class ModuleIndex:
    """Maps dotted module names to repo paths, tolerating `src/` style layouts."""

    def __init__(self, paths: Iterable[str]) -> None:
        self.paths = {p for p in paths if p.endswith(".py")}
        self._by_name: dict[str, list[str]] = {}
        for path in sorted(self.paths):
            parts = path[: -len(".py")].split("/")
            if parts[-1] == "__init__":
                parts = parts[:-1]
            # `src/pkg/mod.py` is importable as `pkg.mod`, so index every suffix
            for i in range(len(parts)):
                name = ".".join(parts[i:])
                if name:
                    self._by_name.setdefault(name, []).append(path)

    def find(self, dotted: str, near: str) -> str | None:
        candidates = self._by_name.get(dotted, [])
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]
        return max(candidates, key=lambda c: _shared_prefix(c, near))


def _shared_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a.split("/"), b.split("/"), strict=False):
        if x != y:
            break
        n += 1
    return n


def resolve_imports(imports: list[ImportRef], importer: str, index: ModuleIndex) -> None:
    """Fill `resolved_paths` on each import in place."""
    for imp in imports:
        found: list[str] = []
        if imp.level > 0:
            found = _relative(imp, importer, index)
        else:
            found = _absolute(imp, importer, index)
        imp.resolved_paths = sorted(dict.fromkeys(p for p in found if p != importer))


def _absolute(imp: ImportRef, importer: str, index: ModuleIndex) -> list[str]:
    found: list[str] = []
    for name in imp.names:
        # `from pkg import mod` may name a submodule rather than an attribute
        sub = index.find(f"{imp.module}.{name}" if imp.module else name, importer)
        if sub:
            found.append(sub)
    if imp.module and (not found or not imp.names):
        base = index.find(imp.module, importer)
        if base:
            found.append(base)
    return found


def _relative(imp: ImportRef, importer: str, index: ModuleIndex) -> list[str]:
    base = list(PurePosixPath(importer).parent.parts)
    base = base[: len(base) - (imp.level - 1)] if imp.level > 1 else base
    module_parts = imp.module.split(".") if imp.module else []
    found: list[str] = []

    def lookup(parts: list[str]) -> str | None:
        joined = "/".join([*base, *parts])
        for candidate in (f"{joined}.py", f"{joined}/__init__.py"):
            if candidate in index.paths:
                return candidate
        return None

    for name in imp.names:
        hit = lookup([*module_parts, name])
        if hit:
            found.append(hit)
    if not found:
        # the names are attributes, so the dependency is on the module (or package) itself
        hit = lookup(module_parts)
        if hit:
            found.append(hit)
    return found
