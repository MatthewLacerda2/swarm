"""Sub-teams (a worker splitting its own task) and the planner (a stronger model drafting the plan)."""

from __future__ import annotations

import asyncio

import pytest
from conftest import (
    COLLECTIONS,
    CUT,
    GOAL,
    FakeLLM,
    bash,
    call,
    lead_script,
    task,
    texts_of,
    tool_calls,
    worker,
)

from taskswarm import config, orchestrator, plan, planner, progress, status
from taskswarm import run as runmod
from taskswarm.db import DB

OPUS = "claude-opus-5-5"


def splitter(pieces, summary="The pieces, put together.", early_report=False):
    """A worker that splits its task, waits for the pieces, then hands in the whole."""

    def step(messages):
        last = texts_of(messages[-1])
        said = tool_calls(messages)
        if not said:
            return [call("plan", tasks=pieces)]
        if early_report and len(said) == 1:
            return [call("report", summary="Too early.")]
        if "None of your sub-tasks" in last or "were dropped" in last:
            return [call("report", summary=summary)]
        return "Waiting for my sub-team."

    return step


# --- a worker splits its task -----------------------------------------------------------


async def test_worker_splits_its_task_and_hands_in_the_whole(make_run):
    run, fake = make_run(
        {
            "lead": lead_script(
                GOAL | {"collections": COLLECTIONS, "tasks": [task("big"), task("after", ["big"])]}
            ),
            "big": splitter([task("x"), task("y", ["x"])], early_report=True),
            "big.x": worker(summary="x is done"),
            "big.y": worker(summary="y is done"),
            "after": worker(summary="after is done"),
        }
    )
    assert await orchestrator.execute(run) == "done"
    assert orchestrator.summary(run)["tasks"] == {
        "big": "done",
        "after": "done",
        "big.x": "done",
        "big.y": "done",
    }
    assert run.db.task("big.y")["parent"] == "big" and run.db.task("big")["parent"] is None

    # each piece knows what it is a piece of, who gave it, and that it can't split again
    first = fake.seen["big.y"][0]
    assert "x is done" in first and "piece of: `big`" in first and "given to you by `big`" in first
    assert "can't be split" in first and "You may split it" in fake.seen["big"][0]
    # each piece is reviewed by itself, and the whole is reviewed knowing it was split
    assert {"big.x.review1", "big.y.review1", "big.review1"} <= set(fake.seen)
    assert (
        "# Sub-tasks" in fake.seen["big.review1"][0]
        and "`big.x` (done)" in fake.seen["big.review1"][0]
    )
    # the pieces report to the worker that split the task; the lead only ever sees that worker's report
    big, lead = "\n".join(fake.seen["big"]), "\n".join(fake.seen["lead"])
    assert "Task `big.x` (Task x) passed review" in big and "y is done" in big
    assert "The pieces, put together." in lead and "x is done" not in lead and "big.x" not in lead
    assert "The pieces, put together." in fake.seen["after"][0]
    # it could not hand in while its pieces were open
    assert "Your sub-tasks are still open: big.x, big.y" in big


