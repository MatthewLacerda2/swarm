"""The compaction owed to an agent that went idle (leaving.py): when it is made, that no
step of a run waits for it, and what a run killed during it resumes to. Scripted runs; no
API calls."""

from __future__ import annotations

import asyncio
import json
import sqlite3

from conftest import GOAL, call, lead_script, task, texts_of

from swarm import agent as agentmod
from swarm import config, leaving, llm, orchestrator, prompts
from swarm import run as runmod

SONNET = config.MODELS["claude-sonnet-5-5"]
FOUND = "Opened the output and checked it against the brief."


def events(run, kind: str) -> list[dict]:
    rows = run.db.execute("SELECT detail FROM events WHERE kind = ?", (kind,)).fetchall()
    return [json.loads(r["detail"]) for r in rows]


def lone_lead(make_run, lead_budget: float, script=None):
    """A Sonnet lead that ends its turn at 150,000 tokens, outside a run's schedule."""
    run, fake = make_run(
        {"lead": script or (lambda messages: "Waiting.")},
        lead_model="claude-sonnet-5-5",
        run_budget=20,
        lead_budget=lead_budget,
    )
    run.db.add_agent("lead", "lead")
    fake.prompt["lead"] = 150_000
    return run, fake


async def short_lead(make_run, monkeypatch):
    """A Sonnet lead with US$ 0.25 of its 0.60 left that ended its turn at 150,000 tokens
    and was compacted for it: (run, fake, its clock)."""
    run, fake = lone_lead(make_run, 0.60)
    run.budget.agent_spent["lead"] = 0.35
    fake.compact_prompt = 7_500  # costs what reading the 150,000 from the cache does
    boot = [1000.0]
    monkeypatch.setattr(agentmod, "_clock", lambda: boot[0])
    first = prompts.identity(run, "lead", "lead")
    assert (await agentmod.run_agent(run, "lead", first)).kind == "idle"
    await leaving.pending(run)
    return run, fake, boot


def team(make_run, scripts: dict, **cfg):
    """A Sonnet lead and Sonnet workers on one task `a`."""
    return make_run(
        {"lead": lead_script(GOAL | {"tasks": [task("a")]}), **scripts},
        lead_model="claude-sonnet-5-5",
        worker_model="claude-sonnet-5-5",
        run_budget=20,
        lead_budget=6,
        agent_budget=2,
        **cfg,
    )


async def test_a_lead_past_half_its_cap_is_compacted_before_it_waits(make_run, monkeypatch):
    """Woken an hour later, the lead would read its 150,000 tokens at the cache-write price,
    which its money does not cover: so it is compacted as it goes idle, read from the
    cache, and goes on."""
    run, fake, boot = await short_lead(make_run, monkeypatch)
    cold = llm.worst_case_cost(SONNET, 150_000 + agentmod.FRAMING, 12_000, 150_000)
    assert cold > run.budget.agent_left("lead")  # what waking at 150,000 would have cost
    assert [e["before"] for e in events(run, "compacted")] == [150_200]

    fake.prompt["lead"] = 5000
    boot[0] += 70 * 60
    assert (await agentmod.run_agent(run, "lead", "Task a is done.")).kind == "idle"
    assert "was compacted" in fake.seen["lead"][-1] and events(run, "stopped") == []
    assert run.budget.agent_spent["lead"] <= run.cfg.lead_budget


async def test_a_lead_with_money_enough_keeps_its_memory_unless_the_run_is_near_its_end(
    make_run,
):
    """With US$ 6 of its own a lead at 150,000 tokens can be woken cold (US$ 0.93 at worst):
    not compacted. With 0.50 left before the run's hard stop it could not: compacted.
    What calls in flight hold is not counted (`hard_stop - spent`)."""
    run, _ = lone_lead(make_run, 6)
    run.budget.reserved = run.budget.hard_stop - run.budget.spent - 0.5  # others in flight
    assert not leaving.owed(run, "lead", 150_200)
    run.budget.reserved = 0

    def lead(messages):
        run.budget.spent = run.budget.hard_stop - 0.50
        return "Waiting."

    run.llm.scripts["lead"] = lead
    assert (
        await agentmod.run_agent(run, "lead", prompts.identity(run, "lead", "lead"))
    ).kind == "idle"
    await leaving.pending(run)
    assert [e["before"] for e in events(run, "compacted")] == [150_200]
    assert not run.budget.hard_stopped


async def test_a_compaction_as_an_agent_goes_idle_never_stops_the_run(make_run):
    """Near the hard stop, the compaction a lead short of money is owed does not fit: it is
    left out, and the run is not stopped for it."""
    run, fake = lone_lead(make_run, 0.60)
    run.budget.agent_spent["lead"] = 0.35

    def lead(messages):
        run.budget.spent = run.budget.hard_stop - 0.10  # the others spent the rest meanwhile
        return "Waiting."

    fake.scripts["lead"] = lead
    assert (
        await agentmod.run_agent(run, "lead", prompts.identity(run, "lead", "lead"))
    ).kind == "idle"
    await leaving.pending(run)
    assert [e["reason"] for e in events(run, "not_compacted")] == ["hard_stop"]
    assert not run.budget.hard_stopped and events(run, "hard_stop") == []
    assert run.db.history("lead")[-1]["role"] == "assistant"  # nothing of it was stored


