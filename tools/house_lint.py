"""The house lint: the repository's own rules that ruff has no setting for.

Stdlib only, read from each file's syntax tree and tokens. Rules 1 and 2 count
**lines of code**: blank lines, comment-only lines and the docstring of a
module, class or function do not count, so documenting a file never pushes it
over. Any other string still counts, every line it spans.

  1. ``file-length``: a source file has at most ``MAX_FILE_LINES`` lines of
     code. A file under a ``tests/`` folder is exempt, and so is a file with
     a comment ``# lint: data-file`` within its first 15 lines (a table of
     prices or a fixture, where length is not a sign of too many jobs). Only
     a comment counts: a docstring that names the marker excuses nothing.
  2. ``test-length``: a ``test_*`` function or method under a ``tests/``
     folder has at most ``MAX_TEST_LINES`` lines of code, from its ``def`` to
     its last line, decorators left out.
  3. ``marker``: no comment carries one of the ``MARKERS`` as a whole
     upper-case word. A comment promising to come back later is work nobody is
     assigned to: do it now, or open an issue and delete the comment. Only
     comments are read; a string holding the word is data. The rare comment
     that must carry the word is excused inline, with a reason:
     ``lint: allow(marker) <why>`` in the comment on the same line or in the
     one directly above it. A reason is something besides separators and
     markers, so ``# lint: allow(marker) # FIXME`` gives none, while a reason
     may quote the word.
  4. ``silence``: a comment that silences the type checker (ty, run by
     ``make lint``) is ``ty: ignore[<rule>]``: it names the rule it silences
     and gives a reason: after it in the same comment, up to the next ``#``, or
     in a comment alone on the line directly above. A reason is prose, two
     words or more, that does not open as a tool's instruction does
     (``<word>:``, as in ``fmt: skip`` or ``noqa: E501``). A silence is for
     where the checker is wrong, and the reason says how. ``type: ignore`` in
     any form is refused: bare, it silences every error on its line, and ty
     does not read the rule names in its brackets, which are mypy's. ty's
     settings live in the scanned folder's ``pyproject.toml`` alone: a
     ``ty.toml`` anywhere is refused, since ty would read it instead, and no
     rule is set to ``ignore``, in ``[tool.ty.rules]`` or in an override,
     which silences it everywhere with nowhere for a reason to stand.

Every finding says what is wrong and what to do about it, and the run ends with
the count. Run as ``python3.14 tools/house_lint.py`` to scan the repository, or
give it another folder to scan instead. In a git work tree it reads the files
git would commit (tracked, or untracked and not ignored), as ruff does, so a
gitignored scratch file or run folder is never judged locally while CI never
sees it. A folder outside git is read whole.
"""

from __future__ import annotations

import argparse
import ast
import io
import re
import subprocess
import sys
import tokenize
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

MAX_FILE_LINES = 350
MAX_TEST_LINES = 50
DATA_FILE_MARKER = "# lint: data-file"
_MARKER_SCAN_LINES = 15

FILE_ADVICE = (
    "split it into modules that each do one job, or, for a file that is only data, "
    f"put '{DATA_FILE_MARKER}' in its first {_MARKER_SCAN_LINES} lines"
)
TEST_ADVICE = "split it into tests that each check one thing, or move its setup into a helper"

MARKERS = ("TODO", "FIXME", "XXX", "HACK")
_MARKER_WORD = re.compile(rf"(?<![A-Za-z0-9_])(?:{'|'.join(MARKERS)})(?![A-Za-z0-9_])")
# The reason after an allow starts at its first character that is not a
# separator, so a reason may open with a backtick, quote or bracket.
_MARKER_ALLOW = re.compile(r"lint: allow\(marker\)(.*)")
_MARKER_REASON = re.compile(r"[^\s:—#*/-]")
MARKER_ADVICE = (
    "do it now, or open an issue and delete the comment "
    "(a comment that must name the word ends with 'lint: allow(marker) <why>')"
)

