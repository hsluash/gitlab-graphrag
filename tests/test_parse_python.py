from gitlab_graphrag.parse.chunking import FileCtx, split_range
from gitlab_graphrag.parse.python_code import parse_python

SAMPLE = '''"""Module docstring."""
import os
from pkg.util import helper
from . import sibling

CONSTANT = 1
OTHER = 2
THIRD = 3


@decorator
def top(a: int, b=2) -> str:
    """Add things."""
    return str(a + b)


class Greeter(Base):
    """A greeter."""

    greeting = "hi"

    def hello(self, name):
        return f"{self.greeting} {name}"

    @staticmethod
    async def later():
        return 1
'''


def ctx(text, path="pkg/mod.py", language="python"):
    return FileCtx("g/p", "c" * 40, "https://gitlab.com/g/p", path, language, text.splitlines())


def test_symbols_have_exact_line_ranges_and_signatures():
    symbols, _, _, error = parse_python(ctx(SAMPLE))
    assert error is None
    by_name = {s.qualname: s for s in symbols}

    top = by_name["top"]
    assert top.kind == "function"
    assert top.start_line == 11  # the decorator line, so the cited range includes it
    assert top.end_line == 14
    assert top.signature == "def top(a: int, b=2) -> str"
    assert top.docstring == "Add things."

    assert by_name["Greeter"].kind == "class"
    assert by_name["Greeter"].signature == "class Greeter(Base)"
    assert by_name["Greeter.hello"].kind == "method"
    assert by_name["Greeter.later"].signature.startswith("async def later")
    assert by_name["Greeter.later"].start_line == 25  # includes @staticmethod


def test_chunks_cover_functions_methods_class_header_and_module_code():
    _, _, chunks, _ = parse_python(ctx(SAMPLE))
    by_name = {c.name: c for c in chunks}
    assert set(by_name) == {"top", "Greeter", "Greeter.hello", "Greeter.later", "<module>"}

    greeter = by_name["Greeter"]  # header only: stops before the first method
    assert (greeter.start_line, greeter.end_line) == (17, 21)
    assert "def hello" not in greeter.text
    assert "def hello" in by_name["Greeter.hello"].text
    assert by_name["<module>"].kind == "module" and "import os" in by_name["<module>"].text
    assert by_name["top"].url.endswith(f"/-/blob/{'c' * 40}/pkg/mod.py#L11-14")
    assert len({c.id for c in chunks}) == len(chunks)


def test_imports_record_module_names_and_relative_level():
    _, imports, _, _ = parse_python(ctx(SAMPLE))
    simple = {(i.module, tuple(i.names), i.level) for i in imports}
    assert ("os", (), 0) in simple
    assert ("pkg.util", ("helper",), 0) in simple
    assert ("", ("sibling",), 1) in simple


def test_syntax_error_falls_back_to_window_chunks():
    symbols, imports, chunks, error = parse_python(ctx("print 'py2'\nx = (\n"))
    assert symbols == [] and imports == []
    assert error and "syntax error" in error
    assert chunks and chunks[0].kind == "window"


def test_long_functions_are_split_with_overlap():
    body = "\n".join(f"    x{i} = {i}" for i in range(150))
    text = f"def big():\n{body}\n    return 1\n"
    _, _, chunks, _ = parse_python(ctx(text))
    pieces = [c for c in chunks if c.name == "big"]
    assert len(pieces) >= 3
    assert pieces[0].start_line == 1 and pieces[-1].end_line == 152
    assert pieces[1].start_line < pieces[0].end_line  # overlap keeps context across the cut


def test_split_range_always_makes_progress_on_huge_lines():
    lines = ["x" * 5000] * 4
    ranges = split_range(lines, 1, 4)
    assert ranges[0][0] == 1 and ranges[-1][1] == 4
    assert all(s <= e for s, e in ranges)


def test_long_lines_do_not_produce_near_duplicate_windows():
    lines = ["x" * 700 for _ in range(12)]  # two lines fit in a window
    ranges = split_range(lines, 1, 12)
    starts = [r[0] for r in ranges]
    assert all(b - a >= 2 for a, b in zip(starts, starts[1:], strict=False))
    covered = {n for s, e in ranges for n in range(s, e + 1)}
    assert covered == set(range(1, 13))
