"""`named-path`: a path or a `make` target that a doc or a comment names exists.

A pointer to a file that moved, or to a target that was renamed, still reads
as true, and sends the next agent to nothing. So what an agent reads as
description is scanned for what it names, and each name is looked up:

- **What is read** (`reads`): every line outside a code fence of the Markdown
  in the top-level `docs` folder or under `.claude/`, and of every `CLAUDE.md`
  and `README.md`; the comments of `.py`, `.ts`/`.tsx` and `.sh` files, of
  the `.yml` under `.github/`, of the git hooks under `.githooks/` (shell
  scripts with no extension), and of the `Makefile` (its `#` comments, its
  `## ` help text among them); and the module, class and function docstrings
  of `.py` files, where the tools describe themselves. Every other string is
  skipped: a test's made-up fixture lives in one, so it is never read.
- **What is a path** (`named_in`): a token that starts with one of the `ROOTS`
  and ends in a file extension or a `/`. What wraps it is trimmed, again and
  again until nothing more comes off: Markdown's emphasis and brackets
  (`**docs/a.md**`, `<docs/a.md>`), a sentence's closing `.`, `...` or `…`,
  and a `?query`. A `:12` or `::symbol` after it is not part of it. A token
  still holding a template or glob character (`<name>`, `*`, `{a,b}`, `…`,
  `$`, `~`, `%`) or a `..` names no one file and is skipped, and an absolute
  path starts with no root. A path is read from the repository's root,
  wherever it is named.
- **What exists** (`core.Tree`): a file git tracks or would track (so a new
  file counts before `git add`, and a deleted one does not), a directory
  holding one, or a path git ignores whose directory exists (`.env`,
  `taskswarm/config.local.toml`): made on a machine, never committed, so named
  on purpose.
- **A `make` target** is read in a code span (`` `make docs-lint` ``), where
  `make` is the command and not the verb, and on a line of a code fence that
  starts with `make` (paths in a fence stay unread: a fence holds examples).
  Each target the command names, past its flags and `VAR=value`s, must be a
  target of the root `Makefile`.

A path named on purpose though absent from the tree (a file a command creates,
a file a sibling branch adds) is excused where it is named, with the reason:
an HTML comment `<!-- lint: allow(named-path) <why> -->` on the line or in the
run of them just above it in Markdown, and a comment
`lint: allow(named-path) <why>` on the line or the one just above it in code.
In a docstring, where no comment fits, the allow is written in the docstring
itself, on the line or the one just above it.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from tools.docs_lint.core import Doc, Violation, allowed_line, grants, violation

RULE = "named-path"

# The top-level folders a named path may start with. The list is fixed, not
# read from the tree, so the names into a folder that is deleted still fail; a
# new top-level folder is added here.
ROOTS = frozenset(
    {"taskswarm", "tests", "tools", "connectors", "agent_bin", "deploy", "services"}
    | {".github", ".claude", ".githooks"}
)

CODE_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".sh"})
MARKDOWN_NAMES = frozenset({"CLAUDE.md", "README.md"})

# A token: what a path is made of, and the template and glob characters that
# mark one as a pattern rather than a path.
_TEMPLATE = frozenset("*?{}<>$…~%\\")
_TOKEN = re.compile(r"[\w./\-*?{}<>$…~%\\]+")
_WRAPPING = "*_?<>"
_QUERY = re.compile(r"\?[\w=]*$")
_CODE_SPAN = re.compile(r"(`+)(.+?)\1")
# `make` as a command: what follows it up to the end of the command.
_MAKE = re.compile(r"(?<![\w./-])make((?:[ \t]+[^\s;&|()`#]+)*)")
_FENCED_MAKE = re.compile(r"\s*(?:\$\s+)?make\b")
_TARGET = re.compile(r"[a-z][\w.-]*")
# The flags of `make` that take the next word as their argument (`make -C dir`).
_FLAG_ARGUMENTS = frozenset({"-C", "-f", "-I", "-o", "-W", "--directory", "--file"})
# A `Makefile` rule's targets: names before a `:` or `::` that does not go on
# into an assignment (`:=`, `::=`, `:::=`).
_RULE_LINE = re.compile(r"^([\w./-]+(?:[ \t]+[\w./-]+)*)[ \t]*::?(?![:=])", re.MULTILINE)


def makefile_targets(makefile: str) -> frozenset[str]:
    """The targets a `Makefile`'s rules define."""
    return frozenset(t for m in _RULE_LINE.finditer(makefile) for t in m.group(1).split())


