"""One agent working on one assignment: model call -> tools -> model call, until it
hands in (report, verdict, finish), ends its turn, or can't go on.

The history is append-only. The only time it is shortened is an on-demand
compaction, after which it restarts at the returned compaction block.

The `bash` tool, and the sandbox it runs in, are in terminal.py; every other tool call
goes to handlers.handle.
"""

from __future__ import annotations

import asyncio
import json
import time

from . import channels, config, handlers, llm, prompts, sandbox
from .db import OPEN
from .outcome import Outcome
from .run import Run
from .terminal import _Box, _execute
from .tools import TOOLS

RESUMED = "[The run was interrupted and has resumed. Carry on from where you were.]"
# Closes an agent's turn before its conversation is compacted as it starts to wait.
WAITING = "[You ended your turn, to be woken when there is news.]"
# Tokens a request has beyond the text of its messages: the framing of each block, and
# for a compaction the summarizing instructions the API adds. A margin, not a measure.
FRAMING = 2000
# A compaction refused for the money, under its own reason: it is made only at full length.
COMPACT_REFUSED = {"agent_budget": "compact_budget", "task_budget": "compact_task_budget"}
# How long a cache entry kept for an hour lives, in seconds: from the start of the last
# request that wrote or read it, and a read restarts it (the API's prompt-caching
# documentation). It is counted on only for `CACHE_SURE` of that, which leaves 12 minutes
# for the time between the check and the request, the SDK's retries inside it included
# (each waits what the API's `retry-after` asks). The planner's five-minute entry is never
# counted on: a minute's margin is a couple of retries, and the planner makes few calls.
CACHE_TTL = 3600
CACHE_SURE = 0.8
# How far back a breakpoint looks for the entry before it, in blocks (the documentation:
# 20 positions, a run of tool calls or of tool results counting as one). Counted here block
# by block, which over-counts, so a turn that adds as many is reserved in full.
LOOKBACK = 20