# A type-checker silence: which checker's form, the rules it names, and the rest
# of the comment, where its reason may stand.
_SILENCE = re.compile(r"\b(ty|type):\s*ignore\b(\[[^\]]*\])?(.*)")
# What a reason is: prose, at least two words, that does not open as an
# instruction to a tool does (`noqa:`, `fmt:`, `pragma:`, `ty:`...).
_INSTRUCTION = re.compile(r"\s*[\w-]+:")
_WORD = re.compile(r"[^\W_]+")
# The rules a silence names: one or more, comma-separated.
_RULES = re.compile(r"\[\s*[\w-]+(?:\s*,\s*[\w-]+)*\s*\]")
SILENCE_CONFIG = (
    "silence the lines where the checker is wrong, each with 'ty: ignore[<rule>]' and a reason, "
    "and fix the rest"
)
# ty reads a ty.toml in place of pyproject.toml's [tool.ty] when there is one.
TY_TOML_ADVICE = (
    "a ty.toml takes precedence over [tool.ty] in pyproject.toml, the one place the gate and "
    "the silence rule read ty's settings: put ty's settings in pyproject.toml and delete this file"
)
SILENCE_FORM = "write 'ty: ignore[<rule>]', which names the rule ty reports"
SILENCE_REASON = (
    "say why the checker is wrong, after the silence in the same comment or in the comment "
    "directly above; if it is right, fix the code instead"
)

# Folders inside the scanned tree that are not the repository's source.
SKIPPED = frozenset({".venv", "__pycache__", ".ruff_cache", ".pytest_cache", ".git"})

# Tokens that never make a line count as code on their own.
_NON_CODE_TOKENS = frozenset(
    {
        tokenize.COMMENT,
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.ENCODING,
        tokenize.ENDMARKER,
    }
)
_DOCSTRING_OWNERS = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def _is_under_tests(path: Path) -> bool:
    """Whether any folder on the path is called ``tests``."""
    return "tests" in path.parts[:-1]


def _docstring_starts(tree: ast.Module, lines: list[str]) -> set[tuple[int, int]]:
    """Where the docstring of each module, class or function starts: (line, column).

    ``ast`` measures columns in UTF-8 bytes and ``tokenize`` in characters, so
    the column is converted here to match the tokens it is looked up against.
    """
    starts: set[tuple[int, int]] = set()
    for node in ast.walk(tree):
        if not isinstance(node, _DOCSTRING_OWNERS) or not node.body:
            continue
        first = node.body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            line, byte_col = first.value.lineno, first.value.col_offset
            starts.add((line, len(lines[line - 1].encode()[:byte_col].decode())))
    return starts


def code_lines(source: str, tree: ast.Module) -> set[int]:
    """Line numbers that hold code: not blank, not only a comment, and not the
    docstring of a module, class or function.

    A line counts when any token on it is code. Docstring tokens are skipped
    rather than their lines dropped, so a one-line ``def`` carrying its own
    docstring still counts.
    """
    docstrings = _docstring_starts(tree, source.split("\n"))
    lines: set[int] = set()
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type in _NON_CODE_TOKENS:
            continue
        if tok.type == tokenize.STRING and tok.start in docstrings:
            continue
        lines.update(range(tok.start[0], tok.end[0] + 1))
    return lines


def _comments(source: str) -> dict[int, str]:
    """Each line's comment, by line number."""
    return {
        tok.start[0]: tok.string
        for tok in tokenize.generate_tokens(io.StringIO(source).readline)
        if tok.type == tokenize.COMMENT
    }


def _is_data_file(comments: dict[int, str]) -> bool:
    """Whether a comment in the first lines is the data-file marker."""
    return any(
        line <= _MARKER_SCAN_LINES and text.strip() == DATA_FILE_MARKER
        for line, text in comments.items()
    )


