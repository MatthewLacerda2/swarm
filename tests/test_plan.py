"""The plan's gates: nothing changes unless the whole change is sound."""

from __future__ import annotations

from conftest import COLLECTIONS, task

from taskswarm import plan, progress

GOAL = {
    "goal": "A list of the companies that make the thing.",
    "done_when": "Every company has a source that names it.",
}


def test_first_plan(make_run):
    run, _ = make_run({})
    ok, text = plan.apply(
        run, GOAL | {"collections": COLLECTIONS, "tasks": [task("a"), task("b", ["a"])]}
    )
    assert ok, text
    assert progress.ready(run) == ["a"]
    assert "companies" in run.store.schema and "blocked by a" in text
    run.db.update_task("a", status="done")
    assert progress.ready(run) == ["b"]


def test_problems_are_all_reported_and_nothing_changes(make_run):
    run, _ = make_run({})
    ok, text = plan.apply(
        run,
        {
            "tasks": [
                task("a", ["ghost"]),
                task("Bad Id"),
                task("lead"),
                task("c", brief="do it"),
                task("d", verify=""),
                task("e", ["e"]),
            ],
            "collections": {"companies": {"fields": {}}},
        },
    )
    assert not ok
    for needle in (
        "`goal` is missing",
        "`done_when` is missing",
        "`ghost`, which doesn't exist",
        "tasks[1]",
        "tasks[2]",
        "too short to stand alone",
        "`verify` is missing",
        "blocked by itself",
        "at least one field",
    ):
        assert needle in text, needle
    assert run.db.tasks() == [] and run.db.get_meta("goal") is None and run.store.schema == {}


def test_cycle(make_run):
    run, _ = make_run({})
    ok, text = plan.apply(
        run, GOAL | {"tasks": [task("a", ["c"]), task("b", ["a"]), task("c", ["b"])]}
    )
    assert not ok and "in a circle" in text


def test_started_tasks_cannot_be_redefined_but_pending_can(make_run):
    run, _ = make_run({})
    assert plan.apply(run, GOAL | {"tasks": [task("a"), task("b", ["a"])]})[0]
    run.db.update_task("a", status="running")
    ok, text = plan.apply(run, {"tasks": [task("a", title="again")]})
    assert not ok and "can't be redefined" in text
    ok, _ = plan.apply(run, {"tasks": [task("b", title="changed")]})
    assert ok and run.db.task("b")["title"] == "changed" and run.db.task("b")["seq"] == 2


def test_cancel_and_failed_blockers(make_run):
    run, _ = make_run({})
    assert plan.apply(run, GOAL | {"tasks": [task("a"), task("b", ["a"]), task("c")]})[0]
    ok, text = plan.apply(run, {"cancel": ["a"]})
    assert not ok and "blocked by `a`, which is cancelled" in text
    run.db.update_task("a", status="failed")
    assert progress.stuck(run) == ["b"]
    ok, text = plan.apply(run, {"tasks": [task("b", ["a"])]})
    assert not ok and "will never unblock" in text
    ok, text = plan.apply(run, {"tasks": [task("a2"), task("b", ["a2"])], "cancel": ["c"]})
    assert ok, text
    assert progress.stuck(run) == [] and run.db.task("c")["status"] == "cancelled"


def test_task_limit(make_run):
    run, _ = make_run({}, max_tasks=2)
    ok, text = plan.apply(run, GOAL | {"tasks": [task("a"), task("b"), task("c")]})
    assert not ok and "the limit is 2" in text


def test_cancel_takes_task_ids_only(make_run):
    """`cancel` is whatever JSON the agent sent: an entry that is not an id is refused, and
    the plan is unchanged, where it used to crash the planner's call (an unhashable id)."""
    run, _ = make_run({})
    assert plan.apply(run, GOAL | {"tasks": [task("a")]})[0]
    for bad in (["a"], {"id": "a"}, 3):
        ok, text = plan.apply(run, {"cancel": [bad]})
        assert not ok and "`cancel` must be a list of task ids." in text
    assert run.db.task("a")["status"] == "pending"


# fleet-3: the lead's first `plan` call, whose `done_when` swallowed `collections`
SWALLOWED = (
    "Every listed carrier is in the register, with no personal names of owners, phones or e-mails."
    '</done_when>\n<parameter name="collections">{"carrier_antt": {"description": "ANTT RNTRC rows"}}'
)


def test_a_text_that_swallowed_the_next_parameter_is_refused(make_run):
    run, _ = make_run({})
    ok, text = plan.apply(
        run, GOAL | {"done_when": SWALLOWED, "collections": {}, "tasks": [task("a")]}
    )
    assert not ok and run.db.get_meta("done_when") is None and run.db.tasks() == []
    assert (
        "`done_when` carries the markup of a tool call: `collections` was written inside its text and "
        "did not arrive. Send each parameter as its own, with only its own text in `done_when`."
    ) in text
    # the same check holds every text of the call: a task's brief
    swallowed = task("b", brief=task("b")["brief"] + '</brief>\n<parameter name="verify">Count.')
    ok, text = plan.apply(run, GOAL | {"tasks": [swallowed]})
    assert not ok
    assert "task `b`: `brief` carries the markup of a tool call: `verify` was written" in text


def test_a_tag_mentioned_in_prose_passes(make_run):
    run, _ = make_run({})
    prose = (
        "The report is one HTML file that opens in a browser: it has a <title>, closes with </html>, "
        'and no <script> loads anything; a <parameter name="x"> in the data is left as it is.'
    )
    # a tag of a field's own name, in a task's title and in a collection's description
    title = "Read each page's <title>...</title> and its <verify> block"
    described = COLLECTIONS["companies"] | {
        "description": "The item's <description>...</description> text, as the feed gives it"
    }
    ok, text = plan.apply(
        run,
        GOAL
        | {
            "done_when": prose,
            "collections": {"companies": described},
            "tasks": [task("a", title=title, verify="Open three records.</verify>")],
        },
    )
    assert ok, text
    assert run.db.get_meta("done_when") == prose and run.db.task("a")["title"] == title


def test_a_given_plan_passes_the_same_markup_check(make_run):
    run, _ = make_run({})
    ok, text = plan.give(run, GOAL | {"done_when": SWALLOWED, "tasks": [task("a")]})
    assert not ok and "`collections` was written inside its text" in text
    assert run.db.get_meta("planner_done") is None
