"""The team tries to disprove what it concludes: a claim the plan tests is a checkpoint asking
whether it survives a search for evidence against it, and a conclusion the findings produce
gets a task that searches for evidence against it before the deliverable is written. Both are
guidance, not gates: these tests show that each agent is told its part at the moment it acts.
So is the scale each conclusion's confidence is said in."""

from __future__ import annotations

import json

from conftest import COLLECTIONS, GOAL, call, lead_script, task, worker

from taskswarm import assignments, orchestrator, prompts
from taskswarm.tools import TOOLS

CLAIM = "most makers sell online"
QUESTION = f"Does the claim that {CLAIM} survive a search for evidence against it?"
REFUTE = task(
    "refute",
    brief="Search for evidence against the conclusion that the makers who sell online are the larger ones: "
    "small makers with a shop of their own, or large ones that sell only through dealers. Report each search.",
    verify="The report lists each search made and what came back.",
)


def scripts(react) -> dict:
    """A lead that tests a claim in a checkpoint, lists the makers, and reacts to the rest."""
    plan = GOAL | {
        "collections": COLLECTIONS,
        "tasks": [task("claim", checkpoint=QUESTION), task("list", ["claim"])],
    }
    return {
        "lead": lead_script(plan, react=react),
        "claim": worker(summary="Searched for makers that don't sell online: 3 of 40."),
        "claim.review1": [
            [
                call(
                    "verdict",
                    result="pass",
                    holds="yes",
                    findings="Re-ran the search: 3 of 40 sell only offline.",
                )
            ]
        ],
        "list": worker(summary="Listed the makers."),
        "refute": worker(summary="Searched trade registers for small online sellers: none found."),
    }


async def test_a_claim_and_a_conclusion_are_each_searched_against(make_run):
    told = []

    def react(last):
        if "Checkpoint `claim`" in last:
            return [
                call("decide", task="claim", accept=True, note="The claim held; the plan stands.")
            ]
        if "No task is running" in last and run.db.find_task("refute") is None:
            told.append(last)
            return [
                call("plan", tasks=[REFUTE]),
                call("finish", path="answer.md", summary="too early"),
            ]

    run, fake = make_run(scripts(react), task=f"Test the claim that {CLAIM}.")
    assert await orchestrator.execute(run) == "done"

    # whoever plans is told to make a claim's test a checkpoint that searches against it
    system = json.dumps(run.system)
    assert "make its test a checkpoint whose question names the claim" in system
    assert "a claim. Write it as a question" in json.dumps(TOOLS)
    assert run.db.task("claim")["holds"] == "yes"
    # once the findings are in, the lead is told to test its conclusions; the task it adds runs before the review
    assert "has been tested by a search for evidence against it" in told[0]
    assert "add a task that tries to disprove the conclusions" in system
    lead = "\n".join(fake.seen["lead"])
    assert "Tasks have not started: refute" in lead
    assert fake.calls.index("refute") < fake.calls.index("final.review1")
    # the final reviewer checks that each conclusion says what was searched against it, in later rounds too
    later = assignments.final_again(run, 2, "answer.md", "Fixed.")
    assert "a conclusion added since your last review that doesn't say what was searched" in later
    assert (
        "says what was searched for against it and what came back" in fake.seen["final.review1"][0]
    )


async def test_each_conclusion_says_how_sure_in_a_word_of_one_scale(make_run):
    told = []

    def react(last):
        if "No task is running" in last and not told:
            told.append(last)

    run, fake = make_run(
        {
            "lead": lead_script(
                GOAL | {"collections": COLLECTIONS, "tasks": [task("list")]}, react=react
            ),
            "list": worker(summary="Listed the makers."),
        }
    )
    assert await orchestrator.execute(run) == "done"

    # the scale is defined once, in the prompt every agent shares, with what each word means
    system = json.dumps(run.system)
    for word in (
        "almost certainly",
        "likely",
        "as likely as not",
        "unlikely",
        "almost certainly not",
    ):
        assert f"*{word}*: " in system
    assert "Give the scale once in the deliverable, each word with its odds" in system
    assert "what a source is quoted as saying keeps its own words" in system
    # the lead is reminded of it whenever it is told to write: when nothing is left, when the budget is used up
    # (test_run: and when it stalls); the final reviewer checks it, later rounds too
    assert prompts.CONCLUSIONS in told[0]
    assert prompts.CONCLUSIONS in prompts.budget_notice_lead(run, 100)
    first = fake.seen["final.review1"][0]
    assert "keeps apart what a source says, what the team concluded and what is missing" in first
    assert "a conclusion surer than its records allow is unsupported" in first
    later = assignments.final_again(run, 2, "answer.md", "Fixed.")
    assert "as the deliverable gives that scale in its own language" in first
    assert (
        "(or why nothing could be), or doesn't say how sure the team is of it on the scale" in later
    )
