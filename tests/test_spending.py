"""What a model call is counted for: the reservation made before it, and what is settled
when it ends, a call that fails or is cancelled on the way included. Scripted runs with
real sandboxes, and the real SDK reading a stream served from memory. No API calls."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from anthropic.types.beta import BetaMessage
from conftest import GOAL, PRICES, bash, broken, call, lead_script, task, tool_calls

from swarm import agent as agentmod
from swarm import config, llm, orchestrator, outcome, planner, prompts, status
from swarm import run as runmod


def usage_rows(run, agent: str) -> list:
    return run.db.execute(
        "SELECT stop_reason, cost, prompt_tokens, output_tokens FROM usage WHERE agent = ?",
        (agent,),
    ).fetchall()


def events(run, kind: str) -> list[dict]:
    rows = run.db.execute("SELECT detail FROM events WHERE kind = ?", (kind,)).fetchall()
    return [json.loads(r["detail"]) for r in rows]


def one_task(steps) -> dict:
    return {"lead": lead_script(GOAL | {"tasks": [task("a")]}), "a": steps}


def books_balance(run) -> None:
    """The budget, the agents' costs and the `usage` table say the same, nothing is held."""
    assert run.budget.spent == pytest.approx(run.db.total_spent())
    for row in run.db.agents():
        assert row["spent"] == pytest.approx(sum(r["cost"] for r in usage_rows(run, row["id"])))
    assert run.budget.reserved == pytest.approx(0)


# --- a call that fails after it was sent (issue 23) ---------------------------------------


@pytest.mark.parametrize("prompt", [3000, None], ids=["reported", "estimated"])
async def test_a_call_that_breaks_after_it_was_accepted_is_counted(make_run, prompt):
    gone = broken(prompt)
    run, _ = make_run(one_task([[bash("echo one")], gone]))
    await orchestrator.execute(run)
    rows = usage_rows(run, "a")
    assert [r["stop_reason"] for r in rows] == ["tool_use", "error"]
    assert rows[1]["cost"] == pytest.approx(gone.usage.cost) and rows[1]["cost"] > 0
    assert rows[1]["prompt_tokens"] == (prompt or 1500)  # reported, or the estimate
    [error] = events(run, "api_error")
    assert error["type"] == "CallBroke" and error["counted"] == pytest.approx(gone.usage.cost)
    assert error["usage"] == ("reported" if prompt else "estimated")
    books_balance(run)
    answered = [r for r in run.db.all("SELECT * FROM usage") if r["stop_reason"] != "error"]
    read = sum(r["cache_read_tokens"] for r in answered)
    whole = sum(
        r["input_tokens"] + r["cache_write_tokens"] + r["cache_read_tokens"] for r in answered
    )
    calls = run.db.value("SELECT COUNT(*) FROM usage")  # `status`: every call, answered figures
    assert f"Calls {calls}, cache hit {100 * read / whole:.0f}%" in status.render("t")


async def test_a_call_the_api_never_accepted_counts_nothing(make_run):
    unsent = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://example.com"))
    run, _ = make_run(one_task([[bash("echo one")], unsent]))
    await orchestrator.execute(run)
    assert [r["stop_reason"] for r in usage_rows(run, "a")] == ["tool_use"]
    [error] = events(run, "api_error")
    assert error["type"] == "APIConnectionError" and "counted" not in error
    books_balance(run)


async def test_an_estimated_prompt_is_never_priced_over_its_ceiling(make_run):
    """A stream that broke before reporting is estimated from the request's JSON, which runs
    over the real prompt: alone it could cross the long-prompt line the reservation did not."""
    run, fake = make_run({})
    fake.scripts["lead"] = [llm.CallBroke(llm.estimated_usage(102_000, PRICES), {}, False)]
    messages = [{"role": "user", "content": [{"type": "text", "text": "You are `lead`."}]}]
    ceiling = agentmod._ceiling(run, messages, 60_000)
    assert ceiling < 100_000
    await agentmod._call(run, "lead", messages, 60_000)
    assert run.budget.spent == pytest.approx(ceiling * 0.1 / 1e6)  # 1x: under the line
    assert run.budget.spent <= llm.worst_case_cost(PRICES, 62_000, 12_000, ceiling)
    books_balance(run)


async def test_a_compaction_the_api_failed_twice_is_reported_as_the_apis_failure(make_run):
    run, fake = make_run(one_task([[bash("echo big")], [call("report", summary="x", how="y")]]))
    fake.big.add("a")
    fake.compact_fails = [broken(), broken()]
    await orchestrator.execute(run)
    assert run.db.task("a")["findings"] == "the model API kept failing"
    assert [r["stop_reason"] for r in usage_rows(run, "a")] == ["tool_use", "error", "error"]
    books_balance(run)