def test_gates_on_splitting(make_run):
    run, _ = make_run({})
    assert plan.apply(run, GOAL | {"tasks": [task("a"), task("other")]})[0]
    run.db.update_task("a", status="running")

    def refused(inp, needle, owner="a"):
        ok, text = plan.apply(run, inp, owner=owner)
        assert not ok and needle in text, text
        assert run.db.children("a") == []

    refused({"goal": "mine", "tasks": [task("x"), task("y")]}, "only the lead sets the goal")
    refused(
        {"collections": COLLECTIONS, "tasks": [task("x"), task("y")]}, "only the lead sets the goal"
    )
    refused({"tasks": [task("x")]}, "can't be split into one piece")
    refused({"tasks": [task(f"p{i}") for i in range(7)]}, "the limit is 6")
    refused({"tasks": [task("x", ["other"]), task("y")]}, "not one of your tasks")
    refused({"tasks": [task("review1"), task("y")]}, "tasks[0]")

    ok, text = plan.apply(run, {"tasks": [task("x"), task("y", ["x"])]}, owner="a")
    assert ok and "`a.x` pending" in text and "blocked by a.x" in text
    assert progress.ready(run) == ["other", "a.x"]
    # a piece can't be split again, and its names work with or without the owner's prefix
    run.db.update_task("a.x", status="running")
    ok, text = plan.apply(run, {"tasks": [task("deep"), task("deeper")]}, owner="a.x")
    assert not ok and "a piece can't be split again" in text
    ok, text = plan.apply(run, {"cancel": ["a.y"], "tasks": [task("a.z", ["a.x"])]}, owner="a")
    assert (
        ok and run.db.task("a.y")["status"] == "cancelled" and run.db.task("a.z")["parent"] == "a"
    )

    # the lead doesn't manage a worker's pieces, but cancelling the task takes them with it
    ok, text = plan.apply(run, {"cancel": ["a.x"]})
    assert not ok and "you have no task `a.x`" in text
    assert plan.apply(run, {"cancel": ["a"]})[0]
    assert {t["id"]: t["status"] for t in run.db.descendants("a")} == {
        "a.x": "cancelled",
        "a.y": "cancelled",
        "a.z": "cancelled",
    }


def test_no_splitting_when_only_the_lead_may(make_run):
    run, _ = make_run({}, max_depth=1)
    assert plan.apply(run, GOAL | {"tasks": [task("a")]})[0]
    ok, text = plan.apply(run, {"tasks": [task("x"), task("y")]}, owner="a")
    assert not ok and "only the lead splits work" in text


def test_pieces_start_only_while_their_task_is_at_work(make_run):
    run, _ = make_run({})
    assert plan.apply(run, GOAL | {"tasks": [task("a")]})[0]
    run.db.update_task("a", status="running")
    assert plan.apply(run, {"tasks": [task("x"), task("y")]}, owner="a")[0]
    assert progress.ready(run) == ["a.x", "a.y"]
    run.db.update_task("a", status="reviewing")
    assert progress.ready(run) == []


async def test_a_failed_task_takes_its_pieces_with_it(make_run):
    no = [[call("verdict", result="fail", findings="The whole does not hold together at all.")]]
    run, fake = make_run(
        {
            "lead": lead_script(GOAL | {"tasks": [task("big")]}),
            # hands in before a slow piece is cancelled: cancel it, hand in, fail review
            "big": lambda messages: (
                [call("plan", tasks=[task("x"), task("slow", ["x"])])]
                if not tool_calls(messages)
                else [
                    call("plan", cancel=["slow"], tasks=[task("z"), task("w", ["z"])]),
                ]
                if len(tool_calls(messages)) == 1 and "passed review" in texts_of(messages[-1])
                else [call("report", summary="Handed in with pieces missing.")]
                if "passed review" in texts_of(messages[-1])
                or "did not pass" in texts_of(messages[-1])
                else "Waiting."
            ),
            "big.x": worker(),
            "big.z": worker(),
            "big.w": worker(),
            "big.review1": no,
            "big.review2": no,
        },
        max_attempts=1,
    )
    assert await orchestrator.execute(run) == "done"
    tasks = orchestrator.summary(run)["tasks"]
    assert tasks["big"] == "failed" and tasks["big.slow"] == "cancelled"
    assert all(s in ("done", "cancelled") for t, s in tasks.items() if t != "big")
    assert "big.slow" not in fake.seen
    assert any("Task `big` (Task big) failed" in t for t in fake.seen["lead"])


