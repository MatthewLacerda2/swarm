"""Renders what agents are told outside their assignment: the system prompt (identical
for every agent of a run, so it is read from one shared cache), who an agent is, and the
notices it gets as a limit runs out. Each role's first message is in assignments.py."""

from __future__ import annotations

from pathlib import Path

from . import config
from .derivations import SENTENCE_CHARS
from .run import Run
from .schema import UNIVERSAL

# What each conclusion of the deliverable carries, said wherever the lead is told to write it
# (the system prompt, *If you are the lead*, says what both mean).
CONCLUSIONS = (
    "each conclusion saying what was searched for against it (or why nothing could be) and its word on the "
    "scale of how sure"
)


def _call_cost(model: str, cached: int, fresh: int, output: int) -> str:
    p = config.prices(model)
    return f"{(cached * p.cache_read + fresh * p.input + output * p.output) / 1e6:.2g}"


def _data_section(cfg: config.RunConfig) -> str:
    """What the user's folder says about itself, so that nobody has to think of looking."""
    if not cfg.data_dir:
        return ""
    head = (
        "\n# The user's files\n\nThe user gave this run a folder of files, read-only at /task/data. "
        "Before you search for, download or build something, check whether it is already there."
    )
    try:
        text = (Path(cfg.data_dir) / "README.md").read_text(errors="replace").strip()
    except OSError:
        text = ""
    if not text:
        return f"{head} It has no README.md at its top: list it (`ls /task/data`) to see what it holds.\n"
    if len(text) > config.DATA_README_CHARS:
        text = (
            text[: config.DATA_README_CHARS] + "\n[cut here: the rest is in /task/data/README.md]"
        )
    return (
        f"{head} This is its own README.md (/task/data/README.md), written before this run. "
        f"Paths in it are relative to /task/data.\n\n<data-readme>\n{text}\n</data-readme>\n"
    )


def _searches_line(cfg: config.RunConfig) -> str:
    if not cfg.max_searches:
        return ""
    return (
        f"- The run has {cfg.max_searches} web searches in all, shared by everyone. Each `search` is one, and so "
        "is each further page of results; one the search engines did not answer is not counted. Every search shows how many are used, and `search --left` says it "
        "without searching. The lead and the workers are told when 80% are used, then at every 5%, then at "
        "every 1% from 95%. Past the limit `search` refuses. Fetching a page whose address you know is not a "
        "search and has no limit: search to find where something is, then read it there.\n"
    )


def system_prompt(cfg: config.RunConfig) -> str:
    template = (config.PROMPTS / "system.md").read_text()
    values = cfg.to_dict() | {
        "hard_stop": cfg.hard_stop,
        # a short early call and a long late one, on the workers' model
        "call_low": _call_cost(cfg.worker_model, 5_000, 1_000, 400),
        "call_high": _call_cost(cfg.worker_model, 40_000, 4_000, 2_000),
        "lan_line": "The local network is not reachable." if cfg.block_lan else "",
        "data_line": "the user's own files are in /task/data (read-only), and "
        if cfg.data_dir
        else "",
        "data_section": _data_section(cfg),
        "data_records": "- a record read from a table in /task/data names it in `source` as `data:` and the "
        "table's path there (`data:<folder>/<file>`); its `source_type` is `register`, and its `as_of` is the "
        "date the table's description gives for the data, not the day you read it;\n"
        if cfg.data_dir
        else "",
        "searches_line": _searches_line(cfg),
        "quote_chars": UNIVERSAL["quote"]["max_length"],
        "copy_at_chars": UNIVERSAL["copy_at"]["max_length"],
        "sentence_chars": SENTENCE_CHARS,
        "worker_name": config.short(cfg.worker_model),
        "lead_name": config.short(cfg.lead_model),
        "task_models": "; ".join(
            f"`{config.short(m)}` roughly US$ {_call_cost(m, 5_000, 1_000, 400)} to {_call_cost(m, 40_000, 4_000, 2_000)} a call"
            for m in cfg.task_models()
        ),
    }
    return template.format(**values)