async def test_a_call_cancelled_after_it_was_accepted_is_counted(make_run):
    run, fake = make_run({})
    gone = llm.CallCancelled(broken().usage, {}, True)
    fake.scripts["lead"] = [gone]
    messages = [{"role": "user", "content": [{"type": "text", "text": "You are `lead`."}]}]
    with pytest.raises(asyncio.CancelledError):
        await agentmod._call(run, "lead", messages, 100)
    assert [r["stop_reason"] for r in usage_rows(run, "lead")] == ["cancelled"]
    books_balance(run)


# --- what the real SDK raises, from a stream served from memory ----------------------------


def sse(kind: str, data: dict) -> bytes:
    return f"event: {kind}\ndata: {json.dumps(data | {'type': kind})}\n\n".encode()


START = sse(
    "message_start",
    {
        "message": {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {
                "input_tokens": 1000,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 80_000,
                "output_tokens": 2,
            },
        }
    },
)
TEXT = sse(
    "content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}
) + sse("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": "x" * 3000}})
OVERLOADED = sse("error", {"error": {"type": "overloaded_error", "message": "Overloaded"}})


class Body(httpx2.AsyncByteStream):
    """A response body that sends `chunks`, then ends, fails with `then`, or (`hang`)
    waits for ever."""

    def __init__(self, chunks: list[bytes], then: Exception | None, hang: bool = False) -> None:
        self.chunks, self.then, self.hang, self.sent = chunks, then, hang, asyncio.Event()

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        self.sent.set()
        if self.hang:
            await asyncio.Event().wait()
        if self.then is not None:
            raise self.then


def served(status: int, body: Body) -> llm.AnthropicLLM:
    def answer(request):
        return httpx2.Response(status, headers={"content-type": "text/event-stream"}, stream=body)

    model = llm.AnthropicLLM("not-a-key")
    transport = httpx2.MockTransport(answer)
    model.client = anthropic.AsyncAnthropic(
        api_key="not-a-key", max_retries=0, http_client=httpx2.AsyncClient(transport=transport)
    )
    return model


async def sample(model: llm.AnthropicLLM):
    user = [{"role": "user", "content": "hi " * 3000}]
    return await model.sample(llm.system_blocks("sys"), user, 1000, "claude-haiku-5-5")


async def test_a_stream_that_breaks_reports_the_prompt_and_estimates_the_output():
    with pytest.raises(llm.CallBroke) as e:
        await sample(served(200, Body([START, TEXT], httpx2.ReadError("reset"))))
    assert e.value.reported and isinstance(e.value.__cause__, httpx2.ReadError)
    u = e.value.usage
    assert (u.prompt_tokens, u.input_tokens, u.cache_read_tokens) == (81_000, 1000, 80_000)
    assert u.output_tokens >= 1000  # the 3,000 characters received, about 3 a token
    assert u.cost == pytest.approx((1000 * 0.1 + 80_000 * 0.01 + u.output_tokens * 0.5) / 1e6)


async def test_an_error_inside_the_stream_is_a_broken_call():
    with pytest.raises(llm.CallBroke) as e:
        await sample(served(200, Body([START, OVERLOADED], None)))
    assert isinstance(e.value.__cause__, anthropic.APIStatusError) and e.value.reported


async def test_a_stream_that_breaks_before_it_reports_is_estimated_from_the_request():
    with pytest.raises(llm.CallBroke) as e:
        await sample(served(200, Body([], httpx2.ReadError("reset"))))
    assert not e.value.reported and e.value.raw_usage == {}
    assert e.value.usage.input_tokens > 3000  # the request as sent: the message, tools, system


END = (
    sse("content_block_stop", {"index": 0})
    + sse(
        "message_delta",
        {
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 1000},
        },
    )
    + sse("message_stop", {})
)


class ClosesBadly(Body):
    async def aclose(self) -> None:
        raise httpx2.ReadError("reset while closing")


async def test_a_complete_response_survives_a_stream_that_fails_to_close():
    resp = await sample(served(200, ClosesBadly([START, TEXT, END], None)))
    assert resp.stop_reason == "end_turn" and resp.usage.prompt_tokens == 81_000


class Unreadable:
    """A stream whose snapshot can't be read."""

    @property
    def current_message_snapshot(self) -> BetaMessage:
        raise RuntimeError("no snapshot")


