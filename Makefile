# The one task runner. Every gate is a target here, and CI runs these exact
# targets and nothing else (.github/workflows/ci.yml), so a check never exists
# only in CI or only on a developer's machine. `make check` runs them all.

# The project's own environment (pyproject.toml, uv.lock). `--locked` fails
# when uv.lock no longer matches pyproject.toml, instead of quietly updating it:
# a gate that judges a different set of packages than the lock names judges
# nothing.
UV ?= uv
UV_RUN ?= $(UV) run --locked
# The one Python every gate runs on, here and in CI: uv reads .python-version
# for the project's environment, CI's setup-python reads it too, and so does
# this file.
PYTHON_VERSION := $(strip $(file < .python-version))
# tools/ is stdlib only, so its tests and the house lint run on a plain
# interpreter, with nothing installed and never the project's virtualenv.
# CI passes TOOLS_PYTHON=python.
TOOLS_PYTHON ?= python$(PYTHON_VERSION)

.DEFAULT_GOAL := check

# ---------------------------------------------------------------------------
# Gates  (`make check` before a push; CI runs each of them)
# ---------------------------------------------------------------------------
.PHONY: check lint tools test tools-python
check: lint tools test

# The interpreter the tools run on is there and is the pinned version, or the
# gate says what is missing and how to get it, rather than "not found".
tools-python:
	@$(TOOLS_PYTHON) -c 'import sys; sys.exit("%d.%d" % sys.version_info[:2] != sys.argv[1])' \
		$(PYTHON_VERSION) 2>/dev/null || { \
		echo "make: TOOLS_PYTHON=$(TOOLS_PYTHON) is not a Python $(PYTHON_VERSION) on PATH, and tools/ runs on one." >&2; \
		echo "make: install it from your distribution, or run 'uv python install $(PYTHON_VERSION)', which puts" >&2; \
		echo "make: python$(PYTHON_VERSION) in ~/.local/bin (have that on PATH); or pass TOOLS_PYTHON=/path/to/it." >&2; \
		exit 1; }

lint tools: tools-python

# ruff (its rules are in pyproject.toml), then the house lint: file and test
# length and marker comments (tools/house_lint.py says why). Seconds; the
# pre-commit hook runs this and nothing else.
lint:
	$(UV_RUN) ruff check .
	$(UV_RUN) ruff format --check .
	$(TOOLS_PYTHON) tools/house_lint.py .

# The repository's own tools (tools/), tested with unittest: they need nothing
# installed, so they never wait on the project's environment.
tools:
	$(TOOLS_PYTHON) -m unittest discover --start-directory tools/tests --top-level-directory .

# Whole runs with a scripted model, and the sandbox escape tests. They start
# real sandboxes, so they need what README.md's Requirements list (a user
# systemd session, bwrap, pasta, nft, the slice); no API key and no SearXNG.
test:
	$(UV_RUN) pytest

# ---------------------------------------------------------------------------
# Fixing  (what a failed lint points at)
# ---------------------------------------------------------------------------
# The formatter and ruff's safe fixes. Both run even when the first leaves
# errors behind, the formatter last, and the target fails if errors are left.
# House lint findings are not theirs: those are fixed by hand.
.PHONY: fix
fix:
	{ $(UV_RUN) ruff check --fix .; s=$$?; $(UV_RUN) ruff format . && exit $$s; }

# ---------------------------------------------------------------------------
# Clone setup and the pre-commit hook  (`make setup` once per clone)
# ---------------------------------------------------------------------------
# A setting in the repository's config, so it covers every worktree of the
# clone at once. The hooks path replaces any set before, which also stops
# hooks kept in .git/hooks from running. It is relative to each worktree, so a
# worktree on a branch older than .githooks/ runs no hook at all.
.PHONY: setup pre-commit-scope pre-commit
setup:
	git config core.hooksPath .githooks
	@echo "setup: each commit and merge now runs 'make pre-commit' (.githooks/), in every worktree of this clone."
	@echo "setup: hooks in .git/hooks no longer run, and a branch without .githooks/ runs none."
	@echo "setup: to commit work in progress anyway, use 'git commit --no-verify'."

# What `make lint` reads, as git pathspecs: every Python file, ruff's
# settings, the lock `uv run --locked` holds them to, the Python they run on,
# and the recipe itself.
LINT_READS := '*.py' pyproject.toml uv.lock .python-version Makefile

