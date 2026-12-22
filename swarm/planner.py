"""What the planner is told: its assignment, with the limits that are its own (the system
prompt's are the team's), and those limits again whenever a resumed run continues it. The
other roles' first messages are in assignments.py."""

from __future__ import annotations

from .prompts import identity
from .run import Run


def planner_first(run: Run) -> str:
    """The planner's assignment, with the limits that are its own (the system prompt's are the team's)."""
    task = run.db.get_meta("task")
    return (
        f"{identity(run, 'planner', 'planner')}\n\n# The task\n\n{task}\n\n{_planner_limits(run)}"
    )


def planner_resumed(run: Run) -> str:
    """What a planner is told when a resumed run continues it: its limits as they are now. A resume
    can change them (`--set`, `--budget`), and its calls are counted anew, so what its first message
    said may no longer be the number the code holds it to."""
    return (
        "[The run was stopped and has resumed. Carry on from where you were. Your limits are these now; "
        "where they differ from what you were told before, these hold.]\n\n" + _planner_limits(run)
    )


def _planner_limits(run: Run) -> str:
    cfg = run.cfg
    spent = run.budget.agent_spent.get("planner", 0.0)
    money = f"US$ {cfg.planner_budget:.2f}" + (
        f" in all, of which US$ {spent:.2f} is spent," if round(spent, 2) else ""
    )
    team = (
        f" (the team's are {cfg.max_tokens:,}, as Limits says)"
        if cfg.plan_max_tokens != cfg.max_tokens
        else ""
    )
    return (
        "# Your limits\n\n"
        f"- You have {cfg.plan_max_calls} model calls and {money} to set the plan. You are told when 80% of "
        "your calls are used, then at every 5%, then at every 1% from 95%.\n"
        f"- Each of your replies can be at most {cfg.plan_max_tokens:,} tokens, your thinking included{team}. "
        "A `plan` call is one reply, so the whole plan has to fit in it after your thinking. A reply cut off "
        "at the limit does nothing, and is paid for all the same. Near the end of your money a reply is "
        f"shortened to what is left covers at its worst, down to {cfg.shortest_reply:.0%} of that limit; "
        "under that your money has run out. A compaction of your memory is never made with less room "
        "than a full reply: once what is left no longer covers one, the next compaction stops you, and the "
        "run with you. A summary cut off at its limit is asked for once more, with more room; where the "
        "money left does not cover that, it stops you the same way.\n"
        "- The gates check the plan when you send it. If they refuse it, nothing is set: fix what they list "
        "and call `plan` again.\n"
        "- If your calls or your money run out before the gates accept a plan, the run stops there. Nobody "
        "plans in your place."
    )