def test_a_cost_that_cant_be_read_falls_back_to_the_request():
    request = {"messages": [{"role": "user", "content": "hi " * 3000}]}
    usage, raw, reported = llm._unfinished_usage(Unreadable(), request, PRICES)
    assert not reported and raw == {} and usage.input_tokens >= 3000 and usage.cost > 0


async def test_a_refused_request_is_the_sdks_error_and_costs_nothing():
    refusal = json.dumps({"type": "error", "error": {"type": "invalid_request_error"}})
    with pytest.raises(anthropic.BadRequestError) as e:
        await sample(served(400, Body([refusal.encode()], None)))
    assert not isinstance(e.value, llm.Unfinished)


MISMATCHED = {
    "type": "error",
    "error": {
        "type": "invalid_request_error",
        "message": "messages.1.content.0: Invalid `signature` in `thinking` block. "
        f"{llm.MISMATCH}. Remove the block, or set "
        '`thinking.block_binding.prefix_mismatch_behavior` to "drop_block".',
    },
}


def refusing(sent: list, takes_drop: bool = True) -> llm.AnthropicLLM:
    """An API that refuses a changed conversation unless told to drop what no longer matches
    (never, without `takes_drop`). `sent` gets each request: its betas and its body."""

    def answer(request):
        body = json.loads(request.content)
        sent.append((request.headers["anthropic-beta"].split(","), body))
        if takes_drop and "block_binding" in body["thinking"]:
            head = {"content-type": "text/event-stream"}
            return httpx2.Response(200, headers=head, stream=Body([START, TEXT, END], None))
        return httpx2.Response(400, json=MISMATCHED)

    model = llm.AnthropicLLM("not-a-key")
    model.client = anthropic.AsyncAnthropic(
        api_key="not-a-key",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(answer)),
    )
    return model


async def test_only_the_conversation_refused_goes_on_without_its_old_thinking():
    """A resume with another budget changes the system prompt, which the 5.6 models refuse with
    the thinking saved before it: that conversation is sent from then on saying to drop it, a
    compaction included. Another one of the run, which the API accepts, is sent as before."""
    sent: list = []
    model = refusing(sent)
    with pytest.raises(llm.Mismatched):  # for whoever reserved it to reserve it anew
        await sample(model)
    assert (await sample(model)).stop_reason == "end_turn"
    (betas, first), (betas_again, second) = sent
    assert "block_binding" not in first["thinking"] and betas == llm.BETAS
    assert betas_again == [*llm.BETAS, llm.DROP_BETA]
    assert second["thinking"] == {
        "type": "adaptive",
        "display": "summarized",
        "block_binding": {"prefix_mismatch_behavior": "drop_block"},
    }
    assert {k: v for k, v in first.items() if k != "thinking"} == {
        k: v for k, v in second.items() if k != "thinking"
    }
    grown = [{"role": "user", "content": "hi " * 3000}, {"role": "user", "content": "more"}]
    await model.compact(llm.system_blocks("sys"), grown, 1000, "claude-sonnet-5-6")
    assert "block_binding" in sent[2][1]["thinking"]
    other = [{"role": "user", "content": "another agent"}]
    with pytest.raises(llm.Mismatched):
        await model.sample(llm.system_blocks("sys"), other, 1000, "claude-sonnet-5-5")
    assert "block_binding" not in sent[3][1]["thinking"]


async def test_a_conversation_refused_even_so_is_the_sdks_error():
    model = refusing([], takes_drop=False)
    with pytest.raises(llm.Mismatched):
        await sample(model)
    with pytest.raises(anthropic.BadRequestError):
        await sample(model)


@pytest.mark.parametrize("name", ["claude-sonnet-5-6", "claude-opus-5-6"])
@pytest.mark.parametrize("long_cache", [True, False])  # False is the planner's
async def test_a_request_carries_nothing_the_5_6_models_refuse(name, long_cache):
    """Their migration guides' *Request requirements*: adaptive thinking only, no forced tool
    use, no sampling parameters. The effort is always said, as its default is not ours."""
    sent: list = []
    model = refusing(sent)
    user = [{"role": "user", "content": "hi"}]
    for _ in range(2):  # refused for its thinking, then sent without it
        with contextlib.suppress(llm.Mismatched):
            await model.sample(llm.system_blocks("sys"), user, 24_000, name, "high", long_cache)
    assert len(sent) == 2
    for _, body in sent:
        assert body["model"] == name and body["thinking"]["type"] == "adaptive"
        assert body["output_config"] == {"effort": "high"}
        assert not body.keys() & {"tool_choice", "temperature", "top_p", "top_k"}


