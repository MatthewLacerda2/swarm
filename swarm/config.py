"""Paths, prices and run values.

Everything an agent may learn about its limits lives in RunConfig and is rendered
into the system prompt, so every number an agent reads is the number the code enforces.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import asdict, dataclass, fields
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
AGENT_BIN = PROJECT / "agent_bin"
PROMPTS = Path(__file__).resolve().parent / "prompts"

# Machine-specific settings (gitignored): see config.local.example.toml.
_LOCAL_FILE = Path(__file__).resolve().parent / "config.local.toml"
LOCAL: dict = tomllib.loads(_LOCAL_FILE.read_text()) if _LOCAL_FILE.exists() else {}

_DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
RUNS_ROOT = Path(
    os.environ.get("SWARM_RUNS", LOCAL.get("runs_root", str(_DATA_HOME / "swarm" / "runs")))
)

API_KEY_FILE = Path(
    LOCAL.get("api_key_file", str(Path.home() / ".config" / "swarm" / "anthropic.key"))
)

UV_BINARY = Path.home() / ".local" / "bin" / "uv"

# The user's task, word for word: a file at the top of a run's folder (run.write_task), read-only
# at /task/task.md in every agent's sandbox (sandbox.agent_spec).
TASK_FILE = "task.md"

# SearXNG's port on the host. Inside a sandbox the same port leads to the run's search gate
# (searches.py), which counts each search and passes it on to SearXNG.
SEARXNG_PORT = 8888


@dataclass(frozen=True)
class Prices:
    """US$ per million tokens, for prompts up to `long_prompt` tokens."""

    input: float
    cache_write_5m: float
    cache_write_1h: float
    cache_read: float
    output: float
    long_prompt: int = 100_000  # above this the whole request costs `long_multiplier` times more
    long_multiplier: int = 5
    # The most input tokens one request may hold. From the API documentation's models table
    # (December 2026): 1M for every model here.
    context_window: int = 1_000_000
    # The room a compaction needs for its summary, where the API's documentation asks for more
    # than an agent's own reply limit may be (Run.summary_tokens). 0: that limit is enough.
    summary_tokens: int = 0


# The budget is only as good as these numbers: a model is usable once its prices are here.
# Cache writes cost 1.25x (5 minutes) and 2x (1 hour) the input price. Only Haiku 5.5
# charges more for long prompts.
MODELS = {
    "claude-haiku-5-5": Prices(
        input=0.10, cache_write_5m=0.125, cache_write_1h=0.20, cache_read=0.01, output=0.50
    ),
    "claude-sonnet-5-5": Prices(
        input=2.00,
        cache_write_5m=2.50,
        cache_write_1h=4.00,
        cache_read=0.10,
        output=10.00,
        long_multiplier=1,
    ),
    "claude-sonnet-5-6": Prices(
        input=2.00,
        cache_write_5m=2.50,
        cache_write_1h=4.00,
        cache_read=0.10,
        output=10.00,
        long_multiplier=1,
    ),
    "claude-opus-5-5": Prices(
        input=4.00,
        cache_write_5m=5.00,
        cache_write_1h=8.00,
        cache_read=0.20,
        output=20.00,
        long_multiplier=1,
    ),
    "claude-opus-5-6": Prices(
        input=4.00,
        cache_write_5m=5.00,
        cache_write_1h=8.00,
        cache_read=0.20,
        output=20.00,
        long_multiplier=1,
        summary_tokens=16_000,
    ),
    "claude-fable-5-2": Prices(
        input=8.00,
        cache_write_5m=10.00,
        cache_write_1h=16.00,
        cache_read=0.20,
        output=40.00,
        long_multiplier=1,
    ),
}


# Weakest to strongest. An agent only hands work to a model equal to or below its own.
RANK = (
    "claude-haiku-5-5",
    "claude-sonnet-5-5",
    "claude-sonnet-5-6",
    "claude-opus-5-5",
    "claude-opus-5-6",
    "claude-fable-5-2",
)
# A short name means the newest priced model of its family; an older one goes by its full id.
ALIASES = {
    "haiku": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-6",
    "opus": "claude-opus-5-6",
    "fable": "claude-fable-5-2",
    "none": "",
}


def prices(model: str) -> Prices:
    if model not in MODELS:
        raise SystemExit(f"no prices for model {model!r}: add them to MODELS in swarm/config.py")
    return MODELS[model]


def resolve_model(name: str) -> str:
    """`opus` -> `claude-opus-5-6`; a full id is kept."""
    return ALIASES.get(name.strip().lower(), name.strip())


def short(model: str) -> str:
    """`claude-opus-5-6` -> `opus`; a model without a short name is kept."""
    return next((alias for alias, full in ALIASES.items() if full == model), model)


def worst_call(model: str, max_tokens: int, prompt_tokens: int = 8_000) -> float:
    """Upper bound for one early call: the whole prompt written to the 1-hour cache, full output, +20%."""
    p = prices(model)
    return (prompt_tokens * p.cache_write_1h + max_tokens * p.output) / 1_000_000 * 1.2


DATA_README_CHARS = 8_000  # how much of the data folder's README.md goes in the system prompt
MESSAGE_CHARS = 4_000  # the longest message one agent can send another, or the store sends for it

# % of a limit (the run's budget, an agent's calls) at which whoever is spending it is told:
# at 80%, then every 5%, then every 1% from 95%.
NOTICES = (80, 85, 90, 95, 96, 97, 98, 99, 100)


def notice_mark(before: float, now: float) -> int | None:
    """The highest notice mark passed on the way from `before` to `now` percent, if any."""
    return max((t for t in NOTICES if before < t <= now), default=None)


@dataclass
class RunConfig:
    run_id: str
    # Who runs on what. The user picks these before the run, by how much the task matters
    # and how hard it is: the planner drafts the plan ("" = the lead plans), the lead
    # owns it and writes the deliverable, workers and their reviewers do the tasks.
    # No one hands work to a stronger model than its own: worker <= lead <= planner.
    # `worker_model` is what a task runs on unless the plan gives that task a `model` of its own,
    # which can be at most its owner's (the lead's for a top-level task, the parent task's for a piece).
    plan_model: str = "claude-opus-5-6"
    lead_model: str = "claude-haiku-5-5"
    worker_model: str = "claude-haiku-5-5"
    plan_effort: str = "high"
    effort: str = "high"  # the lead's, the workers' and the reviewers'
    # The planner's own limits. Its money is what stops it; the calls only catch a loop. A run given a
    # planner that ends without an accepted plan stops there (orchestrator._planner_job). Its replies
    # are longer than the team's: the whole plan is one `plan` call, written after its thinking
    # (fleet-3: one reply thought for 12,000 tokens and was cut, the next wrote the plan in 6,556).
    planner_budget: float = 0.80
    plan_max_calls: int = 20
    plan_max_tokens: int = 24_000
    # Budgets (US$). At run_budget the wind-down starts: no new task starts and the lead
    # is asked to deliver. At run_budget x hard_stop_ratio the run stops.
    run_budget: float = 2.0
    hard_stop_ratio: float = 1.2
    lead_budget: float = 0.60
    agent_budget: float = 0.40  # any one worker or reviewer
    task_budget: float = 1.00  # a top-level task with its reviewers and its whole sub-team
    # The plan
    max_tasks: int = 40  # in the whole run, sub-tasks included
    max_depth: int = 2  # 1 = only the lead splits work; 2 = a worker may split its task once
    max_subtasks: int = 6  # pieces one worker may split its task into
    max_parallel: int = 4  # tasks worked on at once
    max_attempts: int = 3  # reviews that send a task's work back before the task fails
    max_final_reviews: int = (
        3  # the first is a full review; the next ones check its findings were fixed
    )
    summary_chars: int = 4_000  # a report's summary: what the lead carries in its context
    # Channels
    post_chars: int = 1_000  # one post
    max_channels: int = 12  # in the whole run
    # Calls
    concurrency: int = 8
    max_tokens: int = 12_000
    # A reply shortened to fit what is left of an agent's money (agent._reply_limit) is made only
    # down to this share of the agent's reply limit: shorter, it is mostly thinking cut off and
    # paid for nothing, so the call is refused for the money instead.
    shortest_reply: float = 0.25
    output_chars: int = 4_000
    max_calls: int = 150  # model calls one agent may make on one assignment
    max_searches: int = 100  # web searches in the whole run, everyone's together; 0 = no limit
    # Context, in estimated tokens (Run.memory_limits). An agent whose model's price steps up
    # above `Prices.long_prompt` (Haiku), or whose cache is never counted on (the planner's),
    # is compacted at `compaction_trigger` and refused above `refuse_above`. Any other is
    # compacted at `compaction_trigger_flat`: a compaction costs little and carrying a long
    # conversation costs every call (on Sonnet a call re-reads 200k tokens for about US$ 0.02
    # from the cache); and also, past `compaction_trigger`, as it goes idle (leaving.owed):
    # every agent but the lead always, the lead when its money left, or the run's before
    # the hard stop, would not pay for the first call after a long wait.
    # Its refusal point follows from its context window.
    compaction_trigger: int = 85_000
    refuse_above: int = 99_000
    compaction_trigger_flat: int = 200_000
    # Sandbox
    command_timeout: int = 300
    sandbox_memory_gb: int = 3
    sandbox_cpus: int = 2
    sandbox_tasks: int = 512
    block_lan: bool = True  # agents can't reach the local network (nftables filter)
    data_dir: str = ""  # a folder of yours every agent can read at /task/data (big downloads, once)
    # Store
    import_max_mb: int = 2_000
    # The copies of what was read, kept with the records (copies.py): one copy, and the run's in all
    copy_max_mb: int = 10
    copies_max_mb: int = 500

    @property
    def hard_stop(self) -> float:
        return round(self.run_budget * self.hard_stop_ratio, 2)

    @classmethod
    def from_dict(cls, data: dict) -> RunConfig:
        """A stored config, including one written by an older version."""
        data = dict(data)
        if "model" in data:  # one model for the whole team
            data.setdefault("worker_model", data["model"])
            data.setdefault("lead_model", data["model"])
        data.setdefault("max_searches", 0)  # a run from before searches had a limit keeps none
        # a run from before the planner had replies of its own keeps the team's
        data.setdefault("plan_max_tokens", data.get("max_tokens", cls.max_tokens))
        # a run from before the limits followed the model compacts every model where it did
        data.setdefault(
            "compaction_trigger_flat", data.get("compaction_trigger", cls.compaction_trigger)
        )
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

    def planner_fits(self) -> bool:
        """A planner is set, is not the lead's own model, and one of its calls at worst fits the budget."""
        if not self.plan_model or self.plan_model == self.lead_model:
            return False
        worst = worst_call(self.plan_model, self.plan_max_tokens)
        return worst <= self.run_budget / 3 and worst <= self.planner_budget

    def task_models(self, owner_model: str | None = None) -> list[str]:
        """The models a task may be given by an owner on `owner_model` (the lead's, by default): priced,
        no stronger than the owner's, and cheap enough that an agent's budget covers a few of its calls."""
        top = RANK.index(owner_model or self.lead_model)
        return [
            m for m in RANK[: top + 1] if 3 * worst_call(m, self.max_tokens) <= self.agent_budget
        ]

    def scale_caps(self, ratio: float) -> None:
        """The per-agent and per-task caps grow with the run budget."""
        for name in ("lead_budget", "agent_budget", "task_budget", "planner_budget"):
            setattr(self, name, round(getattr(self, name) * ratio, 2))

    def problems(self) -> list[str]:
        """What must be fixed before this run can start."""
        out = []
        roles = {"planner": self.plan_model, "lead": self.lead_model, "worker": self.worker_model}
        for role, model in roles.items():
            if model and model not in MODELS:
                out.append(
                    f"the {role}'s model {model!r} has no prices in swarm/config.py; priced models: "
                    f"{', '.join(RANK)} (or haiku, sonnet, opus, fable)"
                )
        if out:
            return out
        rank = RANK.index
        if rank(self.worker_model) > rank(self.lead_model):
            out.append(
                f"a {self.lead_model} lead can't hand work to {self.worker_model} workers: no one hands work "
                "to a stronger model than its own. Raise the lead or lower the workers."
            )
        if self.plan_model and rank(self.lead_model) > rank(self.plan_model):
            out.append(
                f"a {self.plan_model} planner can't hand its plan to a {self.lead_model} lead: no one hands "
                "work to a stronger model than its own. Raise the planner, lower the lead, or run without a "
                "planner (--planner none)."
            )
        for role, model, cap, name in (
            ("lead", self.lead_model, self.lead_budget, "lead_budget"),
            ("worker", self.worker_model, self.agent_budget, "agent_budget"),
        ):
            need = 3 * worst_call(model, self.max_tokens)
            if cap < need:
                out.append(
                    f"{name} is US$ {cap:.2f}, too little for a {model} {role}: one of its calls can cost up "
                    f"to US$ {need / 3:.2f}. Set {name} to at least US$ {need:.2f} (--set {name}=...), or "
                    "raise --budget, which the caps grow with."
                )
        if not 0 < self.shortest_reply <= 1:
            out.append(
                f"shortest_reply is {self.shortest_reply}: it is the share of an agent's reply limit a reply "
                "may be shortened to near the end of its money, more than 0 and at most 1. Leave it at 0.25, "
                "its default, or set another (--set shortest_reply=...)."
            )
        if self.data_dir and not Path(self.data_dir).is_dir():
            out.append(f"data_dir {self.data_dir!r} is not a folder")
        return out

    @property
    def run_dir(self) -> Path:
        return RUNS_ROOT / self.run_id

    def to_dict(self) -> dict:
        return asdict(self)


def read_api_key() -> str:
    if API_KEY_FILE.exists():
        key = API_KEY_FILE.read_text().strip()
        if key:
            return key
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key:
        return key
    raise SystemExit(
        f"No API key: put only the key in {API_KEY_FILE} and chmod 600 it, or set ANTHROPIC_API_KEY."
    )
