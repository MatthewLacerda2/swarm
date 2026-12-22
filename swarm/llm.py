"""Calls to Claude: the request, what it cost, and the budget it is paid from.

Cost: `usage_from_dict` prices a response from its usage, compaction iterations
included, at the prices in `config.MODELS`. Before a call, `Budget.reserve` holds its
worst case (`worst_case_cost`): the estimated prompt written to the 1-hour cache, but
for the part the agent's last call sent that is certainly still cached, read at the
cache-read price (agent.py's `_cached`); the full output; +20%; at the long-prompt price
whenever the prompt could be over that line (its ceiling, agent.py: the estimate, with a
token for every byte it guessed at and a margin for what the API adds).
The worst case must fit what is left of the agent's own budget and of its task's: a call
that would not is made with a shorter reply that fits (`fitting_reply`, agent.py's
`_reply_limit`), or refused when that reply would be too short to do anything.
`Budget.settle` then books what the call really cost; a call that ended without its
response books what is known of it (`Unfinished`), and one the API never accepted books
nothing. So a call costs more than was reserved for it only when its prompt is well over
its estimate and mostly written to the cache, or when the cache missed what it was sure
to hold (an entry the API dropped early, or one that expired while the SDK retried the
request for longer than the margin left), never because the estimate fell under a price
line. Either is settled at its real cost, which the agent's next reservation sees.

Context: the agent's loop (agent.py) estimates the next prompt after every call (last
prompt + output + new tool results). At the size `Run.memory_limits` gives for the
agent it sends an on-demand compaction request (`compact`, beta compact-2026-09-04)
before sampling again. Above the agent's refusal point nothing is
sent, a compaction request included, and the agent is stopped. The estimate is what is
compared, never the real prompt (about 3 characters a token, `estimate_tokens`). For a
model with a long-prompt multiplier the defaults set the refusal point (`refuse_above`)
1k under `Prices.long_prompt`, above which the whole request is billed at that multiple,
so a prompt larger than its estimate can still cross it: its reservation is priced at
that multiple whenever its ceiling is over the line.

Caching: tools + system are identical for every agent of a run, whatever its role,
with an explicit breakpoint at the end of the system; top-level automatic caching
covers each agent's growing history. Both are kept for an hour, or five minutes for
the planner (`Run.call_settings`).

Thinking: the API ties each thinking block to the system prompt, the tools and the messages
before it. A conversation is append-only, but the system prompt is rendered again when a run
opens, so a resume that changed what it says (`--budget`, `--set`, the data folder's
README.md, a newer swarm) leaves the saved blocks tied to the old one. Sonnet 5.6 and Opus 5.6
always refuse such a request (400), the other models may. A refusal is raised as `Mismatched`,
and from then on the client sends that conversation, and no other, with `drop_block`: the API
leaves out the blocks that no longer match, and the conversation goes on without that thinking.
What is left out misses the cache, so whoever made the call reserves it anew (agent.py's
`_resent`).
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NotRequired, Protocol, TypedDict, Unpack

from . import config
from .tools import TOOLS

if TYPE_CHECKING:
    from anthropic.types.beta import BetaMessage

    from .db import DB

BETAS = ["compact-2026-09-04"]
DROP_BETA = "thinking-binding-controls-2026-08-01"
# What the API's 400 says when a thinking block no longer matches what came before it. The
# error has no code of its own; its documentation says to match these words and no others.
MISMATCH = "The block is bound to a different conversation"
CACHE_1H = {"type": "ephemeral", "ttl": "1h"}
CACHE_5M = {"type": "ephemeral"}


# --- cost ------------------------------------------------------------------------------


@dataclass
class CallUsage:
    input_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0
    prompt_tokens: int = 0  # size of the context the model saw (last message iteration)
    compaction: bool = False
    cost: float = 0.0


def _iteration_cost(p: config.Prices, inp: int, cw5: int, cw1: int, cr: int, out: int) -> float:
    prompt = inp + cw5 + cw1 + cr
    mult = p.long_multiplier if prompt > p.long_prompt else 1
    return (
        mult
        * (
            inp * p.input
            + cw5 * p.cache_write_5m
            + cw1 * p.cache_write_1h
            + cr * p.cache_read
            + out * p.output
        )
        / 1_000_000
    )


def _cache_split(u: dict) -> tuple[int, int]:
    """(5-minute writes, 1-hour writes)."""
    total = u.get("cache_creation_input_tokens") or 0
    cc = u.get("cache_creation") or {}
    if cc:
        return cc.get("ephemeral_5m_input_tokens", 0) or 0, cc.get(
            "ephemeral_1h_input_tokens", 0
        ) or 0
    return 0, total  # no breakdown: price it all as 1-hour writes, the dearer


def usage_from_dict(u: dict, prices: config.Prices) -> CallUsage:
    """Cost of one response. Compaction iterations are not in the top-level fields."""
    out = CallUsage()
    iterations = u.get("iterations") or []
    message_its = [it for it in iterations if it.get("type") == "message"]
    compaction_its = [it for it in iterations if it.get("type") == "compaction"]
    sampled = message_its or ([u] if not compaction_its else [])
    for it in sampled + compaction_its:
        cw5, cw1 = _cache_split(it)
        inp = it.get("input_tokens", 0) or 0
        cr = it.get("cache_read_input_tokens", 0) or 0
        o = it.get("output_tokens", 0) or 0
        out.cost += _iteration_cost(prices, inp, cw5, cw1, cr, o)
        out.input_tokens += inp
        out.cache_write_tokens += cw5 + cw1
        out.cache_read_tokens += cr
        out.output_tokens += o
    if compaction_its:
        out.compaction = True
    if sampled:
        last = sampled[-1]
        out.prompt_tokens = (
            (last.get("input_tokens") or 0)
            + (last.get("cache_creation_input_tokens") or 0)
            + (last.get("cache_read_input_tokens") or 0)
        )
    return out


def worst_case_cost(
    prices: config.Prices, prompt_tokens: int, max_tokens: int, ceiling: int, cached: int = 0
) -> float:
    """Upper bound for one call: the estimated prompt written to the 1-hour cache, except
    the `cached` tokens of it certainly read from the cache (agent.py's `_cached`), the
    full output, +20%.

    The long-prompt price applies when the prompt could be over `prices.long_prompt`:
    as estimated, or at its `ceiling`, the most it can really be. Above the line the
    whole call, what is read from the cache included, costs `long_multiplier` times
    more, so an estimate that falls just under it must not decide the price.
    """
    long = max(prompt_tokens, ceiling) > prices.long_prompt
    mult = prices.long_multiplier if long else 1
    cached = min(cached, prompt_tokens)
    prompt = (prompt_tokens - cached) * prices.cache_write_1h + cached * prices.cache_read
    return mult * (prompt + max_tokens * prices.output) / 1e6 * 1.2


def fitting_reply(
    prices: config.Prices,
    prompt_tokens: int,
    max_tokens: int,
    ceiling: int,
    room: float,
    cached: int = 0,
) -> int:
    """The longest reply, up to `max_tokens`, whose call costs at most `room` at worst
    (`worst_case_cost`); 0 when not even the prompt fits."""
    base = worst_case_cost(prices, prompt_tokens, 0, ceiling, cached)
    per_token = worst_case_cost(prices, prompt_tokens, 1, ceiling, cached) - base
    if room < base:
        return 0
    n = min(max_tokens, math.floor((room - base) / per_token))
    while n > 0 and worst_case_cost(prices, prompt_tokens, n, ceiling, cached) > room:
        n -= 1  # the division's rounding, never more than a token or two
    return n


# --- the budget ------------------------------------------------------------------------


@dataclass
class Reservation:
    amount: float
    agent: str


class Budget:
    """Run budget (the wind-down starts there), hard stop, per-agent and per-task budgets.

    Every call reserves its worst case first (`worst_case_cost`), and is refused unless
    that fits what is left of the run before its hard stop (what every call in flight has
    reserved counted), of the agent's own budget and of its task's (what is settled). So
    parallel agents can't push spending past the hard stop, nor one agent's last call past
    its own budget, unless a prompt is well over its estimate and mostly written to the
    cache; a long-prompt price is always reserved for a prompt that could cross its line.
    A task's budget counts only what is settled: the calls in flight of its sub-team can
    pass it together by their worst cases, which the hard stop still bounds. Holding them
    against it instead would refuse a piece for its siblings' worst cases, which are many
    times what they cost, and that refusal fails the task. Nothing here awaits, so no
    lock is needed.
    """

    def __init__(self, db: DB, cfg: config.RunConfig) -> None:
        self.db = db
        self.cfg = cfg
        self.hard_stop = cfg.hard_stop
        self.spent = db.total_spent()
        self.reserved = 0.0
        self.agent_spent: dict[str, float] = {r["id"]: r["spent"] for r in db.agents()}
        self.hard_stopped = False

    @property
    def percent(self) -> float:
        return 100 * self.spent / self.cfg.run_budget

    @property
    def winding_down(self) -> bool:
        return self.spent >= self.cfg.run_budget

    def agent_limit(self, agent: str) -> float:
        return {"lead": self.cfg.lead_budget, "planner": self.cfg.planner_budget}.get(
            agent, self.cfg.agent_budget
        )

    def agent_left(self, agent: str) -> float:
        return self.agent_limit(agent) - self.agent_spent.get(agent, 0.0)

    def tree_left(self, agent: str) -> float:
        """What is left of the budget of the top-level task this agent works under.

        A sub-team spends its parent task's money: splitting a task buys parallel
        work and fresh memories, never more budget.
        """
        row = self.db.find_agent(agent)
        if row is None or not row["task"]:
            return math.inf
        return self.cfg.task_budget - self.db.tree_spent(row["task"].split(".")[0])

    def room(self, agent: str) -> float:
        """The most this agent's next call may cost: what is left of its own budget and of
        its task's."""
        return min(self.agent_left(agent), self.tree_left(agent))

    def reserve(self, agent: str, amount: float, optional: bool = False) -> Reservation | str:
        """A reservation, or the reason the call can't be made: its worst case does not fit.
        An `optional` call (a compaction as an agent stops working) that would pass the hard
        stop is refused without stopping the run: it is left out, and the run goes on."""
        if self.hard_stopped:
            return "hard_stop"
        if amount > self.agent_left(agent):
            return "agent_budget"
        if amount > self.tree_left(agent):
            return "task_budget"
        if optional and amount > self.hard_stop_left:
            return "hard_stop"
        if self.spent + self.reserved + amount > self.hard_stop:
            self.hard_stopped = True
            self.db.event(agent, "hard_stop", {"spent": self.spent, "reserved": self.reserved})
            return "hard_stop"
        self.reserved += amount
        return Reservation(amount, agent)

    @property
    def hard_stop_left(self) -> float:
        """What the calls not yet reserved may spend before the run stops."""
        return self.hard_stop - self.spent - self.reserved

    def settle(self, res: Reservation, actual: float) -> None:
        self.reserved -= res.amount
        self.spent += actual
        self.agent_spent[res.agent] = self.agent_spent.get(res.agent, 0.0) + actual
        self.db.execute(
            "UPDATE agents SET spent = spent + ?, calls = calls + 1 WHERE id = ?",
            (actual, res.agent),
        )

    def release(self, res: Reservation) -> None:
        self.reserved -= res.amount

    def crossed(self) -> int | None:
        """The highest notice mark passed since the last call, if any; remembered in the database."""
        done = set(self.db.get_meta("notices_sent", []))
        new = [t for t in config.NOTICES if self.percent >= t and t not in done]
        if new:
            self.db.set_meta("notices_sent", sorted(done | set(new)))
        return max(new, default=None)


# --- the model call ----------------------------------------------------------------------


@dataclass
class LLMResponse:
    content: list[dict]
    stop_reason: str | None
    usage: CallUsage
    raw_usage: dict = field(default_factory=dict)
    latency: float = 0.0


class Unfinished(BaseException):
    """A call the API accepted that ended without its response, and what it cost.

    The API bills a call it accepted: the prompt, and what it sampled before the end.
    `usage` is what is known of that. `reported` says where it comes from: the usage the
    stream reported when the message started (the prompt exactly), with the output so
    far estimated from the content received (thinking arrives as a summary, so the
    output can be more); or, when the stream broke before reporting anything, the
    request as sent, estimated and priced as uncached input (`estimated_usage`). That
    estimate can be over the real prompt, so whoever knows the prompt's ceiling caps it
    there (agent.py): on its own it could cross a price line the real prompt did not.

    A request that never reached the API, or that the API answered with an error status,
    was never processed and costs nothing: it raises the SDK's own error, not this.
    Only its two kinds are raised, so a failure is still an `Exception` and a
    cancellation still a cancellation.
    """

    def __init__(self, usage: CallUsage, raw_usage: dict, reported: bool) -> None:
        super().__init__(f"the call ended without its response (US$ {usage.cost:.4f} counted)")
        self.usage = usage
        self.raw_usage = raw_usage
        self.reported = reported


class CallBroke(Unfinished, Exception):
    """The call failed after the API accepted it: the stream broke, or carried an error."""


class CallCancelled(Unfinished, asyncio.CancelledError):
    """The call was cancelled after the API accepted it. Still a cancellation."""


class Mismatched(Exception):
    """The API refused a conversation because its thinking no longer matches what comes before
    it. Nothing was billed. Sent again, the conversation goes without that thinking."""


class _Stream(Protocol):
    """What `_unfinished_usage` reads of an SDK message stream."""

    @property
    def current_message_snapshot(self) -> BetaMessage: ...


def estimated_usage(prompt_tokens: int, prices: config.Prices) -> CallUsage:
    """The cost of a prompt whose size is only estimated: priced as uncached input."""
    return usage_from_dict({"input_tokens": prompt_tokens}, prices)


def _finished(stream: _Stream) -> BetaMessage | None:
    """The stream's message if it arrived whole (it has its stop reason), else None."""
    try:
        snapshot = stream.current_message_snapshot
    except Exception:  # noqa: BLE001 - asserts until a message has started
        return None
    return snapshot if snapshot.stop_reason is not None else None


def _unfinished_usage(
    stream: _Stream, request: dict[str, Any], prices: config.Prices
) -> tuple[CallUsage, dict, bool]:
    """(usage, the raw usage reported, whether any was reported) for an unfinished call.

    Whatever fails here falls back to the request's estimate: a billed call is never
    counted as free because its cost could not be read.
    """
    try:
        snapshot = stream.current_message_snapshot  # asserts once a message has started
        raw = snapshot.usage.to_dict()
        content = [b.to_dict() for b in snapshot.content]
        received = estimate_tokens(json.dumps(content, ensure_ascii=False, default=str))
        seen = raw | {"output_tokens": max(snapshot.usage.output_tokens or 0, received)}
        return usage_from_dict(seen, prices), raw, True
    except Exception:  # noqa: BLE001 - nothing reported, or nothing readable: estimate
        sent = estimate_tokens(json.dumps(request, ensure_ascii=False, default=str))
        return estimated_usage(sent, prices), {}, False


class LLM(Protocol):
    async def sample(
        self,
        system: list[dict],
        messages: list[dict],
        max_tokens: int,
        model: str,
        effort: str = "medium",
        long_cache: bool = True,
    ) -> LLMResponse: ...
    async def compact(
        self,
        system: list[dict],
        messages: list[dict],
        max_tokens: int,
        model: str,
        effort: str = "medium",
        long_cache: bool = True,
    ) -> LLMResponse: ...


def system_blocks(text: str) -> list[dict]:
    return [{"type": "text", "text": text, "cache_control": CACHE_1H}]


class _StreamArgs(TypedDict):
    """What `sample` and `compact` add to a request."""

    messages: list[dict]
    max_tokens: int
    compaction: NotRequired[dict]


class AnthropicLLM:
    def __init__(self, api_key: str, max_retries: int = 8) -> None:
        import anthropic

        self.client = anthropic.AsyncAnthropic(
            api_key=api_key, max_retries=max_retries, timeout=600
        )
        # The conversations refused for `MISMATCH`, by their first message: it names the agent,
        # or is its summary, after which no thinking from before the change is left.
        self.mismatched: set[str] = set()

    async def _stream(
        self,
        model: str,
        effort: str,
        long_cache: bool,
        system: list[dict],
        **kwargs: Unpack[_StreamArgs],
    ) -> LLMResponse:
        cache = CACHE_1H if long_cache else CACHE_5M
        t0 = time.monotonic()
        thinking: dict[str, Any] = {"type": "adaptive", "display": "summarized"}
        betas = BETAS
        conversation = json.dumps(kwargs["messages"][0], sort_keys=True)
        dropping = conversation in self.mismatched
        if dropping:
            thinking["block_binding"] = {"prefix_mismatch_behavior": "drop_block"}
            betas = [*BETAS, DROP_BETA]
        # The request is the plain JSON the run keeps: the tools, the system blocks, the
        # conversation as stored. The SDK types each parameter as a TypedDict of its own,
        # which JSON read back from the database can't be declared as; the API checks the
        # shapes when the request arrives.
        request: dict[str, Any] = {
            "model": model,
            "tools": TOOLS,
            "system": [b | {"cache_control": cache} for b in system],
            "thinking": thinking,
            "output_config": {"effort": effort},
            "betas": betas,
            "cache_control": cache,
            **kwargs,
        }
        prices = config.prices(model)
        stream = msg = None
        try:
            async with self.client.beta.messages.stream(**request) as stream:
                msg = await stream.get_final_message()
        except (Exception, asyncio.CancelledError) as e:
            if stream is None:  # no stream was opened: the API never accepted the request
                if dropping or MISMATCH not in str(e):
                    raise
                self.mismatched.add(conversation)
                raise Mismatched(str(e)) from e
            cancelled = isinstance(e, asyncio.CancelledError)
            msg = msg or _finished(stream)  # a complete message survives a failed close
            if msg is None or cancelled:
                spent = _unfinished_usage(stream, request, prices)
                raise (CallCancelled(*spent) if cancelled else CallBroke(*spent)) from e
        assert msg is not None  # the stream ended with its message, or raised above
        raw_usage = msg.usage.to_dict()
        return LLMResponse(
            content=[b.to_dict() for b in msg.content],
            stop_reason=msg.stop_reason,
            usage=usage_from_dict(raw_usage, prices),
            raw_usage=raw_usage,
            latency=time.monotonic() - t0,
        )

    async def sample(
        self,
        system: list[dict],
        messages: list[dict],
        max_tokens: int,
        model: str,
        effort: str = "medium",
        long_cache: bool = True,
    ) -> LLMResponse:
        return await self._stream(
            model, effort, long_cache, system, messages=messages, max_tokens=max_tokens
        )

    async def compact(
        self,
        system: list[dict],
        messages: list[dict],
        max_tokens: int,
        model: str,
        effort: str = "medium",
        long_cache: bool = True,
    ) -> LLMResponse:
        # The summarizer reads the history from the agent's cache, which costs about a
        # fifth of sending it uncached.
        return await self._stream(
            model,
            effort,
            long_cache,
            system,
            messages=messages,
            max_tokens=max_tokens,
            compaction={"type": "summarize"},
        )


def estimate_tokens(text: str) -> int:
    """Rough upper estimate for text we add (command output, messages): ~3 chars/token."""
    return math.ceil(len(text) / 3)