async def test_a_sub_team_spends_its_task_budget(make_run):
    # every call costs about US$ 0.01; the task and everything under it may spend 0.035
    run, fake = make_run(
        {
            "lead": lead_script(GOAL | {"tasks": [task("big"), task("other")]}),
            "big": splitter([task("x"), task("y"), task("z")]),
            "big.x": worker(),
            "big.y": worker(),
            "big.z": worker(),
            "other": worker(),
        },
        output_tokens=20_000,
        task_budget=0.035,
        agent_budget=1.0,
        lead_budget=1.0,
        run_budget=5.0,
    )
    assert await orchestrator.execute(run) == "done"
    assert run.db.task("big")["status"] == "failed" and run.db.task("other")["status"] == "done"
    # each call fits what the task has settled; calls in flight at once may pass it together
    assert run.db.tree_spent("big") < 0.035 + 0.011
    assert any(
        "not enough of the task's budget left for another call" in (t["findings"] or "")
        for t in run.db.tasks()
    )
    assert all(t["status"] in ("failed", "cancelled", "done") for t in run.db.descendants("big"))


async def test_hard_stop_with_a_waiting_worker_pauses_and_resumes(make_run):
    scripts = {
        "lead": lead_script(GOAL | {"tasks": [task("big")]}),
        "big": splitter([task("x"), task("y", ["x"])]),
        "big.x": worker(),
        "big.y": worker(),
    }
    run, _ = make_run(
        scripts, output_tokens=20_000, max_tokens=20_000, run_budget=0.05, hard_stop_ratio=1.2
    )
    assert await asyncio.wait_for(orchestrator.execute(run), 30) == "paused"
    assert run.db.task("big")["status"] == "running"
    run.db.conn.close()

    cfg = config.RunConfig(**(run.cfg.to_dict() | {"run_budget": 5.0}))
    db = DB(cfg.run_dir / "run.db")
    db.set_meta("config", cfg.to_dict())
    db.conn.close()
    run2 = runmod.open_run(cfg, FakeLLM(scripts))
    assert await asyncio.wait_for(orchestrator.execute(run2), 30) == "done"
    assert run2.db.task("big")["status"] == "done"
    run2.db.conn.close()


async def test_wind_down_drops_pieces_that_never_started(make_run):
    run, fake = make_run(
        {
            "lead": lead_script(GOAL | {"tasks": [task("big")]}),
            "big": splitter([task("x"), task("y", ["x"]), task("z", ["y"])]),
            "big.x": worker(),
            "big.y": worker(),
            "big.z": worker(),
        },
        output_tokens=20_000,
        run_budget=0.045,
        hard_stop_ratio=5.0,
        task_budget=5.0,
    )
    assert await asyncio.wait_for(orchestrator.execute(run), 30) in ("done", "done_unverified")
    assert run.db.task("big.z")["status"] == "cancelled" and "big.z" not in fake.seen
    assert any("were dropped" in t for t in fake.seen["big"])
    ok, text = plan.apply(run, {"tasks": [task("late")]})
    assert not ok and "budget is used up" in text


# --- the planner -------------------------------------------------------------------------


async def test_a_stronger_model_drafts_the_plan(make_run):
    run, fake = make_run(
        {
            "planner": [
                [call("report", summary="I will do it all myself.")],
                [
                    call(
                        "plan",
                        **(
                            GOAL
                            | {"collections": COLLECTIONS, "tasks": [task("a"), task("b", ["a"])]}
                        ),
                    )
                ],
            ],
            "lead": lead_script(None),
            "a": worker(),
            "b": worker(),
        },
        plan_model=OPUS,
    )
    assert await orchestrator.execute(run) == "done"
    assert (
        fake.models["planner"] == OPUS
        and fake.models["lead"] == fake.models["a"] == "claude-haiku-5-5"
    )
    assert run.db.agent("planner")["role"] == "planner"
    # the planner only plans, and its calls are billed at its own prices
    assert "`report` is not for your role (planner)" in "\n".join(fake.seen["planner"])
    assert fake.calls.count("planner") == 2
    per_call = (500 * 4.00 + 2500 * 0.20 + 200 * 20.00) / 1e6
    assert run.db.agent("planner")["spent"] == pytest.approx(2 * per_call)
    # the lead starts with the plan in hand and never has to write one
    first = fake.seen["lead"][0]
    assert "The planner drafted this plan" in first and "## `b`: Task b (after a)" in first
    assert "Open three stored records" in first and "`companies`" in first
    assert orchestrator.summary(run)["tasks"] == {"a": "done", "b": "done"}