async def test_a_resumed_agent_compacted_as_it_went_idle_is_told_its_memory_once(
    make_run, monkeypatch
):
    run, fake, _ = await short_lead(make_run, monkeypatch)
    fake.prompt["lead"] = 5000
    again = runmod.open_run(run.cfg, fake)
    await agentmod.run_agent(again, "lead")
    assert fake.seen["lead"][-1].count("Your conversation is compacted at about") == 1
    again.db.conn.close()


async def test_a_sub_team_whose_task_budget_is_nearly_spent_goes_on_past_where_it_compacted(
    make_run,
):
    """A Sonnet worker at 150,000 tokens with US$ 0.12 of its task's money left: compacted at
    85,000 it would have been stopped (a compaction never has less than a full reply, and reserves more than
    that). It goes on with shorter replies and hands in; the compaction it is owed then,
    which the task's money does not cover, is left out and stops nothing."""
    workers = {"a": 0}

    def worker_a(messages):
        workers["a"] += 1
        if workers["a"] == 1:
            fake.prompt["a"] = 150_000
            left = run.cfg.task_budget - run.db.tree_spent("a")
            run.db.execute("UPDATE agents SET spent = spent + ? WHERE id = 'a'", (left - 0.12,))
            return "Reading what I found."
        return [call("report", summary="Done.")]

    run, fake = team(make_run, {"a": worker_a})
    assert await orchestrator.execute(run) == "done"
    at_85k = llm.worst_case_cost(SONNET, 85_000 + agentmod.FRAMING, 12_000, 0, 83_000)
    assert at_85k > 0.12
    assert "end your turn or hand in with more than 85,000 (Limits" in fake.seen["a"][0]
    assert [e["reason"] for e in events(run, "not_compacted")] == ["compact_task_budget"]
    assert [e for e in events(run, "stopped") if "reason" in e] == []
    assert events(run, "compacted") == []


async def test_a_review_starts_without_waiting_for_the_workers_compaction(make_run):
    """A worker reports at 150,000 tokens: its compaction holds up nothing, and the run
    says what it spent only once every compaction is settled, the final reviewer's
    after its pass included."""
    reviewed = asyncio.Event()

    def reviewer(messages):
        reviewed.set()
        return [call("verdict", result="pass", findings=FOUND)]

    def worker_a(messages):
        fake.prompt["a"] = 150_000
        return [call("report", summary="Done.")]

    run, fake = team(make_run, {"a": worker_a, "a.review1": reviewer}, task_budget=4)
    fake.prompt["final.review1"] = 120_000
    compact, waited = fake.compact, []

    async def after_the_review(system, messages, *args, **kw):
        if fake.who(messages) == "a":
            await asyncio.wait_for(reviewed.wait(), 5)  # never set if the review waited
            waited.append("a")
        return await compact(system, messages, *args, **kw)

    fake.compact = after_the_review
    assert await orchestrator.execute(run) == "done"
    assert waited == ["a"]
    compacted = run.db.all("SELECT agent, id FROM events WHERE kind = 'compacted'")
    assert sorted(r["agent"] for r in compacted) == ["a", "final.review1"]
    end = run.db.value("SELECT MAX(id) FROM events WHERE kind = 'stopped'")
    assert all(r["id"] < end for r in compacted)


async def test_a_run_killed_during_a_reviewers_compaction_gives_the_worker_its_findings(
    make_run,
):
    """The run is killed as the reviewer that failed the work is compacted: resumed, the
    worker has the findings, and the same reviewer passes the rework."""
    verdicts, given, snapshot = [], [], sqlite3.connect(":memory:")

    def reviewer(messages):
        fake.prompt["a.review1"] = 120_000
        verdicts.append("pass" if verdicts else "fail")
        return [call("verdict", result=verdicts[-1], findings=FOUND)]

    def worker_a(messages):
        given.append(any("did not pass your work" in texts_of(m) for m in messages))
        return [call("report", summary="Done.")]

    run, fake = team(make_run, {"a": worker_a, "a.review1": reviewer}, task_budget=4)
    compact = fake.compact

    async def killed_here(system, messages, *args, **kw):
        if fake.who(messages) == "a.review1" and verdicts == ["fail"]:
            run.db.conn.backup(snapshot)  # the run folder as a power cut leaves it
        return await compact(system, messages, *args, **kw)

    sample = fake.sample

    async def as_the_api_does(*args, **kw):
        await asyncio.sleep(0)  # a call waits for its answer, and the compaction starts
        return await sample(*args, **kw)

    fake.compact, fake.sample = killed_here, as_the_api_does
    assert await orchestrator.execute(run) == "done"
    run.db.conn.close()
    for wal in run.cfg.run_dir.glob("run.db-*"):
        wal.unlink()
    with sqlite3.connect(run.cfg.run_dir / "run.db") as restored:
        snapshot.backup(restored)
    again = runmod.open_run(run.cfg, fake)
    given.clear()
    assert await orchestrator.execute(again) == "done"
    again.db.conn.close()
    assert given == [True] and verdicts == ["fail", "pass", "pass"]


async def test_a_compaction_that_crashes_leaves_its_trace(make_run, monkeypatch):
    """Nothing awaits it to see an error, so it records one itself, as a job's is."""
    run, _ = lone_lead(make_run, 0.60)
    run.budget.agent_spent["lead"] = 0.35

    async def broken(*args, **kw):
        raise RuntimeError("disk I/O error")

    monkeypatch.setattr(leaving, "_compact", broken)
    first = prompts.identity(run, "lead", "lead")
    assert (await agentmod.run_agent(run, "lead", first)).kind == "idle"
    await leaving.pending(run)
    assert events(run, "crash") == ["RuntimeError('disk I/O error')"]
