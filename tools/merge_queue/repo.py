"""What the queue asks of the local clone: heads, diffs, conflicts, the rebase.

Nothing here touches a worktree somebody is working in. Conflicts are asked of
`git merge-tree --write-tree` (no checkout), and the one rebase the queue does
happens in a **detached throwaway worktree it creates and removes**: an agent
may be standing in the branch's real worktree, and rewriting it underneath them
is not the queue's to do. The worktree shares the clone's config, so a merge
driver registered there runs in the rebase too. The push carries
`--force-with-lease` against the head the pull request had when the queue
looked, so a push from anywhere else in the meantime is refused rather than
overwritten. A conflict is never resolved here: a machine that cannot say why
the code is shaped as it is does not get to pick a side.

Every fetch of `main` also asks whether `main` has changed **the queue's own
code** since the commit this process loaded it from ([`Code`]): when it has, the
run stops rather than judge with the old rules, the queue's own merges
included ([`OldCode`]). A pull would not reload what is already imported, so a
watch brings itself up to date by starting again (`update.py`), and only from a
checkout it can move without moving anybody's work.
"""

from __future__ import annotations

import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from tools.merge_queue import github, order, talk
from tools.review_triggers import PLAIN_DIFF

BASE = "main"
UPSTREAM = f"origin/{BASE}"
RULESET = ".github/rulesets/main.json"
# How far back `main`'s first parents are read for its red streak.
MAIN_DEPTH = 20
# The checkout this process's `tools` package was imported from.
CODE_ROOT = Path(__file__).resolve().parents[2]


class OldCode(talk.MachineDown):
    """`main` changed the queue's own code since this process loaded it: running
    again only helps once the checkout holds `main`'s. `changed` names the files."""

    def __init__(self, message: str, changed: list[str]) -> None:
        super().__init__(message)
        self.changed = changed


@dataclass(frozen=True)
class Code:
    """The queue's code as this process holds it: the commit its checkout stood
    at, and every file of `tools/` imported, relative to the checkout."""

    commit: str
    files: tuple[str, ...]

    @classmethod
    def loaded(cls) -> Code:
        """Read at start, once the imports are done: a later pull does not
        change what is already running."""
        done = talk.git("rev-parse", "HEAD", cwd=str(CODE_ROOT))
        if done.returncode != 0:
            raise talk.Refused(f"{CODE_ROOT} is not a git checkout: {done.stderr.strip()}")
        tools = CODE_ROOT / "tools"
        named = (getattr(module, "__file__", None) for module in list(sys.modules.values()))
        found = {Path(name).resolve() for name in named if name}
        files = sorted(
            f.relative_to(CODE_ROOT).as_posix() for f in found if f.is_relative_to(tools)
        )
        return cls(done.stdout.strip(), tuple(files))