def planned(**over) -> list[dict]:
    """A planner's `plan` call: two tasks, the second's brief as fleet-3's was unless given."""
    return [call("plan", **(GOAL | {"tasks": [task("a"), task("b", ["a"], **over)]}))]


SHORT = {"brief": "Same as a for hubs with posicao 6-10."}  # refused: too short to stand alone


async def test_the_planner_fixes_a_refused_plan_and_is_told_its_limits(make_run):
    # fleet-3's shape: a look at the data, a reply cut while thinking, a plan the gates refuse
    run, fake = make_run(
        {
            "planner": [[bash("ls /task")], CUT, planned(**SHORT), planned()],
            "lead": lead_script(None),
            "a": worker(),
            "b": worker(),
        },
        plan_model=OPUS,
    )
    assert await orchestrator.execute(run) == "done"
    first, seen = fake.seen["planner"][0], "\n".join(fake.seen["planner"])
    assert "You have 20 model calls and US$ 0.80 to set the plan" in first
    assert "at most 24,000 tokens, your thinking included (the team's are 12,000" in first
    assert "US$" not in first.split("to set the plan")[1] and "the run stops there" in first
    assert fake.max_tokens["planner"] == 24_000 and fake.max_tokens["lead"] == 12_000
    assert "Your reply hit the 24,000-token limit before you did anything" in seen
    assert "task `b`: the brief is too short" in seen
    assert "The planner drafted this plan" in fake.seen["lead"][0]
    assert run.db.task("b")["brief"] == task("b")["brief"]


def test_a_planner_on_the_teams_limit_is_not_told_a_difference(make_run):
    run, _ = make_run({}, plan_model=OPUS, plan_max_tokens=12_000)
    first = planner.planner_first(run)
    assert "at most 12,000 tokens, your thinking included. A `plan` call" in first
    assert "the team's are" not in first


async def test_a_run_given_a_planner_stops_without_its_plan_and_resumes(make_run):
    scripts = {
        "planner": [[bash("ls /task")], CUT, planned(**SHORT), planned()],
        "lead": lead_script(None),
        "a": worker(),
        "b": worker(),
    }
    run, fake = make_run(scripts, plan_model=OPUS, plan_max_calls=3)
    assert await orchestrator.execute(run) == "failed"
    # no lead, no task, nothing handed to anyone: the run says why and keeps its folder
    assert run.db.find_agent("lead") is None and "lead" not in fake.calls
    assert run.db.tasks() == [] and run.db.get_meta("goal") is None
    reason = run.db.get_meta("status_reason")
    assert "the planner ended without a plan the gates accepted" in reason
    assert "it used all its calls (plan_max_calls)" in reason and "task-swarm resume t" in reason
    readme = (run.cfg.run_dir / "README.md").read_text()
    no_plan = "the planner claude-opus-5-5, no plan accepted from it"
    assert reason in readme and f"{no_plan}, lead" in readme
    shown = status.render("t")
    assert "The planner claude-opus-5-5, no plan accepted from it: 3 calls" in shown
    assert "drafted" not in readme + shown
    spent = run.db.agent("planner")["spent"]
    run.db.conn.close()

    # `resume` gives the planner another turn: its calls counted anew, its money not, and it
    # is told its limits as they are now (here a shorter reply), not as its first message said
    cfg = config.RunConfig.from_dict(run.cfg.to_dict() | {"plan_max_tokens": 16_000})
    db = DB(cfg.run_dir / "run.db")
    db.set_meta("config", cfg.to_dict())  # as `resume --set` stores it
    db.conn.close()
    fake2 = FakeLLM(scripts)
    run2 = runmod.open_run(cfg, fake2)
    assert await orchestrator.execute(run2) == "done"
    told = fake2.seen["planner"][0]
    assert fake2.calls.count("planner") == 1 and "The run was stopped and has resumed" in told
    assert "at most 16,000 tokens, your thinking included (the team's are 12,000" in told
    assert f"You have 3 model calls and US$ 0.80 in all, of which US$ {spent:.2f} is spent" in told
    assert fake2.max_tokens["planner"] == 16_000
    assert run2.db.get_meta("status_reason") == ""
    assert "The planner drafted this plan" in fake2.seen["lead"][0]
    assert orchestrator.summary(run2)["tasks"] == {"a": "done", "b": "done"}
    assert "Plan drafted by the planner claude-opus-5-5: 4 calls" in status.render("t")
    readme = (run2.cfg.run_dir / "README.md").read_text()
    assert "plan drafted by the planner claude-opus-5-5, lead" in readme
    run2.db.conn.close()


