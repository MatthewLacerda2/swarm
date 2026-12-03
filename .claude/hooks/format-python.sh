#!/bin/bash
# PostToolUse hook: format the Python file an Edit or Write just touched, and sort
# its imports, so the format gate is never what fails. It runs the ruff that the
# file's own checkout pinned (`<checkout>/.venv/bin/ruff`, there after `uv sync`),
# with that checkout's `pyproject.toml`.
#
# Only the formatter and the import order: `ruff check --fix` as a whole would
# delete an import between the edit that adds it and the edit that uses it.
#
# Silent either way, and always exit 0: a file that does not parse or a checkout with
# no `.venv` is `make lint`'s to report, not this hook's, and a file outside this
# project is nobody's to format from here.
file="$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("tool_input", {}).get("file_path", ""))' 2>/dev/null)"
case "$file" in
  *.py)
    [ -f "$file" ] || exit 0
    root="$(git -C "$(dirname "$file")" rev-parse --show-toplevel 2>/dev/null)" || exit 0
    # Only this project's checkouts (its worktrees are under it): a file of
    # another repository is not this project's to format.
    case "$root/" in "${CLAUDE_PROJECT_DIR:-/nonexistent}"/*) ;; *) exit 0 ;; esac
    ruff="$root/.venv/bin/ruff"
    [ -x "$ruff" ] || exit 0
    cd "$root" || exit 0
    "$ruff" check --quiet --force-exclude --select I --fix "$file" >/dev/null 2>&1
    "$ruff" format --quiet --force-exclude "$file" >/dev/null 2>&1
    ;;
esac
exit 0
