"""Who runs on what, who may hand work to whom, and who may change a task."""

from __future__ import annotations

import json
from typing import Any

import pytest
from conftest import GOAL, call, lead_script, task, texts_of, tool_calls, worker

from swarm import __main__ as swarm_main
from swarm import agent as agentmod
from swarm import config, confinement, orchestrator, plan, progress, prompts, status
from swarm import run as runmod
from swarm.__main__ import main

HAIKU, SONNET_55, SONNET, OPUS_55, OPUS, FABLE = config.RANK


def test_names():
    assert config.resolve_model("Opus") == OPUS and config.resolve_model("none") == ""
    assert config.resolve_model("sonnet") == SONNET == "claude-sonnet-5-6"
    assert config.resolve_model("claude-sonnet-5-5") == SONNET_55
    assert config.resolve_model("opus") == OPUS == "claude-opus-5-6"
    assert config.resolve_model("claude-opus-5-5") == OPUS_55
    assert config.short(OPUS) == "opus" and config.short(OPUS_55) == OPUS_55
    assert config.short(SONNET) == "sonnet" and config.short(SONNET_55) == SONNET_55


def test_every_ranked_model_is_priced_and_every_short_name_is_ranked():
    assert set(config.RANK) == set(config.MODELS)
    assert set(config.ALIASES.values()) - {""} <= set(config.RANK)
    # each 5.6 costs what the 5.5 before it does
    assert config.worst_call(OPUS, 12_000) == config.worst_call(OPUS_55, 12_000)
    assert config.prices(OPUS).cache_read == config.prices(OPUS_55).cache_read
    assert config.prices(SONNET) == config.prices(SONNET_55)


def test_defaults_are_opus_plans_haiku_works():
    cfg = config.RunConfig(run_id="x")
    assert (cfg.plan_model, cfg.lead_model, cfg.worker_model) == (OPUS_55, HAIKU, HAIKU)
    assert cfg.problems() == [] and cfg.block_lan


@pytest.mark.parametrize(
    "planner, lead, worker, needle",
    [
        (
            OPUS,
            HAIKU,
            SONNET,
            "a claude-haiku-5-5 lead can't hand work to claude-sonnet-5-6 workers",
        ),
        (
            OPUS,
            SONNET_55,
            SONNET,
            "a claude-sonnet-5-5 lead can't hand work to claude-sonnet-5-6 workers",
        ),
        (
            SONNET,
            OPUS,
            HAIKU,
            "a claude-sonnet-5-6 planner can't hand its plan to a claude-opus-5-6 lead",
        ),
        (
            OPUS_55,
            OPUS,
            HAIKU,
            "a claude-opus-5-5 planner can't hand its plan to a claude-opus-5-6 lead",
        ),
        ("", OPUS_55, OPUS, "can't hand work to claude-opus-5-6 workers"),
        ("", HAIKU, OPUS, "can't hand work to claude-opus-5-6 workers"),
        (OPUS, "gpt-9", HAIKU, "the lead's model 'gpt-9' has no prices"),
    ],
)
def test_no_one_hands_work_to_a_stronger_model(planner, lead, worker, needle):
    cfg = config.RunConfig(
        run_id="x",
        plan_model=planner,
        lead_model=lead,
        worker_model=worker,
        lead_budget=50,
        agent_budget=50,
    )
    assert any(needle in p for p in cfg.problems()), cfg.problems()


@pytest.mark.parametrize(
    "planner, lead, worker",
    [
        (OPUS, HAIKU, HAIKU),
        (OPUS, OPUS, HAIKU),
        (FABLE, OPUS, SONNET),
        (OPUS_55, SONNET, HAIKU),
        (OPUS, OPUS_55, HAIKU),
        ("", SONNET, SONNET),
        (OPUS, SONNET, HAIKU),
        ("", SONNET, SONNET_55),
        (OPUS, SONNET_55, HAIKU),
        (OPUS, OPUS, OPUS),
    ],
)
def test_equal_or_below_is_fine(planner, lead, worker):
    cfg = config.RunConfig(
        run_id="x",
        plan_model=planner,
        lead_model=lead,
        worker_model=worker,
        lead_budget=50,
        agent_budget=50,
    )
    assert cfg.problems() == []