class Clone:
    """The clone at `root`, with answers cached by the commits they are about."""

    def __init__(self, root: str) -> None:
        self.root = root
        self.code: Code | None = None  # the queue's own, once set: each fetch holds it
        self.main = ""
        self._pairs: dict[frozenset[str], list[str] | None] = {}
        self._paths: dict[str, list[str]] = {}
        self._covers: dict[tuple[str, str, str], bool] = {}

    def ask(self, *args: str) -> str:
        """A local question whose failure must not read as an empty answer."""
        done = talk.git(*args, cwd=self.root)
        if done.returncode != 0:
            raise talk.Refused(f"git {' '.join(args[:2])}: {done.stderr.strip()}")
        return done.stdout

    def common_dir(self) -> Path:
        found = self.ask("rev-parse", "--git-common-dir").strip()
        return (Path(self.root) / (found or ".git")).resolve()

    def repository(self) -> str:
        """`owner/name` from `origin`: no API call."""
        return github.owner_and_name(self.ask("remote", "get-url", "origin"))

    def has(self, sha: str) -> bool:
        return talk.git("cat-file", "-e", f"{sha}^{{commit}}", cwd=self.root).returncode == 0

    def fetch(self, heads: list[str]) -> None:
        """`main`, and any head this clone does not hold yet."""
        missing = [h for h in heads if h and not self.has(h)]
        done = talk.git_net("fetch", "--quiet", "origin", BASE, *missing, cwd=self.root)
        if done.returncode != 0:
            raise talk.Refused(f"git fetch: {done.stderr.strip()}")
        self.main = self.ask("rev-parse", UPSTREAM).strip()
        self.hold_code()

    def hold_code(self) -> None:
        """Stop when `main` changed the queue's own code since the commit it was
        loaded from. A checkout ahead of `main`, or with local changes, is not
        older: only what `main` changed past their merge base counts."""
        if self.code is None or not self.code.files:
            return  # no files would diff the whole tree
        loaded = self.code.commit
        if not self.has(loaded):
            raise talk.MachineDown(
                f"{self.root} does not hold {loaded[:7]}, the commit the queue's code was "
                f"loaded from ({CODE_ROOT}): run the queue from a checkout of this clone."
            )
        since = f"{loaded}...{UPSTREAM}"
        out = self.ask("diff", *PLAIN_DIFF, "--name-only", since, "--", *self.code.files)
        if changed := out.splitlines():
            names = ", ".join(f"`{path}`" for path in changed)
            raise OldCode(
                f"`{BASE}` changed the queue's own code since {loaded[:7]}, which this run "
                f"was loaded from ({names}): it would judge with the old.",
                changed,
            )

    def changed(self, head: str) -> list[str]:
        """The paths the pull request changes: its head against its merge base
        with `main`, both ends of a rename."""
        key = f"{head} {self.main}"
        if key not in self._paths:
            out = self.ask("diff", *PLAIN_DIFF, "--name-only", f"{UPSTREAM}...{head}")
            self._paths[key] = [line for line in out.splitlines() if line]
        return self._paths[key]

    def base(self, head: str) -> str:
        """`head`'s merge base with `main`: where the pull request's change starts."""
        return self.ask("merge-base", head, UPSTREAM).strip()

    def file(self, rev: str, path: str) -> str | None:
        """`path` as `rev` has it, or `None` where it has no such file."""
        done = talk.git("show", f"{rev}:{path}", cwd=self.root)
        return done.stdout if done.returncode == 0 else None

    def since(self, path: str, text: str) -> str | None:
        """When `main` first held `text` in `path`: the committer time (ISO 8601)
        of the first of `main`'s first parents that brought it, a merge read
        against the `main` it landed on; `None` while `main` holds none."""
        where = ("--first-parent", "--reverse", "--format=%cI", f"-S{text}", UPSTREAM)
        out = self.ask("log", *where, "--", path)
        return next(iter(out.split()), None)

    def covers(self, reviewed: str, head: str) -> bool:
        """Whether `head` is `reviewed`'s change and nothing else: its tree is
        exactly what replaying `reviewed` onto `head`'s base gives.

        The replay is a three-way merge with no checkout (`git merge-tree
        --write-tree --merge-base`): `reviewed`'s change, from its own merge
        base with `main`, onto `head`'s merge base. Equal trees mean a rebase
        that resolved nothing; any line moved, re-indented or added, a binary
        file changed, or a conflict, means not. A commit that cannot be
        fetched, or a question git cannot answer, is `False`: the review is
        then owed, never assumed.
        """
        if reviewed.lower() == head.lower():
            return True
        key = (reviewed, head, self.main)
        if key not in self._covers:
            self._covers[key] = self._covers_now(reviewed, head)
        return self._covers[key]

    def _covers_now(self, reviewed: str, head: str) -> bool:
        if not self.has(reviewed):
            talk.git_net("fetch", "--quiet", "origin", reviewed, cwd=self.root)
        bases = [talk.git("merge-base", sha, UPSTREAM, cwd=self.root) for sha in (reviewed, head)]
        tree = talk.git("rev-parse", f"{head}^{{tree}}", cwd=self.root)
        if any(done.returncode != 0 for done in (*bases, tree)):
            return False
        old_base, new_base = (done.stdout.strip() for done in bases)
        replay = talk.git(
            "merge-tree",
            "--write-tree",
            f"--merge-base={old_base}",
            new_base,
            reviewed,
            cwd=self.root,
        )
        replayed = replay.stdout.split("\n", 1)[0].strip()
        return replay.returncode == 0 and replayed == tree.stdout.strip()

    def conflicts(self, one: str, other: str) -> list[str] | None:
        """The paths two commits conflict on, or `None` (clean, or git could not say)."""
        key = frozenset((one, other))
        if key not in self._pairs:
            done = talk.git("merge-tree", "--write-tree", "--name-only", one, other, cwd=self.root)
            self._pairs[key] = order.conflict_paths(done.returncode, done.stdout)
        return self._pairs[key]

    def contains(self, head: str, sha: str) -> bool:
        """Whether `head` holds commit `sha`. A question git cannot answer is `Refused`."""
        done = talk.git("merge-base", "--is-ancestor", sha, head, cwd=self.root)
        if done.returncode not in (0, 1):
            raise talk.Refused(f"git merge-base --is-ancestor: {done.stderr.strip()}")
        return done.returncode == 0

    def main_commits(self) -> list[str]:
        """`main`'s first parents, newest first: each one a merge or a direct push."""
        out = self.ask("rev-list", "--first-parent", f"--max-count={MAIN_DEPTH}", UPSTREAM)
        return out.split()

    def ruleset(self) -> str:
        """The ruleset as `main` has it: what protects `main` is what counts."""
        text = self.file(UPSTREAM, RULESET)
        if text is None:
            raise talk.Refused(
                f"`{UPSTREAM}` has no {RULESET}: that ruleset names the checks CI must pass"
                " (`CI ok`), and without it the queue cannot tell a green pull request from"
                " one never checked. Merge the branch that adds it, then run this again."
            )
        return text

    def rebase(self, branch: str, head: str, push: bool) -> tuple[str | None, list[str]]:
        """Rebase `branch` onto `main` in a throwaway worktree; push it when `push`.

        Returns the new head (`head` itself when it already held `main`'s tip,
        and then nothing is pushed), or `None` and why not.
        """
        with tempfile.TemporaryDirectory(prefix="merge-queue-") as scratch:
            work = str(Path(scratch) / "wt")
            made = talk.git("worktree", "add", "--detach", work, head, cwd=self.root)
            if made.returncode != 0:
                raise talk.MachineDown(f"could not check {branch} out: {made.stderr.strip()}")
            try:
                return self._rebase_in(work, branch, head, push)
            finally:
                talk.git("worktree", "remove", "--force", work, cwd=self.root)

    def _rebase_in(
        self, work: str, branch: str, head: str, push: bool
    ) -> tuple[str | None, list[str]]:
        # The queue's own commits: its name, and no signing key it may not have.
        who = ("-c", "user.name=merge queue", "-c", "user.email=merge-queue@noreply")
        unsigned = ("-c", "commit.gpgSign=false")
        done = talk.git(*who, *unsigned, "rebase", UPSTREAM, cwd=work)
        if done.returncode != 0:
            listed = talk.git("diff", "--name-only", "--diff-filter=U", cwd=work).stdout.split()
            talk.git("rebase", "--abort", cwd=work)
            if not listed:
                why = (done.stderr or done.stdout).strip() or f"exit {done.returncode}"
                return None, [f"the rebase onto `{BASE}` failed without a conflict: {why}"]
            where = ", ".join(f"`{p}`" for p in listed)
            return None, [
                f"it conflicts with `{BASE}` in {where}: resolve it on the branch and push."
            ]
        fresh = talk.git("rev-parse", "HEAD", cwd=work).stdout.strip()
        if push and fresh != head:
            lease = f"--force-with-lease=refs/heads/{branch}:{head}"
            pushed = talk.git_net("push", lease, "origin", f"HEAD:refs/heads/{branch}", cwd=work)
            if pushed.returncode != 0:
                return None, [f"the rebased push was refused: {pushed.stderr.strip()}"]
        return fresh, []