def check_file_length(
    path: Path, comments: dict[int, str], code: set[int], *, under_tests: bool
) -> list[str]:
    """Rule 1: at most ``MAX_FILE_LINES`` lines of code outside ``tests/``."""
    if under_tests or len(code) <= MAX_FILE_LINES or _is_data_file(comments):
        return []
    return [f"{path}: file has {len(code)} lines of code (max {MAX_FILE_LINES}): {FILE_ADVICE}"]


def check_test_lengths(
    path: Path, tree: ast.Module, code: set[int], *, under_tests: bool
) -> list[str]:
    """Rule 2: a ``test_*`` function under ``tests/`` has at most ``MAX_TEST_LINES``."""
    if not under_tests:
        return []
    violations: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if not node.name.startswith("test_"):
            continue
        end = node.end_lineno or node.lineno
        span = sum(1 for line in range(node.lineno, end + 1) if line in code)
        if span > MAX_TEST_LINES:
            violations.append(
                f"{path}:{node.lineno}: test '{node.name}' is {span} lines of code "
                f"(max {MAX_TEST_LINES}): {TEST_ADVICE}"
            )
    return violations


def _allowed(comments: dict[int, str], line: int) -> bool:
    """Whether the comment on ``line``, or on the line directly above, allows a
    marker: ``lint: allow(marker)`` followed by a reason."""
    for at in (line, line - 1):
        allow = _MARKER_ALLOW.search(comments.get(at, ""))
        if allow and _MARKER_REASON.search(_MARKER_WORD.sub("", allow[1])):
            return True
    return False


def check_markers(path: Path, comments: dict[int, str]) -> list[str]:
    """Rule 3: no comment carries a marker, unless an allow excuses it."""
    violations: list[str] = []
    for line, comment in comments.items():
        match = _MARKER_WORD.search(comment)
        if match and not _allowed(comments, line):
            violations.append(f"{path}:{line}: '{match[0]}' comment: {MARKER_ADVICE}")
    return violations


def _is_reason(text: str) -> bool:
    """Whether ``text``, a comment's body, gives a reason. The reason is what it
    says up to the next ``#``, which starts another comment or another tool's
    pragma; it is prose (two words or more) and not itself an instruction to a
    tool, so neither ``fmt: skip`` nor a bare ``noqa`` passes for one."""
    said = text.split("#", 1)[0]
    return not _INSTRUCTION.match(said) and len(_WORD.findall(said)) >= 2


def _reason_above(comments: dict[int, str], code: set[int], line: int) -> bool:
    """Whether the line directly above ``line`` holds only a comment, and that
    comment gives a reason. A comment trailing code there belongs to that code."""
    above = comments.get(line - 1)
    return above is not None and line - 1 not in code and _is_reason(above.removeprefix("#"))


def check_silences(path: Path, comments: dict[int, str], code: set[int]) -> list[str]:
    """Rule 4: a type-checker silence names its rule and says why."""
    violations: list[str] = []
    for line, comment in comments.items():
        found = _SILENCE.search(comment)
        if not found:
            continue
        form, rules, rest = found.groups()
        if form == "type" or not _RULES.fullmatch(rules or ""):
            violations.append(f"{path}:{line}: '{form}: ignore{rules or ''}': {SILENCE_FORM}")
        elif not (_is_reason(rest) or _reason_above(comments, code, line)):
            violations.append(f"{path}:{line}: a silence without a reason: {SILENCE_REASON}")
    return violations


def check_ty_settings(path: Path, text: str) -> list[str]:
    """Rule 4 in ``pyproject.toml``: no rule of ty's turned off."""
    try:
        ty = tomllib.loads(text).get("tool", {}).get("ty", {})
    except tomllib.TOMLDecodeError as exc:
        return [f"{path}: not valid TOML ({exc}): fix it, the silence rule cannot read it"]
    tables = [("[tool.ty.rules]", ty.get("rules", {}))] + [
        (f"override {n} of [[tool.ty.overrides]]", over.get("rules", {}))
        for n, over in enumerate(ty.get("overrides", []), 1)
    ]
    return [
        f"{path}: {where} sets `{rule}` to ignore: {SILENCE_CONFIG}"
        for where, rules in tables
        for rule, level in rules.items()
        if level == "ignore"
    ]