async def test_a_resumed_planner_that_no_longer_fits_stops_the_run(make_run):
    scripts = {
        "planner": [CUT, planned()],
        "lead": lead_script(GOAL | {"tasks": [task("x")]}),
        "a": worker(),
        "b": worker(),
    }
    run, _ = make_run(scripts, plan_model=OPUS, plan_max_calls=1)
    assert await orchestrator.execute(run) == "failed"
    run.db.conn.close()

    # resumed with longer replies, one Opus call no longer fits planner_budget: the lead never plans alone
    for change in ({"plan_max_tokens": 32_000}, {"run_budget": 1.9}):
        cfg = config.RunConfig.from_dict(run.cfg.to_dict() | change)
        db = DB(cfg.run_dir / "run.db")
        db.set_meta("config", cfg.to_dict())  # as `resume --set` stores it
        db.conn.close()
        fake = FakeLLM(scripts)
        resumed = runmod.open_run(cfg, fake)
        assert await orchestrator.execute(resumed) == "failed"
        assert fake.calls == [] and resumed.db.find_agent("lead") is None
        reason = resumed.db.get_meta("status_reason")
        assert reason.startswith(
            "the run has no plan yet and its planner was not called again: one of its calls can cost "
            "up to US$ "
        )
        refused = resumed.db.one("SELECT detail FROM events WHERE kind = 'planner_refused'")
        assert refused is not None and "worst_call" in refused["detail"]
        assert (
            "gives the planner another turn once one of its calls fits: lower plan_max_tokens"
            in reason
        )
        assert not resumed.db.get_meta("planner_done")
        resumed.db.conn.close()


async def test_a_planner_removed_on_resume_is_not_credited_with_the_leads_plan(make_run):
    scripts = {
        "planner": [CUT],
        "lead": lead_script(GOAL | {"tasks": [task("a")]}),
        "a": worker(),
    }
    run, _ = make_run(scripts, plan_model=OPUS, plan_max_calls=1)
    assert await orchestrator.execute(run) == "failed"
    run.db.conn.close()
    # resumed with no planner of its own, as the user may: the lead plans, and gets no credit taken
    for plan_model in ("", "claude-haiku-5-5"):
        cfg = config.RunConfig.from_dict(run.cfg.to_dict() | {"plan_model": plan_model})
        db = DB(cfg.run_dir / "run.db")
        db.set_meta("config", cfg.to_dict())
        db.conn.close()
        resumed = runmod.open_run(cfg, FakeLLM(scripts))
        assert await orchestrator.execute(resumed) in ("done", "done_unverified")
        readme = (cfg.run_dir / "README.md").read_text()
        assert "the planner, no plan accepted from it, lead" in readme
        assert "The planner, no plan accepted from it: 1 calls" in status.render("t")
        assert "drafted by" not in readme
        resumed.db.conn.close()


