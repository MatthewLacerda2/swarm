"""The compaction owed to an agent that went idle: work of its own, which no step of a run
waits for but the agent's own next turn, and none is ordered after.

An agent's cache expires while it is away, so the call that wakes it, or the compaction
then, pays its whole conversation at the cache-write price (US$ 1.11 at worst at 200,000
tokens on Sonnet), where while it is cached it is read for a tenth of that. So a long
memory past `compaction_trigger` is compacted as the agent goes idle, whatever ended its
turn (`owed`, the one rule). It starts once the turn has returned to whoever recorded and
handed on what it produced (`agent.run_agent` schedules it), and holds the agent's lock:
whoever needs the agent next finds it compacted, or waits for the lock, or gets there
first, and then this one is dropped. It writes nothing until the summary is back, so a
run killed during it resumes as if it had not started. Its reservation is optional
(`Budget.reserve`): one that does not fit is left out (`not_compacted`) and never sets the
hard stop itself; while it is in flight its reservation counts against the room other calls
see, like any call's. The orchestrator neither ends nor pauses a run while one is in flight
(`pending`), and one that crashes is logged and recorded (`crash`), as a job's is.
"""

from __future__ import annotations

import asyncio
import logging

from . import config, llm
from .agent import FRAMING, _compact, _is_compaction, _text_block
from .run import Run

log = logging.getLogger("swarm")

# Closes an agent's turn before its conversation is compacted as it goes idle. Stored only
# with the summary it led to.
WAITING = "[You ended your turn, to be woken when there is news.]"


def owed(run: Run, agent: str, est: int) -> bool:
    """Whether an agent that went idle with `est` tokens of conversation is compacted.

    Only a long memory (`Run.long_memory`) past `compaction_trigger`: under it the agent
    costs no more than it did before memories grew. Then every agent but the lead, always:
    a worker and a task's reviewer spend a task's budget, which the rest of the task spends
    while they wait, and reviewers are told nothing about money, so a rule that counted it
    could not be told to them; a compaction read from the cache costs a few cents. The
    lead, whose own budget no one else spends and which waits often, only when what is left
    of it, or of the run's before the hard stop, would not pay for that first call, with a
    reply's worth of tokens more for what wakes it. Money reserved by calls in flight is
    not counted: it is transient, and many times what those calls cost."""
    if not run.long_memory(agent) or est <= run.cfg.compaction_trigger:
        return False
    if agent != "lead":
        return True
    budget, reply = run.budget, run.max_tokens(agent)
    prompt = est + reply + FRAMING
    cold = llm.worst_case_cost(config.prices(run.call_settings(agent)[0]), prompt, reply, prompt)
    return cold > min(budget.agent_left(agent), budget.hard_stop - budget.spent)


def schedule(run: Run, agent: str) -> None:
    """Called as an agent's turn ends: start its compaction if one is owed."""
    if owed(run, agent, run.db.agent(agent)["context_est"]):
        job = asyncio.create_task(_compact_idle(run, agent), name=f"compact:{agent}")
        run.leaving.add(job)
        job.add_done_callback(run.leaving.discard)
        job.add_done_callback(lambda job: _crashed(run, agent, job))


async def pending(run: Run) -> None:
    """Wait for the compactions in flight."""
    await asyncio.gather(*run.leaving, return_exceptions=True)


def _crashed(run: Run, agent: str, job: asyncio.Task) -> None:
    """An error no one awaits it for is logged and recorded, as the orchestrator does a
    job's: the run folder says why the agent was next woken at full price."""
    if job.cancelled() or (exc := job.exception()) is None:
        return
    log.error("%s crashed", job.get_name(), exc_info=exc)
    run.db.event(agent, "crash", repr(exc)[:2000])


async def _compact_idle(run: Run, agent: str) -> None:
    lock = run.locks.setdefault(agent, asyncio.Lock())
    if lock.locked():
        return  # its next turn got there first
    async with lock:
        messages, est = run.db.history(agent), run.db.agent(agent)["context_est"]
        if not messages or _is_compaction(messages[-1]) or not owed(run, agent, est):
            return
        unsaved = 0
        if messages[-1]["role"] == "assistant":  # the summary is asked for after a user turn
            messages.append({"role": "user", "content": [_text_block(WAITING)]})
            unsaved = 1
        await _compact(run, agent, messages, est, leaving=True, unsaved=unsaved)