def identity(run: Run, agent: str, role: str) -> str:
    """Who an agent is, and when its memory is compacted, which depends on its model and its
    role: said where the agent starts and again after each compaction."""
    what = {
        "planner": "the planner",
        "lead": "the lead of this team",
        "worker": "a worker",
        "reviewer": "a reviewer",
    }[role]
    return f"You are `{agent}`, {what}. {memory(run, agent, role)}"


def memory(run: Run, agent: str, role: str) -> str:
    """When an agent's conversation is compacted (`Run.memory_limits`, and
    `agent._compacts_on_leaving` for when it stops working), from `RunConfig` and its model
    and role alone. Said again when a run resumes, which may have changed it."""
    cfg = run.cfg
    compact_at = run.memory_limits(agent)[0]
    said = f"Your conversation is compacted at about {compact_at:,} tokens"
    if run.long_memory(agent) and compact_at > cfg.compaction_trigger:
        leave = LEAVING.get(role, "end your turn")
        said += f", and also when you {leave} with more than {cfg.compaction_trigger:,}"
        if not run.under_task(agent):
            said += (
                " and what is left of your budget, or of the run's before it stops, would not pay "
                "to read it all again at full price, as the first call after a long wait does"
            )
    return said + " (Limits says what that means)."


# What an agent does as it stops working that is followed by a compaction past
# `compaction_trigger` (agent._compact_on_leaving, called from the loop and the jobs).
LEAVING = {
    "worker": "end your turn or call `report`",
    "reviewer": "end your turn or give a `fail` verdict",
}


def compacted_note(run: Run, agent: str, role: str) -> str:
    return (
        f"[Your conversation was compacted into the summary above to save memory. {identity(run, agent, role)} "
        "Anything not in the summary is gone, except what you saved in files and in the store. The user's task, "
        f"word for word, is still in /task/{config.TASK_FILE}. Continue.]"
    )


HAND_IN = {  # per role: the tool that hands in, and where what is missing goes
    "worker": "call `report` with what you have, and put the rest under `not_done`",
    "reviewer": "call `verdict` on what you have checked, and say in `findings` what you could not check",
    "planner": "call `plan` with the plan as it is",
    "lead": "end your turn if you are waiting for tasks, or write the deliverable and call `finish`",
}


def calls_notice(role: str, used: int, limit: int, mark: int) -> str:
    """Told to an agent as its calls for the assignment run down. At `limit` it is stopped."""
    left = limit - used
    calls = "1 call" if left == 1 else f"{left} calls"
    what = (
        "the run fails"
        if role == "lead"
        else "you are stopped and work that was not handed in is lost"
    )
    if mark >= 95:
        return f"{calls} left of {limit}. Hand in now: {HAND_IN[role]}."
    if mark > 80:
        return f"{used} of your {limit} calls are used, {calls} left. Hand in before they run out."
    return (
        f"You have used {used} of the {limit} model calls you have for this "
        f"{'turn' if role == 'lead' else 'assignment'}. At {limit}, {what}. Spend the {calls} left on "
        f"the part that is worth most and can still be finished, then {HAND_IN[role]}."
    )


def _budget(run: Run) -> str:
    cfg = run.cfg
    return f"US$ {run.budget.spent:.2f} of the run's budget of US$ {cfg.run_budget:.2f}"


# To a task's reviewer, above the keys where the task's records agree with another source's.
AGREEING = (
    "# Values read at more than one source\n\nThe store keeps one record per source, and these records of the "
    "task share key and value with a record read at another source. Whether those sources are independent is "
    "yours to judge, not the store's: five articles repeating one press release are one source, and so is a page "
    "repeating what the subject says of itself. `source_type`, `self_reported` and the pages tell. Where the work "
    "counts sources as agreeing that are not independent, say so."
)