async def test_a_call_cancelled_mid_stream_is_still_a_cancellation_and_says_what_it_cost():
    body = Body([START], None, hang=True)
    caught: list[llm.CallCancelled] = []

    async def go():
        try:
            await sample(served(200, body))
        except llm.CallCancelled as e:
            caught.append(e)
            raise

    job = asyncio.create_task(go())
    await body.sent.wait()
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert job.cancelled() and caught[0].reported and caught[0].usage.prompt_tokens == 81_000


# --- the long-prompt price line (issue 37) --------------------------------------------------


def test_the_long_price_is_reserved_when_the_ceiling_crosses_the_line():
    at = lambda est, ceiling: llm.worst_case_cost(PRICES, est, 12_000, ceiling)  # noqa: E731
    assert at(96_000, 99_000) == pytest.approx((96_000 * 0.2 + 12_000 * 0.5) / 1e6 * 1.2)
    assert at(96_000, 101_000) == pytest.approx(5 * at(96_000, 0))
    opus = config.MODELS["claude-opus-5-5"]  # no long-prompt price: the line changes nothing
    assert llm.worst_case_cost(opus, 96_000, 12_000, 101_000) == pytest.approx(
        llm.worst_case_cost(opus, 96_000, 12_000, 0)
    )


async def test_a_prompt_estimated_under_the_line_and_billed_over_it_stays_in_the_hard_stop(
    make_run,
):
    """The issue's case: a Haiku worker's history ends in dense text (CJK, at a token a
    character where the estimate assumes three). The compaction call's estimate is under
    100k tokens, the prompt the API bills is over it, at five times the price."""
    room = {}

    def a(messages):
        if tool_calls(messages):
            return [call("report", summary="done", how="read it")]
        budget = room["run"].budget  # room for the compaction at the base price only
        budget.hard_stop = budget.spent + 0.04
        return [bash("yes 字 | head -n 4000 | tr -d '\\n'")]

    run, fake = make_run(one_task(a))
    room["run"] = run
    fake.prompt["a"], fake.compact_prompt = 95_000, 101_000
    status = await orchestrator.execute(run)
    assert run.budget.spent <= run.budget.hard_stop
    assert status == "paused" and fake.compactions == 0
    assert {"reason": "hard_stop"} in events(run, "stopped")
    assert run.db.task("a")["status"] == "running"  # kept for `resume`, not failed
    assert run.db.agent("a")["context_est"] < 100_000  # the estimate was under the line
    books_balance(run)


# --- an agent's last call fits its own budget (issue 80) -------------------------------------


def lead_said() -> list[dict]:
    return [{"role": "user", "content": [{"type": "text", "text": "You are `lead`."}]}]


@pytest.mark.parametrize(
    ("over", "reply"),
    [(0.0, 12_000), (0.0036, 6_000), (0.0055, None)],
    ids=["fits", "shortened", "refused"],
)
async def test_a_call_whose_worst_case_does_not_fit_the_agents_money_is_shortened_or_refused(
    make_run, over, reply
):
    """Left with less than one worst-case call, an agent's call gets the longest reply its
    money covers at worst; too short to do anything, it is refused before it is made."""
    run, fake = make_run({"lead": ["Waiting."]})
    messages = lead_said()
    ceiling = agentmod._ceiling(run, messages, 3000)
    worst = llm.worst_case_cost(PRICES, 3000 + agentmod.FRAMING, 12_000, ceiling)
    run.budget.agent_spent["lead"] = run.cfg.lead_budget - worst + over
    resp, why, allowed = await agentmod._call(run, "lead", messages, 3000)
    if reply is None:
        assert (resp, why, allowed) == (None, "agent_budget", 0) and "lead" not in fake.calls
        return
    assert why == "" and allowed == fake.max_tokens["lead"]
    assert allowed == pytest.approx(reply, abs=10) and allowed >= 12_000 * run.cfg.shortest_reply
    assert llm.worst_case_cost(PRICES, 3000 + agentmod.FRAMING, allowed, ceiling) <= (
        run.cfg.lead_budget - (run.cfg.lead_budget - worst + over)
    )
    books_balance(run)


async def test_an_agent_never_ends_past_the_budget_it_was_told(make_run):
    """A worker that never hands in, with replies of its whole limit (about US$ 0.006 each):
    the old check let its last call start with any money left and end past the budget."""
    run, fake = make_run(
        one_task(lambda messages: [bash("true")]), output_tokens=12_000, agent_budget=0.033
    )
    await orchestrator.execute(run)
    assert run.db.task("a")["findings"] == "its agent has not enough budget left for another call"
    assert run.budget.agent_spent["a"] <= 0.033
    assert [r["output_tokens"] < 12_000 for r in usage_rows(run, "a")] == [False] * 4 + [True]
    books_balance(run)