# The hook runs this while git's environment still points at the index being
# committed, and passes what it prints to `pre-commit`: `lint`, or `skip` when
# the commit stages nothing lint reads. Lint reads the working tree, so a
# commit whose files on disk are not what it lands is refused: lint would
# judge something other than the commit. That is an unstaged edit, an
# untracked file, or, under `git commit <path>`, a staged file the pathspec
# leaves out.
pre-commit-scope:
	@if git diff --cached --quiet -- $(LINT_READS); then echo skip; exit 0; fi; \
	if ! git diff --quiet -- $(LINT_READS) || [ -n "$$(git ls-files --others --exclude-standard -- $(LINT_READS))" ]; then \
		echo "pre-commit: lint reads the files on disk, and these are not what this commit lands:" >&2; \
		git diff --name-only -- $(LINT_READS) | sed 's/^/pre-commit:   /' >&2; \
		git ls-files --others --exclude-standard -- $(LINT_READS) | sed 's/^/pre-commit:   /' >&2; \
		echo "pre-commit: stage what belongs and commit without a path, or set the rest aside:" >&2; \
		echo "pre-commit: git stash push --keep-index --include-untracked" >&2; \
		exit 1; \
	fi; echo lint

# What .githooks/pre-commit runs: the lint gate, never the tests. An agent
# commits many times per task, and the tests take minutes; they are `make
# check`, before a push. By hand, `make pre-commit` lints whatever is on disk.
PRE_COMMIT_SCOPE ?= lint
pre-commit:
	@if [ "$(PRE_COMMIT_SCOPE)" = skip ]; then \
		echo "pre-commit: lint skipped, the commit stages none of $(LINT_READS)."; \
	elif ! $(UV) lock --check >/dev/null 2>&1; then \
		echo "pre-commit: uv.lock does not match pyproject.toml, so every gate refuses to run. Fix: uv lock, and stage uv.lock."; \
		exit 1; \
	elif ! $(MAKE) --no-print-directory lint; then \
		echo "pre-commit: lint failed. Fix: make fix (file length, test length and marker comments by hand)."; \
		exit 1; \
	fi
	@echo "pre-commit: ok"

# ---------------------------------------------------------------------------
# Spending  (real calls to the Anthropic API: run by a person, never by CI)
# ---------------------------------------------------------------------------
# One small real run of task-swarm, end to end: the API, the sandboxes with
# real internet, SearXNG, the store and the reviews, which the scripted tests
# cannot show. It spends the person's money, so it is never part of `check`,
# and no CI job, test or agent runs it. It says what it will run and the most
# it can cost (the run's hard stop, worked out by RunConfig itself), and sends
# nothing unless a person types `y` at a terminal: that is the only way it
# sends anything, on purpose. Without a terminal, or under CI, it refuses.
# LIVE_BUDGET and LIVE_TASK change the run.
LIVE_BUDGET ?= 0.30
LIVE_TASK ?= For Qdrant, Milvus and Weaviate, find the latest stable release: store each \
	database's name, release version and release date, with the release page as the source.
# The most a run on LIVE_BUDGET can cost, from the code that enforces it.
LIVE_MOST := import sys; from taskswarm import config; \
	print(f"{config.RunConfig(run_id='live-check', run_budget=float(sys.argv[1])).hard_stop:.2f}")
export LIVE_BUDGET LIVE_TASK LIVE_MOST
.PHONY: live-check
live-check:
	@if [ -n "$(CI)" ]; then echo "live-check: CI is set; this spends money and CI never runs it. Nothing was sent." >&2; exit 1; fi; \
	most=$$($(UV_RUN) python -c "$$LIVE_MOST" "$$LIVE_BUDGET") || exit 1; \
	set -- $(UV_RUN) task-swarm run --id "live-check-$$(date +%Y%m%d-%H%M%S)" --budget "$$LIVE_BUDGET" --planner none; \
	echo "live-check: this runs task-swarm for real, against the Anthropic API, with your key:"; \
	echo "live-check:   $$* \"$$LIVE_TASK\""; \
	echo "live-check: the most it can cost is US$$ $$most (the run's hard stop for a budget of US$$ $$LIVE_BUDGET)."; \
	curl -s -o /dev/null -m 3 http://127.0.0.1:8888/ || \
		echo "live-check: SearXNG is not answering on 127.0.0.1:8888, so the agents' searches will fail (README.md, Quick start)."; \
	echo "live-check: the project's rule: every real run gets an entry in smoke-log.local.md (CLAUDE.md): the command,"; \
	echo "live-check: the setup, the cost per agent and what it showed. Keep the run's folder."; \
	if [ ! -t 0 ]; then \
		echo "live-check: stdin is not a terminal, so no person is there to agree to the spending. Nothing was sent." >&2; \
		exit 1; \
	fi; \
	printf 'live-check: send it? Type y to run, anything else stops: '; read -r answer; \
	[ "$$answer" = y ] || { echo "live-check: nothing was sent."; exit 1; }; \
	"$$@" "$$LIVE_TASK"
