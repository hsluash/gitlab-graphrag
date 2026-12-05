"""Python parsing with the standard library `ast`.

Chosen over tree-sitter for Python because it is exact, has no native dependency, and
Python is the main language of the demo repositories. Other languages get window chunks;
a tree-sitter parser can be added behind the same function signature.
"""

from __future__ import annotations

import ast

from gitlab_graphrag.parse.chunking import FileCtx, window_chunks
from gitlab_graphrag.parse.models import Chunk, ImportRef, Symbol

_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
_MIN_MODULE_RUN = 3  # ignore tiny uncovered runs (a lone blank/comment line)


def parse_python(ctx: FileCtx) -> tuple[list[Symbol], list[ImportRef], list[Chunk], str | None]:
    source = "\n".join(ctx.lines)
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError) as exc:
        # e.g. Python 2 code or a template with placeholders: still searchable as windows
        return [], [], window_chunks(ctx), f"python syntax error: {exc}"

    symbols: list[Symbol] = []
    chunks: list[Chunk] = []
    covered: set[int] = set()

    def visit(body: list[ast.stmt], prefix: str, in_class: bool) -> None:
        for node in body:
            if isinstance(node, _FUNCS):
                start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                qual = f"{prefix}{node.name}"
                kind = "method" if in_class else "function"
                symbols.append(_symbol(node, qual, kind, start))
                chunks.extend(ctx.chunks(kind, qual, start, node.end_lineno or start, symbol=qual))
                covered.update(range(start, (node.end_lineno or start) + 1))
            elif isinstance(node, ast.ClassDef):
                start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                end = node.end_lineno or start
                qual = f"{prefix}{node.name}"
                symbols.append(_symbol(node, qual, "class", start))
                methods = [n for n in node.body if isinstance(n, (*_FUNCS, ast.ClassDef))]
                if methods:
                    first = min(
                        min([m.lineno, *(d.lineno for d in m.decorator_list)]) for m in methods
                    )
                    header_end = first - 1
                else:
                    header_end = end
                if header_end >= start:
                    chunks.extend(ctx.chunks("class", qual, start, header_end, symbol=qual))
                    covered.update(range(start, header_end + 1))
                visit(node.body, f"{qual}.", in_class=True)

    visit(tree.body, "", in_class=False)

    chunks.extend(_module_chunks(ctx, covered))
    return symbols, _imports(tree), chunks, None


def _symbol(node: ast.AST, qualname: str, kind: str, start: int) -> Symbol:
    assert isinstance(node, (*_FUNCS, ast.ClassDef))
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(b) for b in node.bases)
        signature = f"class {node.name}({bases})" if bases else f"class {node.name}"
    else:
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
        signature = f"{prefix} {node.name}({ast.unparse(node.args)}){returns}"
    return Symbol(
        name=node.name,
        qualname=qualname,
        kind=kind,
        start_line=start,
        end_line=node.end_lineno or start,
        signature=signature,
        docstring=ast.get_docstring(node),
    )


def _module_chunks(ctx: FileCtx, covered: set[int]) -> list[Chunk]:
    """Chunks for module-level code (imports, constants) not inside any function or class."""
    out: list[Chunk] = []
    run_start: int | None = None
    for number in range(1, len(ctx.lines) + 2):  # one past the end flushes the last run
        free = number <= len(ctx.lines) and number not in covered
        if free and run_start is None:
            run_start = number
        elif not free and run_start is not None:
            end = number - 1
            body = [line for line in ctx.lines[run_start - 1 : end] if line.strip()]
            if len(body) >= _MIN_MODULE_RUN:
                out.extend(ctx.chunks("module", "<module>", run_start, end))
            run_start = None
    return out


def _imports(tree: ast.AST) -> list[ImportRef]:
    found: list[ImportRef] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(
                ImportRef(module=alias.name, names=[], level=0, line=node.lineno)
                for alias in node.names
            )
        elif isinstance(node, ast.ImportFrom):
            found.append(
                ImportRef(
                    module=node.module or "",
                    names=[alias.name for alias in node.names],
                    level=node.level,
                    line=node.lineno,
                )
            )
    return sorted(found, key=lambda i: i.line)