def reads(path: str) -> bool:
    """Whether this rule reads the file at `path`."""
    at = PurePosixPath(path)
    if at.suffix == ".md":
        return at.name in MARKDOWN_NAMES or at.parts[0] == "docs" or ".claude" in at.parts
    if at.suffix in (".yml", ".yaml"):
        return at.parts[0] == ".github"
    return at.suffix in CODE_SUFFIXES or path == "Makefile" or at.parts[0] == ".githooks"


def _texts(doc: Doc) -> list[tuple[int, str]]:
    """The text the rule reads for paths in `doc`, as `(0-based line, text)`."""
    if doc.is_markdown:
        return [(i, line) for i, line in enumerate(doc.lines) if i not in doc.fenced]
    comments = [(i, text) for i, texts in doc.comments.items() for text in texts]
    return sorted(comments + list(doc.docstrings.items()))


def _trimmed(token: str) -> str:
    """`token` without what wraps it, trimmed until nothing more comes off."""
    while True:
        trimmed = _QUERY.sub("", token.strip(_WRAPPING).rstrip(".…"))
        if trimmed == token:
            return token.removeprefix("./")
        token = trimmed


def _path_of(token: str) -> str | None:
    """The path `token` names, as written, or None when it is not shaped like one."""
    token = _trimmed(token)
    if _TEMPLATE.intersection(token) or ".." in token:
        return None
    last = token.rsplit("/", 1)[-1]
    extension = last.rpartition(".")[2] if "." in last else ""
    if "/" not in token or not (token.endswith("/") or extension.isalnum()):
        return None
    return token


def named_in(text: str) -> list[str]:
    """Each path `text` names that starts with one of the `ROOTS`."""
    paths = (_path_of(token) for token in _TOKEN.findall(text))
    return [path for path in paths if path and path.split("/", 1)[0] in ROOTS]


def targets_in(command: str) -> list[str]:
    """The targets each `make` command in `command` names."""
    found = []
    for call in _MAKE.finditer(command):
        words = iter(call.group(1).split())
        for word in words:
            if word in _FLAG_ARGUMENTS:
                next(words, None)
            elif word.startswith("-") or "=" in word or word.isdigit():
                continue  # a flag, a variable, a job count
            elif _TARGET.fullmatch(word):
                found.append(word)
            else:
                break  # a placeholder or prose: the command's words end here
    return found


def _make_texts(doc: Doc) -> list[tuple[int, str]]:
    """The commands the rule reads for `make` targets: each code span in what
    it reads for paths, and each line of a Markdown fence that runs `make`."""
    spans = [
        (index, span.group(2)) for index, text in _texts(doc) for span in _CODE_SPAN.finditer(text)
    ]
    fenced = [
        (index, doc.lines[index])
        for index in sorted(doc.fenced)
        if _FENCED_MAKE.match(doc.lines[index])
    ]
    return spans + fenced


def _missing(doc: Doc) -> list[tuple[int, str]]:
    """What `doc` names that does not exist: `(0-based line, message)`."""
    wrong = [
        (
            index,
            f"names `{path}`, which does not exist: point it at where that is now, or "
            "remove it (or allow it, saying why it is named on purpose)",
        )
        for index, text in _texts(doc)
        for path in named_in(text)
        if not doc.tree.has(path)
    ]
    wrong += [
        (index, f"names `make {target}`, which is not a target in the Makefile")
        for index, command in _make_texts(doc)
        for target in targets_in(command)
        if target not in doc.tree.targets
    ]
    return wrong


def _allowed(doc: Doc, index: int) -> bool:
    """Whether line `index` is excused: by an allow in a comment, or, on a
    docstring's line, by one written in a docstring on it or just above it."""
    if allowed_line(doc, index, RULE):
        return True
    near = (doc.docstrings.get(at, "") for at in (index, index - 1))
    return index in doc.docstrings and any(grants(text, RULE) for text in near)


def check(doc: Doc) -> list[Violation]:
    if not reads(str(doc.path)):
        return []
    return [
        violation(doc, RULE, message, line=index + 1)
        for index, message in _missing(doc)
        if not _allowed(doc, index)
    ]
