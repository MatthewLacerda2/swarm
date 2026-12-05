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

# ruff, then ty, the type checker (the settings of both are in pyproject.toml),
# then the house lint: file and test length, marker comments, and a reason on
# every type-checker silence (tools/house_lint.py says why). All three read
# every Python file git would commit. Seconds; the pre-commit hook runs this
# and nothing else.
lint:
	$(UV_RUN) ruff check .
	$(UV_RUN) ruff format --check .
	$(UV_RUN) ty check
	$(TOOLS_PYTHON) tools/house_lint.py .

# The repository's own tools (tools/), tested with unittest, after the docs
# lint: they need nothing installed, so they never wait on the project's
# environment.
tools: docs-lint
	$(TOOLS_PYTHON) -m unittest discover --start-directory tools/tests --top-level-directory .

# The size and shape of what an agent loads (CLAUDE.md files and skills), and
# that the paths and make targets the docs and comments name exist
# (tools/docs_lint/). It reads the docs, so it runs on every change.
.PHONY: docs-lint
docs-lint: tools-python
	$(TOOLS_PYTHON) -m tools.docs_lint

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

# What `make lint` reads, as git pathspecs: every Python file, the settings of
# ruff and ty (pyproject.toml; a ty.toml would take precedence, so lint runs
# for one and the house lint refuses it), the lock `uv run --locked` holds them
# to (and the packages ty reads the types of), the Python they run on, and the
# recipe itself.
LINT_READS := '*.py' pyproject.toml ty.toml '*/ty.toml' uv.lock .python-version Makefile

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

# What .githooks/pre-commit runs: the docs lint, then the lint gate, never
# the tests. An agent commits many times per task, and the tests take minutes;
# they are `make check`, before a push. The docs lint runs on every commit,
# one that stages only Markdown included: it is how a new or grown CLAUDE.md
# or skill is judged when it is committed. It reads the docs on disk, which
# pre-commit-scope does not compare with the index. By hand, `make
# pre-commit` lints whatever is on disk.
PRE_COMMIT_SCOPE ?= lint
pre-commit: docs-lint
	@if [ "$(PRE_COMMIT_SCOPE)" = skip ]; then \
		echo "pre-commit: lint skipped, the commit stages none of $(LINT_READS)."; \
	elif ! $(UV) lock --check >/dev/null 2>&1; then \
		echo "pre-commit: uv.lock does not match pyproject.toml, so every gate refuses to run. Fix: uv lock, and stage uv.lock."; \
		exit 1; \
	elif ! $(MAKE) --no-print-directory lint; then \
		echo "pre-commit: lint failed. Fix: make fix (type errors, file length, test length, marker comments and silences by hand)."; \
		exit 1; \
	fi
	@echo "pre-commit: ok"

# ---------------------------------------------------------------------------
# Regression check  (CI's `regression` job, from this checkout; not a gate)
# ---------------------------------------------------------------------------
# A bug fix's changed tests, laid over its base in a scratch worktree (removed
# afterwards) and run there: at least one must fail (tools/regression.py).
# PR=N reads what it owes (what its description, title and commit messages
# close) and takes the base this branch left;
# BASE=<sha> names the base, and alone runs the changed tests on it whatever
# they fix. It judges the head commit, so commit first. tests/ runs with
# `$(UV) run --frozen pytest` in the base's worktree, from the base's own lock,
# so it needs what `make test` needs; tools/tests/ runs with TOOLS_PYTHON. CI
# runs the two steps apart and prepares the runner only when `plan` says a
# test is owed: `regression-plan PR=N BASE=<sha>`, then `regression-run BASE=<sha>`.
.PHONY: regression regression-plan regression-run
REGRESSION := $(TOOLS_PYTHON) tools/regression.py
regression regression-plan regression-run: tools-python

regression:
	$(REGRESSION) check $(if $(PR),--pr $(PR)) $(if $(BASE),--base $(BASE)) --uv $(UV)

regression-plan:
	$(REGRESSION) plan --pr $(PR) --base $(BASE)

