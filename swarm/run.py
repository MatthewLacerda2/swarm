"""A run: its folder, database, budget, store and model client."""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import config, llm
from .db import DB
from .store import Store

FOLDERS = ("work", "store", "channels", "deliverable", "outputs", "sys")


@dataclass
class Run:
    cfg: config.RunConfig
    db: DB
    budget: llm.Budget
    llm: llm.LLM
    system: list[dict]
    store: Store
    semaphore: asyncio.Semaphore
    wake: asyncio.Event = field(default_factory=asyncio.Event)  # something changed: look again
    active: set[str] = field(default_factory=set)  # agents inside a model/command loop now
    locks: dict[str, asyncio.Lock] = field(
        default_factory=dict
    )  # one conversation is never run twice at once
    mail: dict[str, asyncio.Event] = field(
        default_factory=dict
    )  # set when a message for that agent arrives
    search_port: int = config.SEARXNG_PORT  # the search gate's, once the run is going
    # per agent, its last call that was answered: when it started (agent._clock), the
    # prompt it sent, and how many content blocks that prompt had (agent._cached). A
    # compaction whose summary was cut read that prompt again, so it moves the start. Kept in
    # memory only: a run that resumes reserves its first calls in full.
    last_call: dict[str, tuple[float, int, int]] = field(default_factory=dict)
    # agents given an assignment by this process: the first one of a resumed run says again
    # when the agent is compacted (agent._loop)
    started: set[str] = field(default_factory=set)
    # the compactions of agents that went idle, in flight (leaving.py)
    leaving: set[asyncio.Task] = field(default_factory=set)

    def send(self, to: str, sender: str, body: str, quiet: bool = False) -> None:
        """Put a message in an agent's inbox. `quiet` waits for its next turn instead of waking it."""
        self.db.send(to, sender, body, quiet)
        if not quiet:
            self.mail.setdefault(to, asyncio.Event()).set()
            self.wake.set()

    def call_settings(self, agent: str) -> tuple[str, str, bool]:
        """(model, effort, keep the cache for an hour) for an agent's calls.

        A reviewer runs on the model of whoever's work it checks: a task's reviewer on
        that task's model, the final reviewer on the lead's. A task runs on the workers'
        model unless the plan gave it one of its own. The planner makes a few calls in a
        row and is gone, so a five-minute cache is enough for it.
        """
        cfg = self.cfg
        if agent == "planner":
            return cfg.plan_model, cfg.plan_effort, False
        if agent == "lead" or agent.startswith("final."):
            return cfg.lead_model, cfg.effort, True
        return self.task_model(agent), cfg.effort, True

    def max_tokens(self, agent: str) -> int:
        """The longest reply one of an agent's calls may give, thinking included. The planner's
        whole plan is one reply, so it has a limit of its own."""
        return self.cfg.plan_max_tokens if agent == "planner" else self.cfg.max_tokens

    def settle(self, agent: str, res: llm.Reservation, resp: llm.LLMResponse) -> None:
        """Count what a call cost, in the budget and in the `usage` table."""
        before = self.budget.percent
        self.budget.settle(res, resp.usage.cost)
        if config.notice_mark(before, self.budget.percent):
            self.wake.set()  # a budget mark was passed: those who are told hear it now
        self.db.record_usage(agent, resp)

    def unanswered(
        self,
        agent: str,
        res: llm.Reservation,
        e: BaseException,
        prices: config.Prices,
        ceiling: int,
    ) -> dict:
        """Settle a call that ended without a response; returns what was counted for it.

        A call the API accepted was billed (`llm.Unfinished`): what is known of its cost is
        counted, and written to `usage` so that a resumed run counts it too. A prompt that
        was only estimated is capped at its `ceiling`, so that the estimate alone never
        prices it over a line the reservation did not. One the API never accepted cost
        nothing, and its reservation is released.
        """
        if not isinstance(e, llm.Unfinished):
            self.budget.release(res)
            return {}
        usage = e.usage
        if not e.reported:
            usage = llm.estimated_usage(min(usage.input_tokens, ceiling), prices)
        why = "cancelled" if isinstance(e, asyncio.CancelledError) else "error"
        self.settle(agent, res, llm.LLMResponse([], why, usage, e.raw_usage))
        return {"counted": usage.cost, "usage": "reported" if e.reported else "estimated"}

    def summary_tokens(self, agent: str) -> int:
        """The room a compaction asks for: a full reply, or what the agent's model needs to
        write its summary whole (`Prices.summary_tokens`) where that is more."""
        needs = config.prices(self.call_settings(agent)[0]).summary_tokens
        return max(self.max_tokens(agent), needs)

    @property
    def spare(self) -> float:
        """What a compaction's room beyond a full reply may take of what is left before the hard
        stop: all but one call for each agent that can work beside it, so that room nobody may
        need never stops the run, nor leaves the next small call to stop it."""
        beside = config.worst_call(self.cfg.worker_model, self.cfg.max_tokens)
        return self.budget.hard_stop_left - self.cfg.concurrency * beside

    def memory_limits(self, agent: str) -> tuple[int, int]:
        """(compact at, refuse above): the estimated size of an agent's conversation at which it
        is compacted while it works, and above which nothing more is sent, a compaction included.

        An agent with a long memory (`long_memory`) is compacted at `compaction_trigger_flat`
        and refused only where a request would no longer fit its model's context window: room
        is kept for a full reply and a tenth of the window for what the estimate missed and
        what a compaction request adds. Any other keeps `compaction_trigger` and
        `refuse_above`. As it goes idle, an agent with a long memory may be compacted
        sooner (`leaving.owed`)."""
        cfg = self.cfg
        if not self.long_memory(agent):
            return cfg.compaction_trigger, cfg.refuse_above
        window = config.prices(self.call_settings(agent)[0]).context_window
        return cfg.compaction_trigger_flat, window - self.max_tokens(agent) - window // 10

    def long_memory(self, agent: str) -> bool:
        """Whether an agent's conversation is compacted at `compaction_trigger_flat`: its
        model's price does not step up for a long prompt (Haiku's does), and its calls count
        on the hour-long cache, so a long conversation costs little to carry (the planner's
        five-minute cache is never counted on: each of its calls is paid as if written anew)."""
        model, _, long_cache = self.call_settings(agent)
        return long_cache and config.prices(model).long_multiplier == 1

    def task_model(self, agent: str) -> str:
        """The model of a task's worker or reviewer, by the agent's name or the task's id."""
        row = self.db.find_agent(agent)
        task = self.db.find_task(row["task"] if row is not None and row["task"] else agent)
        return (task["model"] if task is not None else None) or self.cfg.worker_model