async def test_a_plan_accepted_just_before_a_kill_is_the_planners_on_resume(make_run):
    # killed after the gates accepted the planner's plan, before its turn was settled: the
    # acceptance was written with the plan, so the resumed run goes to the lead, not the planner
    scripts = {
        "planner": [[bash("ls /task")]],
        "lead": lead_script(None),
        "a": worker(),
        "b": worker(),
    }
    run, fake = make_run(scripts, plan_model="claude-sonnet-5-5")
    run.db.add_agent("planner", "planner")
    ok, text = plan.apply(run, GOAL | {"tasks": [task("a"), task("b", ["a"])]}, planner=OPUS)
    assert ok, text
    assert await orchestrator.execute(run) == "done"
    assert "planner" not in fake.calls and "The planner drafted this plan" in fake.seen["lead"][0]
    # credited to the model that ran, whatever the run is set to now
    assert (
        "plan drafted by the planner claude-opus-5-5, lead"
        in (run.cfg.run_dir / "README.md").read_text()
    )


async def test_a_resumed_planner_whose_money_is_spent_is_not_called(make_run):
    scripts = {"planner": [[bash("ls /task")]] * 5, "lead": lead_script(None)}
    run, fake = make_run(
        scripts, plan_model=OPUS, output_tokens=20_000, run_budget=5.0, planner_budget=0.8
    )
    assert await orchestrator.execute(run) == "failed"
    assert "it has not enough money left for another call (planner_budget)" in run.db.get_meta(
        "status_reason"
    )
    assert run.budget.agent_spent["planner"] <= 0.8  # its last calls were shortened, then refused
    run.db.conn.close()
    fake2 = FakeLLM(scripts)
    resumed = runmod.open_run(config.RunConfig.from_dict(run.cfg.to_dict()), fake2)
    assert await orchestrator.execute(resumed) == "failed"
    assert fake2.calls == [] and resumed.db.find_agent("lead") is None
    reason = resumed.db.get_meta("status_reason")
    assert (
        "what is left of planner_budget (US$ 0.13 of 0.80) is less than one of its calls can cost at "
        "full length (US$ 0.65), so it could make only shortened replies, or none" in reason
    )
    assert "once one of its calls fits at full length: raise planner_budget" in reason
    assert resumed.db.one("SELECT 1 FROM events WHERE kind = 'planner_refused'")
    resumed.db.conn.close()


def test_a_planner_is_not_told_a_spend_that_rounds_to_nothing(make_run):
    run, _ = make_run({}, plan_model=OPUS)
    run.budget.agent_spent["planner"] = 0.004
    assert "of which" not in planner.planner_resumed(run)
    run.budget.agent_spent["planner"] = 0.3
    assert "US$ 0.80 in all, of which US$ 0.30 is spent," in planner.planner_resumed(run)


async def test_a_planner_that_never_plans_stops_the_run(make_run):
    run, fake = make_run(
        {
            "planner": ["Let me think.", "Still thinking.", "Hm."],
            "lead": lead_script(GOAL | {"tasks": [task("a")]}),
        },
        plan_model=OPUS,
    )
    assert await orchestrator.execute(run) == "failed"
    assert "lead" not in fake.calls
    assert "it stopped without calling `plan`" in run.db.get_meta("status_reason")
    assert (
        sum(
            "ended your turn without handing in" in t and "`plan`" in t
            for t in fake.seen["planner"]
        )
        == 2
    )


async def test_a_planner_that_crashes_stops_the_run(make_run, monkeypatch):
    async def crash(run, agent, text="", closed=False):
        raise RuntimeError("boom")

    monkeypatch.setattr(orchestrator, "run_agent", crash)
    run, fake = make_run({"lead": lead_script(GOAL | {"tasks": [task("a")]})}, plan_model=OPUS)
    assert await orchestrator.execute(run) == "failed"
    assert "lead" not in fake.calls and run.db.find_agent("lead") is None
    assert "its turn crashed: RuntimeError('boom')" in run.db.get_meta("status_reason")


async def test_no_planner_when_the_budget_is_too_small(make_run):
    run, fake = make_run(
        {"lead": lead_script(GOAL | {"tasks": [task("a")]}), "a": worker()},
        plan_model=OPUS,
        run_budget=0.50,
    )
    assert await orchestrator.execute(run) == "done"
    assert run.db.find_agent("planner") is None and "planner" not in fake.seen
    assert run.db.one("SELECT 1 FROM events WHERE kind = 'planner_skipped'")