async def test_a_compaction_is_never_shortened_and_is_refused_for_the_money(make_run):
    """Money for a shortened reply is not money for a summary: a compaction that does not
    fit at its full length is refused before it is sent."""
    run, fake = make_run({"lead": ["Waiting."]})
    messages = lead_said()
    ceiling = agentmod._ceiling(run, messages, 3000)
    worst = llm.worst_case_cost(PRICES, 3000 + agentmod.FRAMING, 12_000, ceiling)
    run.budget.agent_spent["lead"] = run.cfg.lead_budget - worst + 0.001  # 10,000 tokens fit
    assert await agentmod._compact(run, "lead", messages, 3000) == (None, 3000, "compact_budget")
    assert fake.compactions == 0
    assert outcome.STOP_REASONS["compact_budget"] == (
        "its agent has not enough budget left to compact its memory at full length"
    )
    assert (
        "is never made with less room than a full reply: once what is left no longer covers one"
        in (prompts.system_prompt(run.cfg))
    )


async def test_agents_are_told_how_far_a_reply_is_shortened_and_the_code_holds_it(make_run):
    """The share told to the team and to the planner is the run's, and `_reply_limit` uses it."""
    run, fake = make_run({"lead": ["Waiting."]}, plan_model="claude-opus-5-5", shortest_reply=0.5)
    assert "your replies are shortened to what it covers, down to 50% of the reply limit" in (
        prompts.system_prompt(run.cfg)
    )
    assert "down to 50% of that limit; under that your money has run out" in (
        planner.planner_first(run)
    )
    assert "the next compaction stops you, and the run with you" in planner.planner_first(run)
    messages = lead_said()
    ceiling = agentmod._ceiling(run, messages, 3000)
    worst = llm.worst_case_cost(PRICES, 3000 + agentmod.FRAMING, 12_000, ceiling)
    per_token = worst - llm.worst_case_cost(PRICES, 3000 + agentmod.FRAMING, 11_999, ceiling)
    run.budget.agent_spent["lead"] = run.cfg.lead_budget - worst + 6_100 * per_token
    assert await agentmod._call(run, "lead", messages, 3000) == (None, "agent_budget", 0)
    run.budget.agent_spent["lead"] = run.cfg.lead_budget - worst + 5_900 * per_token
    assert (await agentmod._call(run, "lead", messages, 3000))[2] == pytest.approx(6_100, abs=2)


# --- what the last call cached is reserved at the cache-read price (issue 94) ----------------

SONNET = config.MODELS["claude-sonnet-5-5"]


def reserved(run) -> list[float]:
    """Each amount the run's budget is asked to reserve, from now on."""
    amounts: list[float] = []
    reserve = run.budget.reserve

    def recording(agent, amount, **how):
        amounts.append(amount)
        return reserve(agent, amount, **how)

    run.budget.reserve = recording
    return amounts


def go_on(messages: list[dict], resp) -> list[dict]:
    """The conversation after a call: its reply, then what the agent is given next."""
    return [
        *messages,
        {"role": "assistant", "content": resp.content},
        {"role": "user", "content": [{"type": "text", "text": "Go on."}]},
    ]


def in_full(run, messages, est) -> float:
    ceiling = agentmod._ceiling(run, messages, est)
    return llm.worst_case_cost(SONNET, est + agentmod.FRAMING, 12_000, ceiling)


async def long_lead(make_run, monkeypatch, prompt: int = 200_000, model: str = "claude-sonnet-5-5"):
    """A Sonnet lead one call into a conversation of `prompt` tokens: (run, fake, the
    amounts reserved from then on, its clock, the conversation, its estimate)."""
    run, fake = make_run(
        {"lead": lambda messages: "Waiting."},
        lead_model=model,
        run_budget=20,
        lead_budget=6,
    )
    fake.prompt["lead"] = prompt
    asked = reserved(run)
    now = [1000.0]
    monkeypatch.setattr(agentmod, "_clock", lambda: now[0])
    messages = lead_said()
    resp, _, _ = await agentmod._call(run, "lead", messages, 3000)  # the first: nothing cached
    return run, fake, asked, now, go_on(messages, resp), prompt + 200 + 10


