"""A scripted fake model, so whole runs can be tested without the API."""

from __future__ import annotations

import itertools
import json
import re
import shlex

import pytest

from swarm import config, llm
from swarm import run as runmod

_ids = itertools.count()
PRICES = config.MODELS["claude-haiku-5-5"]


# A step whose reply reaches the token limit while thinking, with nothing done.
CUT = "<cut at max_tokens>"


def call(name: str, **inp) -> dict:
    return {"type": "tool_use", "id": f"toolu_{next(_ids):06d}", "name": name, "input": inp}


def bash(cmd: str) -> dict:
    return call("bash", command=cmd)


def texts_of(message: dict) -> str:
    out = []
    for b in message["content"]:
        if b.get("type") == "text":
            out.append(b["text"])
        elif b.get("type") == "tool_result":
            out.append(str(b.get("content")))
    return "\n".join(out)


class FakeLLM:
    """scripts: agent -> a list of steps, or a function(messages) -> step.

    A step is a list of content blocks (tool calls) or a string (the agent ends its
    turn saying it), or an exception, raised as the call's failure (`broken`), or `CUT`
    (a reply that reached `max_tokens` while thinking). `max_tokens` keeps the limit each
    agent's last call was given. An agent
    past the end of its list ends its turn. A reviewer without a script passes the work.
    `prompt` sets the size of the prompt a call reports, per agent; `compact_prompt`
    that of a compaction; `compact_fails` holds exceptions the next compactions raise, and
    a summary longer than `summary_tokens` allows is cut (`compact_limits`: each one's limit).
    """

    def __init__(self, scripts: dict, output_tokens: int = 200):
        self.scripts = scripts
        self.output_tokens = output_tokens
        self.calls: list[str] = []
        self.seen: dict[str, list[str]] = {}
        self.compactions = 0
        self.big: set[str] = set()
        self.models: dict[str, str | None] = {}
        self.settings: dict[str, tuple] = {}
        self.max_tokens: dict[str, int] = {}
        self.bad: list[str] = []  # malformed script steps, failed on by make_run
        self.prompt: dict[str, int] = {}
        self.compact_prompt = 91_000
        self.compact_fails: list[BaseException] = []
        self.summary_tokens = 800
        self.compact_limits: list[int] = []

    @staticmethod
    def who(messages: list[dict]) -> str:
        for m in messages:
            if m["role"] == "user":
                if mm := re.search(r"You are `([^`]+)`", texts_of(m)):
                    return mm.group(1)
        raise AssertionError("an agent was called without being told who it is")

    async def sample(self, system, messages, max_tokens, model, effort=None, long_cache=True):
        agent = self.who(messages)
        self.calls.append(agent)
        self.models[agent] = model
        self.settings[agent] = (effort, long_cache)
        self.max_tokens[agent] = max_tokens
        self.seen.setdefault(agent, []).append(texts_of(messages[-1]))
        script = self.scripts.get(agent)
        if script is None and ".review" in agent:
            script = [
                [
                    call(
                        "verdict",
                        result="pass",
                        findings="Opened the output and checked it against the brief.",
                    )
                ]
            ]
        n = sum(1 for m in messages if m["role"] == "assistant")
        if callable(script):
            step = script(messages)
        else:
            step = script[n] if script and n < len(script) else "Nothing more to do."
        if isinstance(step, BaseException):
            raise step
        prompt = self.prompt.get(agent, 90_000 if agent in self.big else 3000)
        usage = {
            "input_tokens": 500,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": prompt - 500,
            "output_tokens": min(self.output_tokens, max_tokens),  # never more than was allowed
        }
        thinking = {"type": "thinking", "thinking": f"{agent} thinks", "signature": "sig"}
        if step == CUT:
            content, stop = [thinking], "max_tokens"
        elif isinstance(step, list):
            content, stop = [thinking, *step], "tool_use"
        elif isinstance(step, str):
            content, stop = [thinking, {"type": "text", "text": step}], "end_turn"
        else:
            # The agent's loop takes this for an API error and stops the agent, so the test
            # would never see it: make_run fails the test on it at teardown.
            self.bad.append(
                f"{agent}'s script gave {step!r}: a step is a list of tool calls or a string"
            )
            raise AssertionError(self.bad[-1])
        return llm.LLMResponse(
            content, stop, llm.usage_from_dict(usage, config.prices(model)), usage
        )

    async def compact(self, system, messages, max_tokens, model, effort=None, long_cache=True):
        self.compactions += 1
        self.compact_limits.append(max_tokens)
        if self.compact_fails:
            raise self.compact_fails.pop(0)
        agent = self.who(messages)
        self.big.discard(agent)
        usage = {
            "input_tokens": 0,
            "output_tokens": 0,
            "iterations": [
                {
                    "type": "compaction",
                    "input_tokens": self.compact_prompt,
                    "output_tokens": min(self.summary_tokens, max_tokens),
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 0,
                }
            ],
        }
        cost = llm.usage_from_dict(usage, config.prices(model))
        if self.summary_tokens > max_tokens:  # billed, and no summary comes back
            return llm.LLMResponse([], "max_tokens", cost, usage)
        block = {
            "type": "compaction",
            "content": f"summary of what `{agent}` did",
            "signature": "s",
        }
        return llm.LLMResponse([block], "compaction", cost, usage)