# To a task's reviewer, when records of the task point at a copy of what was read (copies.py).
COPIES = (
    "# Copies of what was read\n\n{have} records of the task point at a copy of what its worker read at their "
    "source, kept in /task/store/copies/ and named by its SHA-256 (`_copy`), and say where in it the value is "
    "(`copy_at`). Check records against their copies: that `copy_at` holds the value, whether the value was read "
    "from the page as a reader sees it or from data hidden in it (a script, structured data, an attribute), and "
    "whether that is what the brief asks for. A copy shows what the worker saved, not that the page served it: "
    "while the page exists, fetch it too."
)
COPIES_MISSING = " {without} records of the task read at a web page have no copy: they were stored before copies were kept."

# To a task's reviewer, above the derived records the task stored, each beside its inputs.
DERIVED = (
    "# Values the task computed\n\nThese records of the task were computed from other records, not read at a "
    "source, so nothing but their inputs, method and assumptions supports them. Check each against its inputs: "
    "that the inputs are the records the method needs, that redoing the method on them gives the value, and that "
    "the assumptions are stated and hold for the cases the value is used for. An input changed or deleted after "
    "the record was written says so: the value may no longer follow from it."
)

# To a task's reviewer, above the records of the task that hold what looks like personal data.
PERSONAL = (
    "# What looks like personal data\n\nThe store recognised what looks like personal data (a CPF, an e-mail "
    "address, a Brazilian phone number) in these records of the task. It flags and never refuses: the worker was "
    "asked to keep such data only if the task needs it, and to say why when it handed in. Check each against the "
    "brief and the goal. Personal data the task does not need is something wrong in the work; where it is not "
    "clear whether the task needs it, it stays. A flag is a pattern that matched, not a finding: a company's own "
    "phone number or a role address such as contato@ is not a person's, and any 11-digit number can pass a CPF's "
    "check digits by chance."
)

WORTH_MOST = (
    "Put what is left where it is worth most: the part of your task that matters most to the goal and "
    "can still be finished, even if a smaller part is closer to done. Drop the rest and list it under "
    "`not_done`."
)


def budget_notice_lead(run: Run, mark: int) -> str:
    cfg = run.cfg
    if mark >= 100:
        return (
            f"The run's budget of US$ {cfg.run_budget:.2f} is used up. No new task will start; tasks "
            "that never started are dropped when you finish. Write the deliverable with what "
            f"exists, {CONCLUSIONS}, and call `finish`. The run stops for good at US$ {cfg.hard_stop:.2f}."
        )
    if mark > 80:
        return f"Run budget: {mark}% used ({_budget(run)})."
    return (
        f"Run budget: {mark}% used ({_budget(run)}). Put what is left where it is worth most: if not "
        "everything will fit, cancel the tasks that matter least to the goal so that the ones that "
        "matter most can finish. The workers have been told to do the same inside their tasks."
    )


def search_notice(cfg: config.RunConfig, mark: int, used: int) -> str:
    n = cfg.max_searches
    if mark >= 100:
        return (
            f"The run's {n} web searches are used up: `search` refuses from now on. Work from the pages and "
            "files that exist; fetching a page whose address you know is not a search and still works. Say in "
            "what you hand in what could not be looked up."
        )
    if mark > 80:
        return f"Web searches: {mark}% used ({used} of {n} for the whole run)."
    return (
        f"Web searches: {mark}% used ({used} of {n} for the whole run, shared by everyone). Keep the rest for "
        "what can't be found another way: a page whose address you know costs no search."
    )


def budget_notice_worker(run: Run, mark: int) -> str:
    cfg = run.cfg
    if mark >= 100:
        return (
            f"The run's budget of US$ {cfg.run_budget:.2f} is used up, and the run stops for good at "
            f"US$ {cfg.hard_stop:.2f}. Hand in now: {HAND_IN['worker']}."
        )
    if mark > 80:
        return f"Run budget: {mark}% used ({_budget(run)})."
    return f"Run budget: {mark}% used ({_budget(run)}). {WORTH_MOST}"