def test_caps_must_fit_the_models_and_grow_with_the_budget():
    cfg = config.RunConfig(run_id="x", plan_model=OPUS, worker_model=OPUS, lead_model=OPUS)
    problems = "\n".join(cfg.problems())
    assert "agent_budget is US$ 0.40, too little for a claude-opus-5-6 worker" in problems
    assert "lead_budget is US$ 0.60" in problems and "raise --budget" in problems
    cfg.scale_caps(10 / cfg.run_budget)
    cfg.run_budget = 10
    assert (cfg.lead_budget, cfg.agent_budget, cfg.task_budget, cfg.planner_budget) == (
        3.0,
        2.0,
        5.0,
        4.0,
    )
    assert cfg.problems() == []


def test_a_run_that_breaks_the_rule_does_not_start(make_run):
    with pytest.raises(SystemExit) as e:
        make_run({}, lead_model=HAIKU, worker_model=OPUS, agent_budget=50)
    assert "This run can't start" in str(e.value) and "stronger model" in str(e.value)
    assert not (config.RUNS_ROOT / "t").exists()


def test_cli_refuses_before_spending(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setattr(config, "read_api_key", lambda: "not-a-key")
    monkeypatch.setattr(confinement, "dns_problem", lambda: None)  # whatever this host's DNS
    with pytest.raises(SystemExit) as e:
        main(["run", "--id", "r", "--lead", "haiku", "--worker", "sonnet", "do a thing"])
    assert "can't hand work to claude-sonnet-5-6 workers" in str(e.value)


@pytest.mark.parametrize(
    "name, planner, model",
    [
        ("sonnet", None, SONNET),
        ("claude-sonnet-5-6", None, SONNET),
        ("opus", "opus", OPUS),
        ("claude-opus-5-6", "none", OPUS),
        ("claude-opus-5-5", None, OPUS_55),
    ],
)
def test_a_lead_by_either_name_starts_with_haiku_workers(
    tmp_path, monkeypatch, name, planner, model
):
    monkeypatch.setattr(config, "RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setattr(config, "read_api_key", lambda: "not-a-key")
    monkeypatch.setattr(confinement, "dns_problem", lambda: None)  # whatever this host's DNS
    started = []
    monkeypatch.setattr(swarm_main, "_execute", lambda run: started.append(run) or 0)
    asked = ["--planner", planner] if planner else []
    asked += ["--lead", name, "--worker", "haiku", "--budget", "10"]
    assert main(["run", "--id", "r", *asked, "do a thing"]) == 0
    [run] = started
    assert run.call_settings("lead") == (model, "high", True)
    assert run.cfg.worker_model == HAIKU and run.cfg.problems() == []
    assert run.memory_limits("lead")[0] == 200_000  # no price step, so a long memory
    run.db.conn.close()


def test_old_stored_configs_still_load():
    cfg = config.RunConfig.from_dict(
        {"run_id": "old", "model": HAIKU, "run_budget": 0.6, "gone_setting": 1}
    )
    assert cfg.worker_model == cfg.lead_model == HAIKU and cfg.run_budget == 0.6


def test_a_run_stored_with_the_models_before_keeps_them(make_run):
    run, fake = make_run({}, plan_model=OPUS_55, lead_model=SONNET_55, agent_budget=2)
    again = runmod.open_run(config.RunConfig(run_id="t"), fake)
    assert (again.cfg.plan_model, again.cfg.lead_model) == (OPUS_55, SONNET_55)
    assert again.cfg.problems() == [] and again.cfg.task_models() == [HAIKU, SONNET_55]
    again.db.conn.close()


def test_prompt_states_costs_for_the_workers_model():
    haiku = prompts.system_prompt(config.RunConfig(run_id="x"))
    opus = prompts.system_prompt(config.RunConfig(run_id="x", worker_model=OPUS, lead_model=OPUS))
    assert "roughly US$ 0.00035 to 0.0018" in haiku and "roughly US$ 0.013 to 0.064" in opus
    assert "The local network is not reachable." in haiku and "/task/data" not in haiku
    assert "/task/data (read-only)" in prompts.system_prompt(
        config.RunConfig(run_id="x", data_dir="/srv/d")
    )


def test_the_data_folders_readme_is_in_every_agents_prompt(tmp_path):
    cfg = config.RunConfig(run_id="x", data_dir=str(tmp_path))
    bare = prompts.system_prompt(cfg)
    assert "It has no README.md at its top" in bare and "<data-readme>" not in bare
    assert (
        "Before you search for, download or build something, check whether it is already there."
        in bare
    )
    (tmp_path / "README.md").write_text("# Library\n\n| `data/hiring/` | {monthly} hiring |\n")
    told = prompts.system_prompt(cfg)
    assert (
        "<data-readme>\n# Library\n\n| `data/hiring/` | {monthly} hiring |\n</data-readme>" in told
    )
    assert told.index("# The user's files") < told.index("# Limits")
    (tmp_path / "README.md").write_text("x" * (config.DATA_README_CHARS + 50))
    cut = prompts.system_prompt(cfg)
    assert (
        "x" * config.DATA_README_CHARS + "\n[cut here: the rest is in /task/data/README.md]" in cut
    )
    assert "x" * (config.DATA_README_CHARS + 1) not in cut
    assert "The user's files" not in prompts.system_prompt(config.RunConfig(run_id="x"))


async def test_each_agent_is_compacted_at_its_models_size(make_run):
    """Haiku's price steps up above 100,000 tokens, so a Haiku agent is compacted at 85,000;
    a Sonnet agent of the same run goes on at 150,000 and is compacted at 200,000. Each is
    told its own figure, and the system prompt, the same for both, gives none."""
    then = lead_script(None)
    calls = {"lead": 0}

    def lead(messages):
        calls["lead"] += 1
        fake.prompt["lead"] = {1: 150_000, 2: 205_000}.get(calls["lead"], 3000)
        if calls["lead"] == 1:
            return [call("plan", **(GOAL | {"tasks": [task("a")]}))]
        return then(messages)

    def worker_a(messages):
        if any(b.get("type") == "compaction" for m in messages for b in m["content"]):
            fake.prompt["a"] = 3000
            return [call("report", summary="Done after the compaction.")]
        fake.prompt["a"] = 90_000
        return [call("bash", command="echo big")]

    run, fake = make_run(
        {"lead": lead, "a": worker_a},
        lead_model=SONNET,
        worker_model=HAIKU,
        run_budget=20,
        lead_budget=6,
    )
    assert run.memory_limits("lead") == (200_000, 1_000_000 - 12_000 - 100_000)
    assert run.memory_limits("a") == (85_000, 99_000)
    assert await orchestrator.execute(run) == "done"
    compacted = [
        (r["agent"], json.loads(r["detail"])["before"])
        for r in run.db.all("SELECT agent, detail FROM events WHERE kind = 'compacted'")
    ]
    assert sorted(a for a, _ in compacted) == ["a", "lead"]
    assert all(before >= 200_000 for a, before in compacted if a == "lead")
    assert all(85_000 <= before < 100_000 for a, before in compacted if a == "a")
    assert "compacted at about 200,000 tokens" in fake.seen["lead"][0]
    assert "compacted at about 85,000 tokens" in fake.seen["a"][0]
    told = prompts.system_prompt(run.cfg)
    assert "200,000" not in told and "85,000" not in told


async def test_a_sonnet_lead_works_on_past_where_haiku_is_compacted(make_run):
    """85,000 tokens is Haiku's price step, which Sonnet does not have: a Sonnet lead whose
    calls carry 150,000 tokens is neither compacted nor stopped for its memory."""
    run, fake = make_run(
        {"lead": lead_script(GOAL | {"tasks": [task("a")]}), "a": worker()},
        lead_model=SONNET,
        run_budget=20,
        lead_budget=6,
    )
    fake.prompt["lead"] = 150_000
    assert await orchestrator.execute(run) == "done"
    assert fake.compactions == 0


async def test_a_resumed_run_tells_each_agent_again_when_it_is_compacted(make_run):
    """A resume can change when an agent is compacted (`--set compaction_trigger_flat=`), and
    a run saved before agents were told it gave none: each is told again, once, as it starts
    again."""
    run, fake = make_run(
        {"lead": lambda messages: "Waiting."}, lead_model=SONNET, run_budget=20, lead_budget=6
    )
    run.db.add_agent("lead", "lead")
    await agentmod.run_agent(run, "lead", prompts.identity(run, "lead", "lead"))
    assert (
        "compacted at about 200,000 tokens, and also when you end your turn" in fake.seen["lead"][0]
    )
    run.db.set_meta("config", run.cfg.to_dict() | {"compaction_trigger_flat": 300_000})
    again = runmod.open_run(run.cfg, fake)  # as `swarm resume --set` does
    await agentmod.run_agent(again, "lead")
    assert "compacted at about 300,000 tokens" in fake.seen["lead"][-1]
    await agentmod.run_agent(again, "lead", "Task a is done.")
    assert "compacted at about" not in fake.seen["lead"][-1]
    again.db.conn.close()


def test_a_run_from_before_keeps_its_compaction_for_every_model(make_run):
    old = config.RunConfig.from_dict({"run_id": "old", "compaction_trigger": 85_000})
    assert old.compaction_trigger_flat == 85_000
    assert config.RunConfig(run_id="new").compaction_trigger_flat == 200_000
    run, _ = make_run({}, lead_model=SONNET, compaction_trigger_flat=85_000)
    assert run.memory_limits("lead") == (85_000, 888_000)
    told = "Your conversation is compacted at about 85,000 tokens (Limits says what that means)."
    assert prompts.memory(run, "lead", "lead") == told


async def test_each_role_runs_on_its_model(make_run):
    run, fake = make_run(
        {
            "planner": [[call("plan", **(GOAL | {"tasks": [task("a")]}))]],
            "lead": lead_script(None),
            "a": worker(),
        },
        plan_model=FABLE,
        lead_model=OPUS,
        worker_model=SONNET,
        run_budget=20,
        lead_budget=6,
        agent_budget=4,
        planner_budget=6,
        task_budget=10,
    )
    assert await orchestrator.execute(run) == "done"
    assert fake.models == {
        "planner": FABLE,
        "lead": OPUS,
        "a": SONNET,
        "a.review1": SONNET,
        "final.review1": OPUS,
    }
    # the planner thinks harder and keeps a short cache; the team keeps its cache for an hour
    assert fake.settings["planner"] == ("high", False) and fake.settings["a"] == ("high", True)
    # every call is billed at the prices of the model that made it
    rows = {
        r["agent"]: r["c"]
        for r in run.db.all("SELECT agent, SUM(cost) AS c FROM usage GROUP BY agent")
    }
    calls = {
        r["agent"]: r["n"]
        for r in run.db.all("SELECT agent, COUNT(*) AS n FROM usage GROUP BY agent")
    }
    for agent, model in fake.models.items():
        p = config.prices(model)
        assert rows[agent] == pytest.approx(
            calls[agent] * (500 * p.input + 2500 * p.cache_read + 200 * p.output) / 1e6
        )


async def test_planner_is_skipped_when_the_lead_is_the_same_model(make_run):
    run, fake = make_run(
        {"lead": lead_script(GOAL | {"tasks": [task("a")]}), "a": worker()},
        plan_model=OPUS,
        lead_model=OPUS,
        run_budget=20,
        lead_budget=6,
    )
    assert await orchestrator.execute(run) == "done"
    assert "planner" not in fake.seen


# --- only a task's owner changes the task --------------------------------------------------


def slow_peer(messages):
    """A worker that is still at work while `a` contests its premise, then hands in."""
    return (
        [call("bash", command="sleep 1; echo working")]
        if len(tool_calls(messages)) < 2
        else [call("report", summary="b is done")]
    )


async def test_owner_decides_a_contested_premise_and_the_reviewer_sees_it(make_run):
    def react(last):
        if "[Message from `a`]" in last:
            return [
                call(
                    "send_message",
                    to="a",
                    message="You are right: use the 2025 list, not the 2024 one.",
                ),
                call("send_message", to="b", message="Nothing changes for you."),
            ]

    def contesting(messages):
        last = texts_of(messages[-1])
        if not tool_calls(messages):
            return [
                call(
                    "send_message",
                    to="lead",
                    message="The brief says 2024, but the 2024 list was withdrawn.",
                ),
                call("send_message", to="b", message="Use the 2025 list, I say so."),
            ]
        if "use the 2025 list" in last:
            return [call("report", summary="Done with the 2025 list, as the lead decided.")]
        return [call("bash", command="sleep 0.2; echo keeping to the brief meanwhile")]

    run, fake = make_run(
        {
            "lead": lead_script(GOAL | {"tasks": [task("a"), task("b")]}, react=react),
            "a": contesting,
            "b": slow_peer,
        }
    )
    assert await orchestrator.execute(run) == "done"
    # the owner's answer is on the task; a peer's opinion is not a decision on anyone's task
    assert "use the 2025 list" in run.db.task("a")["decisions"]
    assert (
        "Nothing changes for you." in run.db.task("b")["decisions"]
        and "I say so" not in run.db.task("b")["decisions"]
    )
    review = fake.seen["a.review1"][0]
    assert (
        "# Decisions by the task's owner since the brief" in review
        and "use the 2025 list" in review
    )
    assert "recorded on it as your decision" in "\n".join(fake.seen["lead"])
    assert "recorded" not in "\n".join(t for t in fake.seen["a"] if "Sent to `b`" in t)


def test_the_rule_is_in_what_agents_are_told():
    text = prompts.system_prompt(config.RunConfig(run_id="x"))
    assert "You may contest a premise; you may never override it." in text
    assert "Work that departs from it on the worker's own judgment doesn't pass" in text


# --- a task may run on a model of its own ---------------------------------------------------

BIG: dict[str, Any] = dict(
    run_budget=20, lead_budget=6, agent_budget=4, planner_budget=6, task_budget=10
)


def split_on_models(messages):
    """A sonnet worker that splits its task. It first gives a piece opus, which is refused, then
    gives `x` no model and `y` sonnet, and hands in once the pieces are done."""
    last = texts_of(messages[-1])
    if not tool_calls(messages):
        return [
            call(
                "plan", tasks=[task("x", model="opus"), task("y")]
            ),  # refused: stronger than its own
            call("plan", tasks=[task("x"), task("y", model="sonnet")]),
        ]
    if "None of your sub-tasks" in last:
        return [call("report", summary="The pieces, put together.")]
    return "Waiting for my sub-team."


async def test_a_task_runs_on_the_model_the_plan_gives_it(make_run):
    plan_input = GOAL | {"tasks": [task("judge", model="sonnet"), task("count")]}
    run, fake = make_run(
        {
            "lead": lead_script(plan_input),
            "judge": split_on_models,
            "judge.x": worker(),
            "judge.y": worker(),
            "count": worker(),
        },
        lead_model=SONNET,
        worker_model=HAIKU,
        **BIG,
    )
    assert await orchestrator.execute(run) == "done"
    # a task and its reviewer run on the task's model; a piece runs on the default unless it is given one
    assert fake.models == {
        "lead": SONNET,
        "judge": SONNET,
        "judge.review1": SONNET,
        "count": HAIKU,
        "count.review1": HAIKU,
        "judge.x": HAIKU,
        "judge.x.review1": HAIKU,
        "judge.y": SONNET,
        "judge.y.review1": SONNET,
        "final.review1": SONNET,
    }
    judge = "\n".join(fake.seen["judge"])
    assert (
        "You run on sonnet; a sub-task runs on haiku unless you give it a `model` (`haiku`, `claude-sonnet-5-5`, `sonnet`)"
        in judge
    )
    assert "`model` can't be `opus`: it is stronger than your own (sonnet)" in judge
    # every call is billed at the prices of the model that made it
    cost = {
        r["agent"]: r["c"] / r["n"]
        for r in run.db.all("SELECT agent, SUM(cost) AS c, COUNT(*) AS n FROM usage GROUP BY agent")
    }
    assert cost["judge"] == pytest.approx(
        cost["count"] * config.prices(SONNET).output / config.prices(HAIKU).output, rel=0.5
    )
    assert cost["judge"] > 5 * cost["count"]
    # the plan, the status and the run's README say which task ran on what
    assert "`judge` done: Task judge [sonnet]" in progress.overview(run)
    assert "[sonnet]" in status.render(run.cfg.run_id)
    readme = (run.cfg.run_dir / "README.md").read_text()
    assert "some tasks on claude-sonnet-5-6" in readme and "Ran on claude-sonnet-5-6." in readme


def test_a_task_cant_be_given_a_model_above_its_owner_or_its_budget(make_run):
    run, _ = make_run({}, lead_model=HAIKU, worker_model=HAIKU)
    ok, text = plan.apply(run, GOAL | {"tasks": [task("a", model="sonnet")]})
    assert (
        not ok
        and "stronger than your own (haiku)" in text
        and "You can give a task: `haiku`." in text
    )
    run, _ = make_run(
        {}, run_id="u", lead_model=OPUS, worker_model=HAIKU, lead_budget=6
    )  # agent_budget stays 0.40
    ok, text = plan.apply(run, GOAL | {"tasks": [task("a", model="opus")]})
    assert not ok and "an agent's budget (US$ 0.40) does not cover a few of its calls" in text
    ok, text = plan.apply(run, GOAL | {"tasks": [task("a", model="gpt")]})
    assert not ok and "not a model this run knows" in text
    ok, text = plan.apply(run, GOAL | {"tasks": [task("a", model="haiku"), task("b")]})
    assert ok and run.db.task("a")["model"] == HAIKU and run.db.task("b")["model"] is None


def test_the_prompt_says_which_models_a_task_can_have(make_run):
    cfg = config.RunConfig(run_id="x", lead_model=SONNET, worker_model=HAIKU, **BIG)
    told = prompts.system_prompt(cfg)
    assert (
        "A task runs on haiku unless you give it a `model`" in told
        and "sonnet for the lead's tasks" in told
    )
    assert (
        "The models a task can be given: `haiku` roughly US$" in told
        and "; `sonnet` roughly US$" in told
    )
    assert "`opus`" not in told.split("The models a task can be given:")[1].split("\n")[0]


def test_the_planner_has_replies_of_its_own():
    # its plan is one reply after its thinking, so its limit is its own, and its worst call with it
    cfg = config.RunConfig(run_id="x", run_budget=1.9)
    assert cfg.plan_max_tokens == 24_000 and not cfg.planner_fits()
    assert config.RunConfig(run_id="x", run_budget=2.0).planner_fits()
    cfg.plan_max_tokens = cfg.max_tokens
    assert cfg.planner_fits()
    # a run stored before the planner had a limit of its own keeps the team's
    old = {
        k: v for k, v in config.RunConfig(run_id="x").to_dict().items() if k != "plan_max_tokens"
    }
    assert config.RunConfig.from_dict(old | {"max_tokens": 9_000}).plan_max_tokens == 9_000


@pytest.mark.parametrize("share", [0, -0.1, 1.5])
def test_a_reply_is_shortened_by_a_share_of_its_limit(share):
    """0 would send a call with no room for a reply; over 1 would refuse every short call."""
    assert config.RunConfig(run_id="x").problems() == []
    assert config.RunConfig(run_id="x", shortest_reply=1).problems() == []
    problems = config.RunConfig(run_id="x", shortest_reply=share).problems()
    assert any(f"shortest_reply is {share}: it is the share" in p for p in problems), problems