def broken(prompt: int | None = 3000, output: int = 100) -> llm.CallBroke:
    """A call that broke after the API accepted it. With `prompt`, the stream had reported
    the prompt (all read from the cache) before it broke; with None, it reported nothing."""
    if prompt is None:
        usage = {"input_tokens": 1500}
        return llm.CallBroke(llm.usage_from_dict(usage, PRICES), {}, False)
    usage = {"input_tokens": 0, "cache_read_input_tokens": prompt, "output_tokens": output}
    return llm.CallBroke(llm.usage_from_dict(usage, PRICES), usage, True)


@pytest.fixture
def make_run(tmp_path, monkeypatch):
    """make_run(scripts, **config) -> (run, fake). Runs live under the test's tmp folder."""
    monkeypatch.setattr(config, "RUNS_ROOT", tmp_path / "runs")
    made = []

    def make(
        scripts: dict,
        task: str = "Find things.",
        output_tokens: int = 200,
        run_id: str = "t",
        **cfg,
    ):
        fake = FakeLLM(scripts, output_tokens)
        cfg.setdefault("plan_model", "")  # the lead plans, unless a test asks for the planner
        run = runmod.open_run(config.RunConfig(run_id=run_id, **cfg), fake, task)
        made.append((run, fake))
        return run, fake

    yield make
    for run, _ in made:
        run.db.conn.close()
    if bad := [b for _, fake in made for b in fake.bad]:
        pytest.fail("\n".join(bad))


BRIEF = (
    "Find the companies that make the thing and store each one in `companies` with its source. "
    "Only companies with a public website count."
)
VERIFY = "Open three stored records and check that each source page names the company."
COLLECTIONS: dict[str, dict] = {
    "companies": {
        "description": "Companies that make the thing",
        "key": ["name"],
        "fields": {
            "name": {"type": "string", "required": True},
            "employees": {"type": "integer", "min": 0},
            "kind": {"type": "string", "enum": ["maker", "reseller"]},
        },
    }
}


def task(tid: str, blocked_by: list[str] | None = None, **over) -> dict:
    return {
        "id": tid,
        "title": f"Task {tid}",
        "brief": BRIEF,
        "verify": VERIFY,
        "blocked_by": blocked_by or [],
    } | over


def record(name: str, **over) -> dict:
    return {
        "name": name,
        "source": "https://example.com/" + name,
        "retrieved": "2026-11-01",
        "source_type": "own",
        "self_reported": True,
        "as_of": "2026-10",
    } | over


GOAL = {
    "goal": "A list of the companies that make the thing.",
    "done_when": "Every company has a source that names it.",
}


def tool_calls(messages) -> list[dict]:
    return [
        b
        for m in messages
        if m["role"] == "assistant"
        for b in m["content"]
        if b.get("type") == "tool_use"
    ]


DELIVER = "printf 'Acme makes it.\\n' > answer.md"


def lead_script(plan_input: dict | None, deliver: str = DELIVER, react=None):
    """A lead that plans, waits, and delivers when told nothing is left. `react(text)` may answer other updates.

    With no plan_input it never plans: the plan came from the planner.
    """

    def step(messages):
        last = texts_of(messages[-1])
        said = tool_calls(messages)
        if not said and plan_input is not None:
            return [call("plan", **plan_input)]
        if react and (out := react(last)):
            return out
        answered = {b.get("tool_use_id") for b in messages[-1]["content"]}
        if (
            said
            and said[-1]["name"] == "bash"
            and said[-1]["input"]["command"] == deliver
            and said[-1]["id"] in answered
        ):
            return [call("finish", path="answer.md", summary="One maker found.")]
        if any(
            x in last for x in ("No task is running", "final reviewer did not pass", "is used up")
        ):
            return [bash(deliver)]
        return "Waiting."

    return step


PAGE = "page.html"


def at(rec: dict) -> str:
    """Where a record's value is in the page `stores` saves for it."""
    return f"<li>{rec.get('name') or rec.get('company') or json.dumps(rec, sort_keys=True)}</li>"


def stores(*records_, collection: str = "companies") -> list[dict]:
    """A step that stores records as a worker that read them at their pages does: it saves
    a page holding each (PAGE), and gives it as their `copy`. A record read in /task/data,
    or one that already names its copy, is given as it is."""
    read = [r for r in records_ if str(r.get("source", "")).startswith("http") and "copy" not in r]
    page = "<ul>" + "".join(dict.fromkeys(map(at, read))) + "</ul>"
    given = [r | {"copy": PAGE, "copy_at": at(r)} if r in read else r for r in records_]
    save = [bash(f"printf '%s' {shlex.quote(page)} > {PAGE}")] if read else []
    return [*save, call("store_write", collection=collection, records=given)]


def worker(*records_, summary="Stored the makers I found."):
    steps = []
    if records_:
        steps.append(stores(*records_))
    steps.append([call("report", summary=summary, how="Searched and read each site.")])
    return steps


def stored(run, name="companies") -> list[dict]:
    return [
        json.loads(line)
        for line in (run.cfg.run_dir / "store" / f"{name}.jsonl").read_text().splitlines()
    ]


def dump(fake, agent):  # for debugging a failing test
    return "\n=====\n".join(fake.seen.get(agent, []))
