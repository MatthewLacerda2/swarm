"""How an agent's assignment ends.

A tool call gives back a `Result`: the text for the model, whether it is an error, and
an `Outcome` when the call ends the assignment (a worker's report, a reviewer's verdict,
the lead's finish, a plan from the planner). The agent's loop also ends with an
`Outcome` when the agent stops without handing in (`failed`, with a reason) or ends its
turn to wait (`idle`). `STOP_REASONS` says each reason in words for whoever owns the work.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from .run import Run


@dataclass
class Outcome:
    kind: str  # planned | report | verdict | finish | idle | failed
    data: dict = field(default_factory=dict)
    reason: str = (
        ""  # for failed: hard_stop, agent_budget, task_budget, context, api_error, calls, ...
    )


Result = tuple[str, bool, Outcome | None]
Handler = Callable[[Run, str, sqlite3.Row, bool, dict], Awaitable[Result]]

# Why an agent stopped without handing in, in words for whoever owns its work.
STOP_REASONS = {
    "agent_budget": "its agent has not enough budget left for another call",
    "task_budget": "the task and its sub-team have not enough of the task's budget left for another call",
    "compact_budget": "its agent has not enough budget left to compact its memory at full length",
    "compact_task_budget": "the task and its sub-team have not enough of the task's budget left for its "
    "agent to compact its memory at full length",
    "context": "its agent's memory overflowed",
    "api_error": "the model API kept failing",
    "calls": "its agent used all its calls without handing in",
    "silent": "its agent stopped without handing in",
    "refusal": "the model refused to continue",
    "sandbox": "its terminal could not be started",
    "team_stalled": "its sub-tasks stopped moving and its worker did not act",
}