def _clock() -> float:
    """Seconds that also run while the machine is suspended, as a cache entry's lifetime
    does (`time.monotonic` stops then), and that a change of the clock never moves back."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def _text_block(text: str) -> dict:
    return {"type": "text", "text": text}


def _tool_result(tool_use_id: str, content: str, is_error: bool) -> dict:
    block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
    if is_error:
        block["is_error"] = True
    return block


def _mail(run: Run, agent: str) -> list[str]:
    out = []
    for m in run.db.take_inbox(agent):
        head = "[Update]" if m["from_agent"] == "system" else f"[Message from `{m['from_agent']}`]"
        out.append(f"{head}\n{m['body']}")
    return out


def _news(run: Run, agent: str) -> list[str]:
    """Channel posts the agent hasn't seen. They ride along with something else it is given
    (a command's result, the text that woke it), so a post never costs it a call."""
    text = channels.unread(run, agent)
    return [text] if text else []


async def run_agent(run: Run, agent: str, text: str = "", closed: bool = False) -> Outcome:
    """Give the agent `text` plus its waiting messages and let it work.

    `closed` means its assignment is already handed in and it was woken to answer a
    message: it may not hand in again.
    """
    lock = run.locks.setdefault(agent, asyncio.Lock())
    async with lock:
        run.active.add(agent)
        box = _Box(run, agent)
        try:
            return await _loop(run, agent, text, closed, box)
        except sandbox.SandboxError as e:
            run.db.event(agent, "sandbox_error", str(e)[:2000])
            return Outcome("failed", reason="sandbox")
        finally:
            run.active.discard(agent)
            await box.close()


async def _loop(run: Run, agent: str, text: str, closed: bool, box: _Box) -> Outcome:
    db, cfg = run.db, run.cfg
    row = db.agent(agent)
    role = row["role"]
    messages = db.history(agent)
    est = row["context_est"]

    parts = [p for p in [text, *_mail(run, agent)] if p]
    if not parts:
        parts = [RESUMED]
    parts += _news(run, agent)
    content: list[dict] = []
    if messages and messages[-1]["role"] == "assistant":
        # A tool call left without a result (a crash or a stop mid-call) must be answered first.
        for b in messages[-1]["content"]:
            if b.get("type") == "tool_use":
                content.append(_tool_result(b["id"], "Not run: the run was interrupted.", True))
    left_compacted = messages and _is_compaction(messages[-1])  # as it last stopped working
    if left_compacted:  # its note tells when it is compacted, as it is now
        parts.insert(0, prompts.compacted_note(run, agent, role))
    elif messages and agent not in run.started:  # a resume, which may have changed that
        parts.append(prompts.memory(run, agent, role))
    run.started.add(agent)
    content += [_text_block(p) for p in parts]
    est += sum(llm.estimate_tokens(p) for p in parts)

    compact_at, refuse_above = run.memory_limits(agent)
    if est >= compact_at and messages:
        if content[0].get("type") == "tool_result":  # close the open tool calls before summarizing
            closing: dict = {
                "role": "user",
                "content": [b for b in content if b.get("type") == "tool_result"],
            }
            messages.append(closing)
            db.add_message(agent, "user", closing["content"])
            content = [b for b in content if b.get("type") != "tool_result"]
        messages, est, why = await _compact(run, agent, messages, est)
        if messages is None:
            return Outcome("failed", reason=why)
        content.insert(0, _text_block(prompts.compacted_note(run, agent, role)))
    user = {"role": "user", "content": content}
    messages.append(user)
    db.add_message(agent, "user", content)

    nudges = cut_off = calls = 0
    limit = (
        cfg.plan_max_calls if role == "planner" else cfg.max_calls
    )  # for this assignment; a hard stop
    seq = db.value("SELECT COUNT(*) FROM commands WHERE agent = ?", (agent,))
    while True:
        if est >= compact_at:
            messages, est, why = await _compact(run, agent, messages, est)
            if messages is None:
                return Outcome("failed", reason=why)
            compacted: dict = {
                "role": "user",
                "content": [_text_block(prompts.compacted_note(run, agent, role))],
            }
            messages.append(compacted)
            db.add_message(agent, "user", compacted["content"])
        if est > refuse_above:
            db.event(agent, "stopped", {"reason": "context", "estimate": est})
            return Outcome("failed", reason="context")
        if calls >= limit:
            db.event(agent, "stopped", {"reason": "calls"})
            return Outcome("failed", reason="calls")

        resp, why, reply_limit = await _call(run, agent, messages, est)
        if resp is None:
            return Outcome("failed", reason=why)
        calls += 1
        mark = config.notice_mark(100 * (calls - 1) / limit, 100 * calls / limit)
        running_low = (
            [prompts.calls_notice(role, calls, limit, mark)]
            if mark and calls < limit and not closed
            else []
        )
        messages.append({"role": "assistant", "content": resp.content})
        db.add_message(agent, "assistant", resp.content)
        est = resp.usage.prompt_tokens + resp.usage.output_tokens
        _save_est(run, agent, est)

        if resp.stop_reason == "refusal":
            db.event(agent, "refusal", {"content": resp.content})
            return Outcome("failed", reason="refusal")

        tool_uses = [b for b in resp.content if b.get("type") == "tool_use"]
        if not tool_uses:
            note: str | None = None
            if resp.stop_reason == "max_tokens" and cut_off < 2:
                # All thinking, no action: say so instead of ending the turn silently.
                cut_off += 1
                note = (
                    f"Your reply hit the {reply_limit:,}-token limit before you did anything. "
                    "Think in smaller steps and act sooner."
                )
            # Ending a turn is how the lead waits, and how a worker waits for its sub-team.
            may_wait = (
                role == "lead"
                or closed
                or (role == "worker" and any(t["status"] in OPEN for t in db.children(agent)))
            )
            if note is None and not may_wait and nudges < 2:
                nudges += 1
                tool = {"worker": "report", "reviewer": "verdict", "planner": "plan"}[role]
                note = (
                    f"You ended your turn without handing in. Carry on, and call `{tool}` when you are done; "
                    "if you can't finish, hand in anyway and say why."
                )
            mail = _mail(run, agent)
            if note is None and not mail:
                if may_wait:
                    await _compact_on_leaving(run, agent, messages, est)
                    return Outcome("idle")
                db.event(agent, "stopped", {"reason": "silent"})
                return Outcome("failed", reason="silent")
            blocks = [_text_block(t) for t in ([note] if note else []) + running_low + mail]
            messages.append({"role": "user", "content": blocks})
            db.add_message(agent, "user", blocks)
            est += sum(llm.estimate_tokens(b["text"]) for b in blocks)
            continue

        per_output = max(1000, cfg.output_chars // len(tool_uses))
        results: list[dict] = []
        outcome: Outcome | None = None
        for tu in tool_uses:
            if resp.stop_reason == "max_tokens":
                out, err = (
                    (
                        f"Not run: your reply hit the {reply_limit:,}-token limit and was cut off. "
                        "Write long files in several smaller commands."
                    ),
                    True,
                )
            elif outcome is not None:
                out, err = "Not run: you had already handed in.", True
            elif tu["name"] == "bash":
                seq += 1
                out, err = await _execute(run, agent, seq, box, tu, per_output)
            else:
                out, err, outcome = await handlers.handle(
                    run, agent, closed, tu["name"], tu.get("input")
                )
            results.append(_tool_result(tu["id"], out, err))
        blocks = results + (
            []
            if outcome
            else [_text_block(t) for t in running_low + _mail(run, agent) + _news(run, agent)]
        )
        messages.append({"role": "user", "content": blocks})
        db.add_message(agent, "user", blocks)
        est += sum(llm.estimate_tokens(b.get("content") or b.get("text") or "") for b in blocks)
        _save_est(run, agent, est)
        if outcome is not None:
            return outcome  # recorded by its job, which compacts it if it can be woken again


def _save_est(run: Run, agent: str, est: int) -> None:
    run.db.execute("UPDATE agents SET context_est = ? WHERE id = ?", (est, agent))


async def _call(
    run: Run, agent: str, messages: list[dict], est: int
) -> tuple[llm.LLMResponse | None, str, int]:
    """One sampling call under the budget and the concurrency limit: (response, "", the
    longest reply it was allowed) or (None, why not, 0)."""
    model, effort, long_cache = run.call_settings(agent)
    prices, ceiling = config.prices(model), _ceiling(run, messages, est)
    # Reserved once the call holds its place, so the cache is judged just before it starts.
    async with run.semaphore:
        cached = _cached(run, agent, messages, long_cache)
        reply = _reply_limit(run, agent, prices, est + FRAMING, ceiling, cached)
        worst = llm.worst_case_cost(prices, est + FRAMING, reply, ceiling, cached)
        res = run.budget.reserve(agent, worst)
        if isinstance(res, str):
            run.db.event(agent, "stopped", {"reason": res})
            run.wake.set()
            return None, res, 0
        started = _clock()
        run.last_call.pop(agent, None)  # until it is answered
        try:
            resp = await run.llm.sample(run.system, messages, reply, model, effort, long_cache)
        except asyncio.CancelledError as e:
            _unanswered(run, agent, res, e, prices, ceiling)
            raise
        except Exception as e:  # noqa: BLE001 - an API failure stops this agent, never the run
            counted = _unanswered(run, agent, res, e, prices, ceiling)
            cause = _cause(e)
            detail = {"type": type(cause).__name__, "message": str(cause)[:2000]}
            run.db.event(agent, "api_error", detail | counted)
            return None, "api_error", 0
    _settle(run, agent, res, resp)
    run.last_call[agent] = (started, resp.usage.prompt_tokens, _blocks(messages))
    return resp, "", reply


def _cached(run: Run, agent: str, messages: list[dict], long_cache: bool) -> int:
    """Tokens of the next prompt that are certainly read from the cache: the prompt the
    agent's last call sent, less `FRAMING` for what the cache's breakpoint left out, while
    that call's cache entry has certainly not expired and the next prompt still reaches it.
    None after an agent's first call, a compaction, a failed call, a resume or a long wait:
    those are reserved as if nothing were cached, and so is every call on the five-minute
    cache (`CACHE_TTL`)."""
    last = run.last_call.get(agent)
    if last is None or not long_cache:
        return 0
    started, prompt, blocks = last
    if _clock() - started > CACHE_TTL * CACHE_SURE:
        return 0
    if _blocks(messages) - blocks >= LOOKBACK:
        return 0
    return max(0, prompt - FRAMING)


def _blocks(messages: list[dict]) -> int:
    return sum(len(m["content"]) for m in messages)


def _reply_limit(
    run: Run, agent: str, prices: config.Prices, prompt: int, ceiling: int, cached: int = 0
) -> int:
    """The longest reply the agent's next call may have: its own limit, shortened to what is
    left of its money and of its task's covers at worst (`llm.fitting_reply`), so that no
    call takes an agent past the budget it was told. Below `shortest_reply` of its limit
    the full limit is kept, and `Budget.reserve` refuses the call for the money."""
    full = run.max_tokens(agent)
    fits = llm.fitting_reply(prices, prompt, full, ceiling, run.budget.room(agent), cached)
    return fits if fits >= full * run.cfg.shortest_reply else full


def _ceiling(run: Run, messages: list[dict], est: int) -> int:
    """The most the next prompt can be, in tokens: `est`, plus a token for every byte of
    what it only guessed at (no token is shorter than a byte), plus `FRAMING`.

    The estimate is exact up to the last response (its prompt and output, as reported);
    what came after it was guessed at about 3 characters a token. With no response in
    the history (an agent's first call, or the first after a compaction) the system
    prompt, the tools and the summary were guessed at too.
    """
    guessed = FRAMING
    for m in reversed(messages):
        if m["role"] == "assistant" and not _is_compaction(m):
            return est + guessed
        guessed += sum(len(json.dumps(b, ensure_ascii=False).encode()) for b in m["content"])
    fixed = json.dumps([run.system, TOOLS], ensure_ascii=False).encode()
    return est + guessed + len(fixed)


def _is_compaction(message: dict) -> bool:
    return any(b.get("type") == "compaction" for b in message["content"])


def _settle(run: Run, agent: str, res: llm.Reservation, resp: llm.LLMResponse) -> None:
    """Count what a call cost, in the budget and in the `usage` table."""
    before = run.budget.percent
    run.budget.settle(res, resp.usage.cost)
    if config.notice_mark(before, run.budget.percent):
        run.wake.set()  # a budget mark was passed: those who are told hear it now
    run.db.record_usage(agent, resp)


def _unanswered(
    run: Run,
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
        run.budget.release(res)
        return {}
    usage = e.usage
    if not e.reported:
        usage = llm.estimated_usage(min(usage.input_tokens, ceiling), prices)
    why = "cancelled" if isinstance(e, asyncio.CancelledError) else "error"
    _settle(run, agent, res, llm.LLMResponse([], why, usage, e.raw_usage))
    return {"counted": usage.cost, "usage": "reported" if e.reported else "estimated"}


def _cause(e: Exception) -> BaseException:
    """The error to record: for an unfinished call, the one that ended it."""
    return (e.__cause__ or e) if isinstance(e, llm.Unfinished) else e


async def _compact(
    run: Run, agent: str, messages: list[dict], est: int, leaving: bool = False
) -> tuple[list[dict] | None, int, str]:
    """On-demand compaction: (new history, estimate, ""), or (None, est, why) if the agent must
    stop. `leaving`: the agent stops working anyway (`_compact_on_leaving`), so one that can't
    be made is left out, under the event `not_compacted`, and stops nothing."""
    stopped = "not_compacted" if leaving else "stopped"
    if est > run.memory_limits(agent)[1]:
        run.db.event(agent, stopped, {"reason": "context", "estimate": est})
        return None, est, "context"
    raised = 0  # attempts the API failed, rather than answered without a summary
    for attempt in range(2):
        model, effort, long_cache = run.call_settings(agent)
        prices, ceiling = config.prices(model), _ceiling(run, messages, est)
        # Never shortened: a summary cut short is paid for and fails, and the task with it
        # for its memory, not its money. One that does not fit is refused, though a shortened
        # reply might still fit, so its reason says it was the compaction (`COMPACT_REFUSED`).
        reply = run.max_tokens(agent)
        async with run.semaphore:  # it reads the cached conversation as a call does
            cached = _cached(run, agent, messages, long_cache)
            worst = llm.worst_case_cost(prices, est + FRAMING, reply, ceiling, cached)
            res = run.budget.reserve(agent, worst, optional=leaving)
            if isinstance(res, str):  # the budget, not the context: a hard stop is resumed
                why = COMPACT_REFUSED.get(res, res)
                run.db.event(agent, stopped, {"reason": why})
                run.wake.set()
                return None, est, why
            run.last_call.pop(agent, None)  # the summary is new: the next call caches nothing
            try:
                resp = await run.llm.compact(run.system, messages, reply, model, effort, long_cache)
            except asyncio.CancelledError as e:
                _unanswered(run, agent, res, e, prices, ceiling)
                raise
            except Exception as e:  # noqa: BLE001
                counted = _unanswered(run, agent, res, e, prices, ceiling)
                detail = {"attempt": attempt, "error": str(_cause(e))[:2000]}
                run.db.event(agent, "compaction_error", detail | counted)
                raised += 1
                continue
        _settle(run, agent, res, resp)
        blocks = resp.content
        if (
            resp.stop_reason == "compaction"
            and len(blocks) == 1
            and blocks[0].get("type") == "compaction"
        ):
            run.db.add_message(agent, "assistant", blocks, kind="compaction")
            run.db.event(agent, "compacted", {"before": est})
            new_est = llm.estimate_tokens(blocks[0].get("content") or "") + 4000
            _save_est(run, agent, new_est)
            return [{"role": "assistant", "content": blocks}], new_est, ""
        run.db.event(
            agent, "compaction_error", {"attempt": attempt, "stop_reason": resp.stop_reason}
        )
    run.db.event(agent, stopped, {"reason": "compaction_failed", "estimate": est})
    return None, est, "api_error" if raised == 2 else "context"


async def compact_on_leaving(run: Run, agent: str) -> None:
    """For the job that recorded a hand-in after which the agent can be woken again (a
    report, a review that did not pass): compact it now, where `_compacts_on_leaving` says
    so, under the agent's lock as any turn of it."""
    async with run.locks.setdefault(agent, asyncio.Lock()):
        est = run.db.agent(agent)["context_est"]
        await _compact_on_leaving(run, agent, run.db.history(agent), est)


async def _compact_on_leaving(run: Run, agent: str, messages: list[dict], est: int) -> None:
    """Compact the conversation of an agent that stops working (ends its turn to wait, or
    hands in), when `_compacts_on_leaving` says so: now, while it is read from the cache."""
    if not _compacts_on_leaving(run, agent, est):
        return
    if messages[-1]["role"] == "assistant":  # the summary is asked for after a user turn
        waiting: dict = {"role": "user", "content": [_text_block(WAITING)]}
        messages.append(waiting)
        run.db.add_message(agent, "user", waiting["content"])
    await _compact(run, agent, messages, est, leaving=True)


def _compacts_on_leaving(run: Run, agent: str, est: int) -> bool:
    """Whether an agent that stops working is compacted first. Its cache expires while it is
    away, so the call that wakes it, or the compaction then, pays its whole conversation at
    the cache-write price (US$ 1.11 at worst at 200,000 tokens on Sonnet), where now it is
    read for a tenth of that. Only a long memory past `compaction_trigger` is: under it the
    agent costs no more than it did before memories grew. Then always under a task's
    budget, which the rest of the task spends while the agent waits, and otherwise when what
    is left of the agent's own would not pay for that call, with another reply's worth of
    tokens for what wakes it."""
    if not run.long_memory(agent) or est <= run.cfg.compaction_trigger:
        return False
    if run.under_task(agent):
        return True
    reply = run.max_tokens(agent)
    prompt = est + reply + FRAMING
    cold = llm.worst_case_cost(config.prices(run.call_settings(agent)[0]), prompt, reply, prompt)
    return cold > min(run.budget.agent_left(agent), run.budget.hard_stop_left)