async def test_a_long_conversation_is_reserved_near_its_cost_while_its_cache_is_sure(
    make_run, monkeypatch
):
    """A Sonnet lead at 200,000 tokens: its next call reads nearly all of it from the cache,
    and is reserved so. Reserved in full again once the cache may have expired, and when
    the turn added more blocks than the cache looks back over."""
    run, _, asked, now, messages, est = await long_lead(make_run, monkeypatch)
    resp, _, _ = await agentmod._call(run, "lead", messages, est)
    ceiling = agentmod._ceiling(run, messages, est)
    cached = 200_000 - agentmod.FRAMING
    near = llm.worst_case_cost(SONNET, est + agentmod.FRAMING, 12_000, ceiling, cached)
    assert asked[-1] == pytest.approx(near)
    assert asked[-1] < in_full(run, messages, est) / 5  # US$ 0.19 where the full one is 1.11
    prompt_part = asked[-1] - llm.worst_case_cost(SONNET, 0, 12_000, 0)
    assert resp is not None
    assert prompt_part < 3 * resp.usage.cost  # the prompt reserved near what the call cost

    messages, est = go_on(messages, resp), est + 210
    now[0] += 3600 * agentmod.CACHE_SURE + 1  # a lead woken 48 minutes later
    resp, _, _ = await agentmod._call(run, "lead", messages, est)
    assert asked[-1] == pytest.approx(in_full(run, messages, est))

    messages, est = go_on(messages, resp), est + 210
    await agentmod._call(run, "lead", messages, est)  # read again within the hour: near
    assert asked[-1] < in_full(run, messages, est) / 5
    many = [{"type": "text", "text": f"Post {n}."} for n in range(agentmod.LOOKBACK)]
    long_turn = [*messages, {"role": "user", "content": many}]
    await agentmod._call(run, "lead", long_turn, est + 100)
    assert asked[-1] == pytest.approx(in_full(run, long_turn, est + 100))


async def test_a_conversation_is_reserved_in_full_after_a_failure_a_compaction_or_a_resume(
    make_run, monkeypatch
):
    """Whatever the last call sent is not counted on once that call failed, once the
    conversation was compacted (the summary is new; the compaction itself reads the
    cached conversation), and in a run that resumed."""
    run, fake, asked, _, messages, est = await long_lead(make_run, monkeypatch, 90_000)
    fake.scripts["lead"] = [broken(prompt=90_000)] * 10  # the call fails on the way
    assert (await agentmod._call(run, "lead", messages, est))[1] == "api_error"
    fake.scripts["lead"] = lambda messages: "Waiting."
    resp, _, _ = await agentmod._call(run, "lead", messages, est)
    assert asked[-1] == pytest.approx(in_full(run, messages, est))

    messages, est = go_on(messages, resp), est + 210  # under `refuse_above` (99,000 here)
    compacted, after_est, _ = await agentmod._compact(run, "lead", messages, est)
    assert asked[-1] < in_full(run, messages, est) / 3  # it read the cached conversation
    assert compacted is not None and "lead" not in run.last_call  # the summary is new
    after = [*compacted, *lead_said()]
    await agentmod._call(run, "lead", after, after_est)
    assert asked[-1] == pytest.approx(in_full(run, after, after_est))

    again = runmod.open_run(config.RunConfig(**run.cfg.to_dict()), fake)  # resumed
    assert again.last_call == {}
    again.db.conn.close()


async def test_a_conversation_refused_for_its_thinking_is_reserved_anew(make_run, monkeypatch):
    """What the API leaves out misses the cache, so the call made again is reserved in full,
    and so is a compaction; nothing stays held for the one refused."""
    run, fake, asked, _, messages, est = await long_lead(make_run, monkeypatch)
    sampled = fake.sample

    async def refused_once(*args, **kw):
        fake.sample = sampled
        raise llm.Mismatched("bound")

    fake.sample = refused_once
    resp, why, _ = await agentmod._call(run, "lead", messages, est)
    assert resp is not None and why == ""
    assert asked[-2] < in_full(run, messages, est) / 5
    assert asked[-1] == pytest.approx(in_full(run, messages, est))
    assert len(events(run, "thinking_dropped")) == 1

    messages, est = go_on(messages, resp), est + 210
    fake.compact_fails = [llm.Mismatched("bound")]
    compacted, _, _ = await agentmod._compact(run, "lead", messages, est)
    assert compacted is not None and fake.compactions == 2
    assert asked[-1] == pytest.approx(in_full(run, messages, est))
    assert len(events(run, "thinking_dropped")) == 2
    books_balance(run)


OPUS_56 = "claude-opus-5-6"