def check_source(path: Path, source: str, *, in_tree: Path | None = None) -> list[str]:
    """Every rule against one file's source text. ``in_tree`` is where the file
    sits in the tree being scanned, and whether it is under ``tests/`` is read
    from that (default: ``path``), so the folders above the tree never count.

    A file that does not parse gets one finding, the syntax error.
    """
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        return [f"{path}: syntax error: {exc}: fix it, the other rules cannot read the file"]
    code = code_lines(source, tree)
    comments = _comments(source)
    under_tests = _is_under_tests(in_tree or path)
    return (
        check_file_length(path, comments, code, under_tests=under_tests)
        + check_test_lengths(path, tree, code, under_tests=under_tests)
        + check_markers(path, comments)
        + check_silences(path, comments, code)
    )


def _git_files(root: Path, pattern: str = "*.py") -> list[Path] | None:
    """The files matching ``pattern`` git would commit under ``root``, or None
    outside a work tree."""
    try:
        listed = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
                "--",
                pattern,
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except OSError, subprocess.CalledProcessError:
        return None
    # --cached still lists a tracked file deleted from disk; there is nothing to read.
    return sorted({root / name for name in listed.split("\0") if name and (root / name).is_file()})


def iter_files(root: Path, pattern: str) -> list[Path]:
    """Files matching ``pattern`` under ``root``: what git would commit, or,
    outside git, every one but those in caches and virtualenvs."""
    files = _git_files(root, pattern)
    if files is None:
        files = sorted(root.rglob(pattern))
    return [p for p in files if not SKIPPED.intersection(p.relative_to(root).parts)]


def iter_python_files(root: Path) -> list[Path]:
    """Python files under ``root``, as ``iter_files`` finds them."""
    return iter_files(root, "*.py")


def scan(root: Path) -> list[str]:
    """Every finding in the tree under ``root``. A root that is missing, or holds
    no Python file, is one: a scan of nothing passes nothing.

    Whether a file is under ``tests/`` is read from its path inside the tree,
    the root's own name included, so a scan of the repository and a scan of
    ``tests`` alone judge a test file the same way. The folders above the root
    never count: a checkout that happens to sit under a ``tests`` folder is not
    a test.
    """
    files = iter_python_files(root) if root.is_dir() else []
    if not files:
        return [f"{root}: no Python files to scan: is it the right folder?"]
    name = Path(root.resolve().name)
    violations: list[str] = []
    for path in files:
        try:
            # utf-8-sig: a byte-order mark is not part of the source.
            source = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            violations.append(
                f"{path}: not UTF-8 ({exc.reason} at byte {exc.start}): save it as UTF-8"
            )
            continue
        violations.extend(check_source(path, source, in_tree=name / path.relative_to(root)))
    # `*ty.toml`: a bare name would match only at the root, for git and for rglob alike.
    elsewhere = [p for p in iter_files(root, "*ty.toml") if p.name == "ty.toml"]
    violations += [f"{path}: {TY_TOML_ADVICE}" for path in elsewhere]
    settings = root / "pyproject.toml"
    if settings.is_file():
        violations.extend(check_ty_settings(settings, settings.read_text(encoding="utf-8")))
    return violations


def main(argv: list[str] | None = None) -> int:
    """Scan a tree, print every finding, and fail if there is one."""
    parser = argparse.ArgumentParser(description="The house lint (see this file's docstring).")
    parser.add_argument(
        "root", nargs="?", type=Path, default=REPO, help="the folder to scan (the repository)"
    )
    args = parser.parse_args(argv)
    violations = scan(args.root)
    if violations:
        for v in violations:
            print(v)
        print(f"\nhouse_lint: {len(violations)} finding(s); the rules are in tools/house_lint.py")
        return 1
    print("house_lint: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