regression-run:
	$(REGRESSION) run --base $(BASE) --uv $(UV)

# ---------------------------------------------------------------------------
# Merge queue  (tools/merge_queue/: its __init__.py docstring is the design)
# ---------------------------------------------------------------------------
# `make queue` merges cleared pull requests into main once CI really passed on
# their head: PRS="12 14" for those, or ARGS=--watch for the ones labelled
# `queue`; ARGS=--dry-run only reads; --for MINUTES bounds a watch (default 70).
# `make mergeable PR=12` asks the same questions read-only: may it merge now?
.PHONY: queue mergeable
queue mergeable: tools-python

queue:
	$(TOOLS_PYTHON) -m tools.merge_queue $(PRS) $(ARGS)

mergeable:
	$(TOOLS_PYTHON) -m tools.merge_queue --mergeable $(PR)

# ---------------------------------------------------------------------------
# Repository setup  (run once, by a person; needs `gh`)
# ---------------------------------------------------------------------------
# The issue labels CLAUDE.md's rules are written against. `--force` updates a
# label that already exists, such as GitHub's stock `documentation`; the stock
# labels that overlap these are deleted (`-`: already gone is fine).
.PHONY: labels
labels:
	gh label create infrastructure --force --color D93F0B --description "Tools and guardrails for developing: CI, gates, harnesses. None of it runs in a swarm."
	gh label create architecture   --force --color B60205 --description "Structure and conventions: who owns what, the store and run-folder formats, the sandbox's boundary."
	gh label create fix            --force --color EE0701 --description "Something broken or overlooked."
	gh label create foundation     --force --color 0E8A16 --description "Groundwork inside the tool that later features stand on."
	gh label create feat           --force --color A2EEEF --description "A new capability or resource."
	gh label create refactor       --force --color C5DEF5 --description "A big change, beside its type: flags the PR for the independent review."
	gh label create sonnet         --force --color 7057FF --description "Clear enough for a Sonnet coder, beside its type: nothing to decide or find out."
	gh label create documentation  --force --color 0075CA --description "Edit/add documentation; never waits its turn."
	gh label create planning       --force --color FBCA04 --description "Changes a decision or the design, or not settled yet. Do not start."
	gh label create human          --force --color 5319E7 --description "Needs a human in the loop end to end. Do not start."
	gh label create agent          --force --color F95F2B --description "Filed by an agent on its own; treated like any other issue."
	gh label create dependencies   --force --color 0386F6 --description "A Dependabot bump (.github/dependabot.yml)."
	gh label create queue          --force --color 1D76DB --description "Reviewed and cleared to merge: \`make queue ARGS=--watch\` takes it once it is ready."
	-@for l in bug enhancement duplicate invalid question wontfix "good first issue" "help wanted" minor; do \
		gh label delete "$$l" --yes 2>/dev/null; done

# ---------------------------------------------------------------------------
# Reports  (run by hand; read-only, never a gate, never in CI)
# ---------------------------------------------------------------------------
# Every unticked item under a `## For a human` heading on a pull request
# merged since SINCE (ISO 8601, UTC), as Markdown to paste into a report, then
# the open issues carrying both `planning` and `human`. REST only, through `gh`.
#
# claude-usage: where this repository's Claude Code tokens went since SINCE
# (YYYY-MM-DD, UTC; default 7 days ago): main session against subagents, by
# role and by model, and the context per merged pull request. It reads this
# machine's local transcripts only, and asks GitHub through `gh` for what
# merged; ARGS=--no-prs skips that. No agent runs it during its work.
.PHONY: checks claude-usage
checks claude-usage: tools-python

checks:
	@test -n "$(SINCE)" || { echo "checks: since when? e.g. make checks SINCE=2026-01-31T18:00:00Z (UTC)" >&2; exit 1; }
	@$(TOOLS_PYTHON) -m tools.human_checks --since "$(SINCE)"

claude-usage:
	$(TOOLS_PYTHON) -m tools.claude_usage $(if $(SINCE),--since $(SINCE)) $(ARGS)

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