async def cut_lead(
    make_run, monkeypatch, model: str, left: float, summary: int, stop=False, warm=True, idle=False
):
    """A lead at 199,000 tokens (in the cache, if `warm`) that is compacted, its summary
    `summary` tokens long, with `left` US$ of its own, or before the run's hard stop (`stop`):
    (run, the limits tried, what was reserved, the compaction's answer)."""
    run, fake, asked, _, messages, est = await long_lead(
        make_run, monkeypatch, 199_000, model=model
    )
    if stop:
        run.budget.spent = run.budget.hard_stop - left
    else:
        run.budget.agent_spent["lead"] = run.cfg.lead_budget - left
    if not warm:
        run.last_call.clear()
    fake.summary_tokens = summary
    fake.compact_prompt = 10_000  # costs what reading the 199,000 from the cache does
    del asked[:]
    out = await agentmod._compact(run, "lead", messages, est, leaving=idle)
    assert run.budget.reserved == pytest.approx(0)
    return run, fake.compact_limits, asked, out


async def test_opus_5_6_has_room_for_its_summary_at_once(make_run, monkeypatch):
    """It writes long ones: 16,000 tokens at least, its documentation says. Money that does
    not cover that still makes the compaction, down to the full reply agents are told of."""
    _, limits, asked, (messages, _, _) = await cut_lead(
        make_run, monkeypatch, OPUS_56, 1.50, 15_000
    )
    assert limits == [16_000] and messages is not None and asked[0] < 0.50


async def test_a_compaction_with_little_money_has_a_full_reply_at_least(make_run, monkeypatch):
    _, limits, asked, (messages, _, _) = await cut_lead(make_run, monkeypatch, OPUS_56, 0.40, 800)
    assert 12_000 <= limits[0] < 16_000 and messages is not None and asked[0] <= 0.40


async def test_a_compaction_no_full_reply_of_which_fits_is_refused(make_run, monkeypatch):
    _, limits, _, (messages, _, why) = await cut_lead(make_run, monkeypatch, OPUS_56, 0.30, 800)
    assert limits == [] and messages is None and why == "compact_budget"


@pytest.mark.parametrize("model, first", [(OPUS_56, 16_000), ("claude-sonnet-5-6", 12_000)])
async def test_a_cut_summary_is_asked_again_with_twice_the_room(
    make_run, monkeypatch, model, first
):
    """The try that was cut read the conversation from the cache, so the next is reserved so:
    in full, it would cost more than a lead with US$ 1.50 has."""
    _, limits, asked, (messages, _, _) = await cut_lead(
        make_run, monkeypatch, model, 1.50, first + 5_000
    )
    assert limits == [first, 2 * first] and messages is not None
    assert max(asked) < 1.0


async def test_a_cut_summary_is_asked_again_with_what_the_money_covers(make_run, monkeypatch):
    _, limits, _, (messages, _, _) = await cut_lead(make_run, monkeypatch, OPUS_56, 1.05, 18_000)
    assert limits[0] == 16_000 and 20_000 <= limits[1] < 32_000 and messages is not None


async def test_a_cut_summary_is_not_paid_for_again_at_the_same_room(make_run, monkeypatch):
    run, limits, _, (messages, _, why) = await cut_lead(
        make_run, monkeypatch, OPUS_56, 0.70, 18_000
    )
    assert limits == [16_000] and messages is None and why == "compact_budget"
    assert events(run, "stopped")[-1] == {"reason": "compact_budget"}


async def test_near_the_hard_stop_a_compaction_leaves_room_for_the_others(make_run, monkeypatch):
    """Room beyond a full reply is not worth stopping the run for: with US$ 0.40 before the
    hard stop the lead asks for a full reply only, and a worker's call beside it still fits."""
    run, limits, asked, (messages, _, _) = await cut_lead(
        make_run, monkeypatch, OPUS_56, 0.40, 800, stop=True
    )
    assert limits == [12_000] and messages is not None
    assert 0.40 - asked[0] > 0.017 and not run.budget.hard_stopped


@pytest.mark.parametrize("idle", [False, True])
@pytest.mark.parametrize("left, warm", [(0.60, True), (0.85, True), (2.40, False), (2.60, False)])
async def test_a_second_try_the_hard_stop_leaves_no_room_for_is_not_made(
    make_run, monkeypatch, left, warm, idle
):
    """The lead has money of its own; what is short is the run's. The lead ends as it does
    after a second cut (or stays uncompacted, if idle), and the run is not stopped."""
    run, limits, asked, (messages, _, why) = await cut_lead(
        make_run, monkeypatch, OPUS_56, left, 40_000, stop=True, warm=warm, idle=idle
    )
    assert len(limits) == len(asked) == 1 and 12_000 <= limits[0] <= 16_000
    assert messages is None and why == "context"
    assert not run.budget.hard_stopped and events(run, "hard_stop") == []
    last = events(run, "not_compacted" if idle else "stopped")[-1]
    assert last["reason"] == "compaction_failed"