def open_run(cfg: config.RunConfig, client: llm.LLM, task: str | None = None) -> Run:
    """Open or create a run. The config is stored at creation and reused on resume."""
    from . import channels, prompts

    for name in FOLDERS:
        (cfg.run_dir / name).mkdir(parents=True, exist_ok=True)
    db = DB(cfg.run_dir / "run.db")
    stored = db.get_meta("config")
    if stored is None:
        if task is None:
            raise SystemExit(f"no run {cfg.run_id}")
        if problems := cfg.problems():
            db.conn.close()
            delete_run(cfg)
            raise SystemExit("This run can't start:\n" + "\n".join(f"- {p}" for p in problems))
        with db.transaction():  # all or nothing: a run killed here has no config, so is new
            db.set_meta("config", cfg.to_dict())
            db.set_meta("task", task)
            db.set_meta("status", "new")
    else:
        cfg = config.RunConfig.from_dict(stored)
    stored_task = db.get_meta("task")
    if stored_task is None:  # created before the three were written together, and killed between
        db.conn.close()
        raise SystemExit(
            f"run {cfg.run_id} was stopped while it was being created, before its task was saved, "
            f"so nothing of it ran. Delete {cfg.run_dir} and start it again with `swarm run`."
        )
    write_task(cfg.run_dir, stored_task)
    run = Run(
        cfg=cfg,
        db=db,
        budget=llm.Budget(db, cfg),
        llm=client,
        system=llm.system_blocks(prompts.system_prompt(cfg)),
        store=Store(cfg.run_dir / "store", Path(cfg.data_dir) if cfg.data_dir else None),
        semaphore=asyncio.Semaphore(cfg.concurrency),
    )
    channels.sync(run)
    return run


def write_task(run_dir: Path, task: str) -> None:
    """The user's task as a file, which every agent's sandbox has read-only, so that an agent
    can read it again after any number of compactions. Written each time the run opens, from
    the database, so a run saved before the file existed has it once it resumes."""
    path, text = run_dir / config.TASK_FILE, task + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def work_dir(run: Run, agent: str) -> Path:
    path = run.cfg.run_dir / "work" / agent
    path.mkdir(parents=True, exist_ok=True)
    return path


def delete_run(cfg: config.RunConfig) -> None:
    shutil.rmtree(cfg.run_dir, ignore_errors=True)
