"""Which tests a change adds or changes, by the name its runner selects it by.

`tools/regression.py` judges only these on the base, so an older test of the
same file failing there, for whatever reason, proves nothing for the change.
A test is a Python test function with its decorators. It is changed when the
head file has it and no test of the base's version has its source, dedented:
no diff is read, so how `git diff` is configured changes nothing, dropping a
decorator changes its test, and renaming its class does not. The names:

    pytest    node ids, `tests/<file>.py::TestA::test_b`: one names every case of
              a parametrized test
    unittest  the method's qualified name, `A.test_b`, matched against the
              class that defines it, so a test a subclass inherits counts too

A changed line outside every test (an import, a fixture, a helper) names no
test. Beside a changed test it is that test's support, and only the test is
judged; a change of nothing but such lines (a fixture that makes the older
tests show the bug, say) judges the whole file, as the check did before it
judged by test. A changed test that cannot be selected alone (a name another
test of the file shares) is not judged, and is said so; when no changed test
can be, the whole file is, as it is for a file that cannot be read.

Limits:
- pytest's collection is read from names alone: a test a `Test*` class
  inherits from a base of another name, `__test__ = False`, and an inherited
  `__init__` are not seen.
- unittest matches a method by its `__qualname__`: a decorator that does not
  keep it (no `functools.wraps`) hides the test. Some named tests hidden: the
  run cannot pass (`tools/regression_runners.py`). All of them hidden: the
  whole file runs, and an older test failing in it counts again, as it did
  before tests were judged one by one.

Pure.
"""

from __future__ import annotations

import ast
import textwrap
from collections import Counter
from typing import NamedTuple


class Test(NamedTuple):
    """One test: its name's parts and the lines it spans."""

    parts: tuple[str, ...]
    first: int
    last: int


def python_tests(text: str, runner: str) -> list[Test] | None:
    """pytest's tests: `test*` functions and the methods of the classes it
    collects (nested too). unittest's: the `test*` methods of the module's
    classes that may hold tests. `None` when the file does not parse."""
    try:
        module = ast.parse(text)
    except SyntaxError:
        return None

    # A class pytest collects: `Test*` with no `__init__`, or a `TestCase`.
    # One unittest runs tests of: a subclass, or another class's base here.
    bases = {
        ast.unparse(b) for n in ast.walk(module) if isinstance(n, ast.ClassDef) for b in n.bases
    }

    def collected(node: ast.ClassDef) -> bool:
        if runner == "unittest":
            return bool(node.bases) or node.name in bases
        if any(ast.unparse(b).endswith("TestCase") for b in node.bases):
            return True
        init = any(isinstance(n, ast.FunctionDef) and n.name == "__init__" for n in node.body)
        return node.name.startswith("Test") and not init

    def walk(body: list[ast.stmt], prefix: tuple[str, ...]) -> list[Test]:
        found = []
        for node in body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                if node.name.startswith("test") and (prefix or runner == "pytest"):
                    first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                    found.append(Test((*prefix, node.name), first, node.end_lineno or first))
            elif isinstance(node, ast.ClassDef) and collected(node):
                if not prefix or runner == "pytest":
                    found += walk(node.body, (*prefix, node.name))
        return found

    return walk(module.body, ())


def selector(runner: str, path: str, parts: tuple[str, ...]) -> str:
    """The name `runner` selects a test by."""
    return "::".join((path, *parts)) if runner == "pytest" else ".".join(parts)


class Chosen(NamedTuple):
    """What of a file runs: `tests` by selector, every test when empty; `why`
    says why it runs whole, or which changed tests are not judged."""

    tests: tuple[str, ...]
    why: str


def _found(runner: str, text: str) -> list[tuple[Test, str]] | None:
    """Each test of `text`, with its source, dedented: what is around it (its
    class, how deep it sits) is not part of it."""
    tests = python_tests(text, runner)
    lines = text.split("\n")  # as `ast` counts them
    if tests is None:
        return None
    return [(t, textwrap.dedent("\n".join(lines[t.first - 1 : t.last]))) for t in tests]


def changed_tests(runner: str, path: str, head: str, base: str | None) -> Chosen:
    """The tests of `path` the change adds or changes, from its `head` text
    and its `base` one (`None` when the base has no such file)."""
    now, before = _found(runner, head), [] if base is None else _found(runner, base)
    if now is None or before is None:
        side = "head's" if now is None else "base's"
        return Chosen((), f"the {side} version of the file cannot be read for its tests")
    old = {source for _, source in before}
    changed = [t for t, source in now if source not in old]
    if not changed:
        return Chosen((), "no test the change adds or changes is found, only code around them")
    names = {t: selector(runner, path, t.parts) for t, _ in now}
    shared = Counter(names.values())
    alone = [t for t in changed if shared[names[t]] == 1]
    rest = ", ".join(f"lines {t.first}-{t.last}" for t in changed if t not in alone)
    why = rest and f"the changed tests at {rest} have no name of their own to be run by"
    if not alone:
        return Chosen((), why)
    tests = tuple(sorted(names[t] for t in alone))
    return Chosen(tests, why and f"not judged: {why}")