@pytest.mark.parametrize("left, warm", [(1.50, True), (3.20, False)])
async def test_a_second_try_leaves_a_call_for_each_agent_beside_it(
    make_run, monkeypatch, left, warm
):
    run, limits, asked, (messages, _, _) = await cut_lead(
        make_run, monkeypatch, OPUS_56, left, 18_000, stop=True, warm=warm
    )
    assert limits[0] == 16_000 and limits[1] >= 20_000 and messages is not None
    kept = run.cfg.concurrency * config.worst_call(run.cfg.worker_model, run.cfg.max_tokens)
    assert max(asked) <= left - kept and not run.budget.hard_stopped


async def test_an_agent_its_worst_case_used_to_stop_goes_on_inside_its_cap(make_run):
    """A Sonnet lead with US$ 0.60 and 150,000 tokens of conversation: reserved in full, its
    next call (US$ 0.87 at worst) was refused, though it costs about 0.02. Read from the
    cache, it is made with its whole reply, and the lead stays inside its cap."""
    run, fake = make_run(
        {"lead": lambda messages: "Waiting."}, lead_model="claude-sonnet-5-5", lead_budget=0.60
    )
    fake.prompt["lead"] = 150_000
    messages = lead_said()
    resp, _, _ = await agentmod._call(run, "lead", messages, 3000)
    messages, est = go_on(messages, resp), 150_000 + 200 + 10
    assert in_full(run, messages, est) > run.budget.agent_left("lead")
    resp, why, reply = await agentmod._call(run, "lead", messages, est)
    assert (why, reply) == ("", 12_000)
    assert run.budget.agent_spent["lead"] <= run.cfg.lead_budget
    run.last_call.clear()  # as before: nothing counted on from the cache
    assert (await agentmod._call(run, "lead", go_on(messages, resp), est + 210))[1] == (
        "agent_budget"
    )
    books_balance(run)


async def test_the_planners_five_minute_cache_is_never_counted_on(make_run, monkeypatch):
    """A minute's margin is a couple of the SDK's retries, each waiting what the API asks:
    the planner's next call, a second after its last, is reserved as if nothing were cached."""
    run, fake = make_run(
        {"planner": lambda messages: "Planning."},
        plan_model="claude-sonnet-5-5",
        lead_model="claude-sonnet-5-5",
        run_budget=20,
    )
    fake.prompt["planner"] = 60_000
    asked = reserved(run)
    monkeypatch.setattr(agentmod, "_clock", lambda: 1000.0)  # no time passes
    messages = lead_said()
    resp, _, _ = await agentmod._call(run, "planner", messages, 3000)
    assert resp is not None and "planner" in run.last_call
    messages, est = go_on(messages, resp), 60_000 + 200 + 10
    _, _, reply = await agentmod._call(run, "planner", messages, est)
    ceiling = agentmod._ceiling(run, messages, est)
    assert asked[-1] == pytest.approx(
        llm.worst_case_cost(SONNET, est + agentmod.FRAMING, reply, ceiling)
    )


async def test_a_cache_entry_ages_while_the_machine_is_suspended(make_run, monkeypatch):
    """A lead's machine sleeps 70 minutes between two calls: its cache entry expired, though
    a clock that stops during a suspension (`time.monotonic`) says no time passed."""
    run, fake = make_run(
        {"lead": lambda messages: "Waiting."}, lead_model="claude-sonnet-5-5", run_budget=20
    )
    fake.prompt["lead"] = 60_000
    asked = reserved(run)
    boot, still = [1000.0], time.monotonic()
    clocks = SimpleNamespace(
        time=time.time, monotonic=lambda: still, clock_gettime=lambda _: boot[0], CLOCK_BOOTTIME=7
    )
    monkeypatch.setattr(agentmod, "time", clocks)
    messages = lead_said()
    resp, _, _ = await agentmod._call(run, "lead", messages, 3000)
    messages, est = go_on(messages, resp), 60_000 + 200 + 10
    boot[0] += 70 * 60  # suspended
    await agentmod._call(run, "lead", messages, est)
    assert asked[-1] == pytest.approx(in_full(run, messages, est))


def test_haikus_price_step_multiplies_what_is_read_from_the_cache_too():
    cached = lambda ceiling: llm.worst_case_cost(PRICES, 96_000, 12_000, ceiling, 90_000)  # noqa: E731
    assert cached(101_000) == pytest.approx(5 * cached(0))
    assert cached(0) == pytest.approx((6_000 * 0.2 + 90_000 * 0.01 + 12_000 * 0.5) / 1e6 * 1.2)
