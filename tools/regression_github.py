"""How `tools/regression.py` asks GitHub, and reads a failed answer.

Every question goes through `gh api` (REST, never GraphQL). A call that fails
is one of two things, and the difference decides whom `regression.py` blames:

    NotThere     GitHub answered that the path is not there (a 404, a 410, a
                 422): for an issue a closing keyword names, its number
    Unanswered   GitHub gave no answer about the path: no network, refused or
                 missing credentials, a token lacking a permission, a rate
                 limit, GitHub's own 5xx, or a message not recognised here.
                 Its message names the cause and what to do.

`gh`'s message is read with the merge queue's words
(`tools/merge_queue/talk.py`). Where the queue takes a message it does not
know for an answer (it decides whether to retry), this takes it for none: only
GitHub's own 404, 410 or 422 is blamed on the path.

Pure but for `gh`.
"""

from __future__ import annotations

import json
import re
import subprocess

if __package__:
    from tools.merge_queue.talk import TRANSPORT_STATUS, auth, rate_limited, transport
else:  # imported by `regression.py` run as a script: its own folder is on the path
    from merge_queue.talk import TRANSPORT_STATUS, auth, rate_limited, transport

# `gh api` saying GitHub answered that the path is not there (or not valid).
NOT_THERE = re.compile(r"\(HTTP (?:404|410|422)\)")


class NotThere(LookupError):
    """GitHub answered that a `gh api` path is not there."""


class Unanswered(Exception):
    """A `gh api` call GitHub gave no answer to: the network, the credentials
    or GitHub itself failed, so nothing is known about the path."""


def unanswered(said: str) -> str | None:
    """Why a failed `gh api` call says nothing about its path, and what to do;
    `None` when GitHub answered that the path is not there."""
    if NOT_THERE.search(said):
        return None
    if "resource not accessible by integration" in said.lower():
        return "the job's token lacks a permission: check the workflow's `permissions:`."
    if auth(said):
        return "`gh` has no credentials GitHub accepts: run `gh auth status`, then `gh auth login`."
    if rate_limited(said) or "(HTTP 429)" in said:
        return "GitHub's rate limit: retry later."
    if TRANSPORT_STATUS.search(said):
        return "GitHub's own error: retry later (https://www.githubstatus.com)."
    if transport(said):
        return "GitHub could not be reached: check the network, then retry."
    return "`gh` failed for a reason not recognised here: see its message."


def gh(path: str) -> dict:
    """One GitHub REST answer (`gh api`, never GraphQL); `NotThere` when
    GitHub says there is none, such as an issue number that does not exist,
    and `Unanswered` when it gave no answer at all."""
    done = subprocess.run(("gh", "api", path), text=True, capture_output=True)
    if done.returncode:
        said = done.stderr.strip() or done.stdout.strip()
        if why := unanswered(said):
            raise Unanswered(f"`gh api {path}`: {said}\n{why}")
        raise NotThere(f"`gh api {path}`: {said}")
    return json.loads(done.stdout)