def test_every_priced_model_has_sane_prices():
    for name, p in config.MODELS.items():
        assert p.cache_write_5m == pytest.approx(
            1.25 * p.input
        ) and p.cache_write_1h == pytest.approx(2 * p.input), name
        assert p.cache_read < p.input < p.output, name


# --- waiting -----------------------------------------------------------------------------


async def test_an_owner_cannot_wait_inside_a_command(make_run):
    def react(last):
        if "Plan saved" in last:
            return [
                bash("sleep 120; cat /task/store/schema.json"),
                bash("python3 -c 'import time; time.sleep(60)'"),
                bash("sleep 2; echo a short pause is fine"),
            ]

    def splitting(messages):
        if "Plan saved" in texts_of(messages[-1]):
            return [bash("sleep 90")]
        return splitter([task("x"), task("y")])(messages)

    run, fake = make_run(
        {
            "lead": lead_script(GOAL | {"tasks": [task("big"), task("plain")]}, react=react),
            "big": splitting,
            "big.x": worker(),
            "big.y": worker(),
            "plain": [
                [bash("sleep 16; echo a worker with nothing under it may sleep")],
                [call("report", summary="ok")],
            ],
        }
    )
    assert await asyncio.wait_for(orchestrator.execute(run), 60) == "done"
    lead, big = "\n".join(fake.seen["lead"]), "\n".join(fake.seen["big"])
    assert "this command sleeps 120 seconds while you have tasks open (big, plain)" in lead
    assert "this command sleeps 60 seconds" in lead and "a short pause is fine" in lead
    assert "this command sleeps 90 seconds while you have tasks open (big.x, big.y)" in big
    assert "may sleep" in "\n".join(fake.seen["plain"])


# --- a plan the user gives with the task ----------------------------------------------------


async def test_a_given_plan_skips_the_planner_and_goes_through_the_same_gates(make_run):
    from taskswarm import status

    first, fake1 = make_run(
        {
            "planner": [
                [
                    call(
                        "plan",
                        **GOAL,
                        collections=COLLECTIONS,
                        tasks=[task("find"), task("check", ["find"])],
                    )
                ]
            ],
            "lead": lead_script(None),
            "find": worker(summary="found"),
            "check": worker(summary="checked"),
        },
        run_id="first",
        plan_model=OPUS,
        run_budget=5.0,
    )
    assert await orchestrator.execute(first) == "done"
    exported = status.first_plan("first")
    assert [t["id"] for t in exported["tasks"]] == ["find", "check"] and exported["goal"] == GOAL[
        "goal"
    ]

    # the same plan, handed to a new run: no planner call, although a planner is set and would fit
    run, fake = make_run(
        {
            "lead": lead_script(None),
            "find": worker(summary="found"),
            "check": worker(summary="checked"),
        },
        run_id="second",
        plan_model=OPUS,
        run_budget=5.0,
    )
    ok, text = plan.give(run, exported)
    assert ok, text
    assert await orchestrator.execute(run) == "done"
    assert "planner" not in fake.calls and "planner" in fake1.calls
    lead = fake.seen["lead"][0]
    assert (
        "The user gave this plan with the task" in lead
        and "## `check`: Task check (after find)" in lead
    )
    assert orchestrator.summary(run)["tasks"] == {"find": "done", "check": "done"}


def test_a_given_plan_that_breaks_a_gate_is_refused_whole(make_run):
    """With every problem named, and nothing of it kept."""
    bad, _ = make_run({}, run_id="third")
    ok, text = plan.give(
        bad, GOAL | {"tasks": [task("a", ["missing"]), task("b", brief="too short")]}
    )
    assert not ok and "missing" in text and "brief" in text
    assert bad.db.tasks() == [] and bad.db.get_meta("plan_from") is None
    assert plan.give(bad, ["not", "a", "plan"])[0] is False
