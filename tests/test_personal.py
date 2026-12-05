"""The store flags what looks like personal data in a record and never refuses it: the
writer is asked, the task's reviewer is shown what was kept, the run's README counts it,
and what was recognised is copied nowhere."""

from __future__ import annotations

import json

import pytest
from conftest import GOAL, FakeLLM, call, lead_script, record, task

from taskswarm import config, handlers, orchestrator, prompts, readme
from taskswarm import run as runmod
from taskswarm.personal import kinds, recognised
from taskswarm.store import Store

CPF, EMAIL, PHONE = "529.982.247-25", "maria.silva@example.com.br", "(11) 98765-4321"
PEOPLE = {
    "people": {
        "description": "Who answers for each company",
        "key": ["company"],
        "fields": {
            "company": {"type": "string", "required": True},
            "contact": {"type": "string"},
            "doc": {"type": "string"},
        },
    }
}


def person(company: str, **over) -> dict:
    rec = record(company, **over)
    rec["company"] = rec.pop("name")
    return rec


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (CPF, {"cpf"}),
        ("CPF 52998224725.", {"cpf"}),
        ("529.982.247-26", set()),  # wrong check digit
        ("111.111.111-11", set()),  # right check digits, all the same
        ("12.345.678/0001-95", set()),  # a CNPJ
        ("52998224725000", set()),  # a longer number holding a CPF's digits
        ("1.529.982.247,25", set()),  # a sum
        (EMAIL, {"email"}),
        ("write to contato@acme.com", {"email"}),
        ("https://medium.com/@acme/post", set()),
        ("https://x.example/logo@2x.png", set()),  # an image for a denser screen
        ("https://x.example/logo@1.5x.jpg", set()),
        (PHONE, {"phone"}),
        ("+55 11 3456-7890", {"phone"}),
        ("tel:+5511987654321", {"phone"}),
        ("(21)23456789", {"phone"}),
        ("11987654321", set()),  # digits alone: a phone, a FISTEL, a code
        ("2026-11-01", set()),
        ("CEP 01310-100", set()),
        ("from 2019-2020 to 2021-2022", set()),
        ("0001234-56.2020.8.26.0100", set()),  # a court case's number
    ],
)
def test_what_the_store_recognises(text, found):
    assert kinds(text) == found


def test_every_field_is_looked_in_whatever_its_shape():
    rec = person("Acme", contact=EMAIL) | {"quote": f"call {PHONE}", "n": 52998224725}
    rec |= {"inputs": [{"rows": f"the row of {CPF}"}], "_by": EMAIL}  # a stamp is not looked in
    assert recognised(rec) == [
        ("contact", "email"),
        ("quote", "phone"),
        ("n", "cpf"),
        ("inputs", "cpf"),
    ]


def test_a_record_is_stored_all_the_same_and_its_writer_is_asked(tmp_path):
    store = Store(tmp_path / "store")
    store.merge(PEOPLE)
    res = store.write(
        "people",
        [
            person("Acme", contact=EMAIL, doc=CPF),
            person("Bolt", contact=PHONE),
            person("Coil", contact="the front desk"),
            person("Dyne", contact="joao@dyne.com"),
        ],
        "w",
        "w",
    )
    assert (res.accepted, res.rejected, store.counts["people"]) == (4, 0, 4)
    text = res.text("people")
    assert "3 of the accepted hold what looks like personal data, and were stored:" in text
    assert "- `contact`: an e-mail address, in records 1, 4" in text
    assert "- `doc`: a CPF, in record 1" in text
    assert "- `contact`: a Brazilian phone number, in record 2" in text
    assert "Keep these only if your task needs them, and say why when you hand in" in text
    assert "(the lead: in `finish`'s summary)" in text
    assert (
        "`store_update`" in text
        and "When it is not clear whether the task needs it, keep it." in text
    )
    assert not any(v in text for v in (CPF, EMAIL, PHONE, "joao@dyne.com"))
    assert [rid for _, rid, _, _ in store.personal_of("w")] == [1, 2, 4]
    # corrected without it, a record is no longer flagged; corrected and still holding it, it is
    res = store.change(
        "people", "w", lambda r: True, "not needed", ids=[1], new_values={"contact": None}
    )
    assert "`doc`: a CPF, in record 1" in res.text("people", "update")
    res = store.change(
        "people", "w", lambda r: True, "not needed", ids=[1, 2], new_values={"doc": None}
    )
    text = res.text("people", "update")
    assert "1 of the updated records hold what looks like personal data:" in text
    assert "`contact`: a Brazilian phone number, in record 2" in text and "record 1" not in text
    assert [rid for _, rid, _, _ in store.personal_of("w")] == [2, 4]
    store.change("people", "w", lambda r: True, "not needed", ids=[2])
    assert store.personal_counts() == {"people": (1, {"email": 1})}
    # what was recognised is not in the log of changes
    assert not any(v in (store.root / "changes.jsonl").read_text() for v in (CPF, EMAIL, PHONE))


async def test_the_reviewer_is_shown_what_was_kept_and_nothing_is_copied(make_run):
    plan = GOAL | {"collections": PEOPLE, "tasks": [task("find")]}
    write = call("store_write", collection="people", records=[person("Acme", contact=EMAIL)])
    scripts = {
        "lead": lead_script(plan),
        "find": [
            [write],
            [call("report", summary="Stored Acme's contact: the brief asks for who answers.")],
            [call("report", summary="Added the source page.")],
        ],
        "find.review1": [
            [call("verdict", result="fail", findings="Add the page that shows the contact.")],
            [call("verdict", result="pass", findings="Fixed.")],
        ],
    }
    run, fake = make_run(scripts)
    assert await orchestrator.execute(run) == "done"
    assert "1 of the accepted hold what looks like personal data" in "\n".join(fake.seen["find"])
    for shown in (fake.seen["find.review1"][0], fake.seen["find.review1"][1]):
        assert "# What looks like personal data" in shown
        assert "- `people` record 1 (task `find`): `contact` (an e-mail address)" in shown
        assert EMAIL not in shown
    events = run.db.all("SELECT kind, detail FROM events")
    assert [json.loads(e["detail"])["flagged"] for e in events if e["kind"] == "store_write"] == [1]
    assert not any(EMAIL in (e["detail"] or "") for e in events)
    text = readme.render(run)
    assert (
        "## Personal data" in text
        and "- `people`: 1 of its 1 records (an e-mail address in 1)" in text
    )
    assert "a record the lead stored belongs to no task, and no reviewer was shown it" in text
    assert EMAIL not in text
    text, _, _ = await handlers.handle(
        run,
        "lead",
        False,
        "store_update",
        {
            "collection": "people",
            "ids": [1],
            "set": {"contact": "a form"},
            "reason": "not needed after all",
        },
    )
    assert "personal data" not in text and "- none" in readme.render(run)


def test_a_store_from_before_reads_and_its_records_are_found(make_run):
    """A store saved before the check has no trace of it, and needs none: its records are
    looked at when it loads, counted in the README and shown to their reviewer."""
    run, _ = make_run({})
    run.store.merge(PEOPLE)
    old = [
        person("Acme", contact=EMAIL)
        | {"_id": 1, "_by": "w", "_task": "w", "_at": "2026-11-30T00:00:00Z"}
    ]
    (run.store.root / "people.jsonl").write_text("".join(json.dumps(r) + "\n" for r in old))
    run.db.conn.close()
    again = runmod.open_run(config.RunConfig(**run.cfg.to_dict()), FakeLLM({}))
    again.db.add_agent("lead", "lead")
    assert again.store.counts["people"] == 1
    assert again.store.personal_of("w") == [("people", 1, "w", [("contact", "email")])]
    assert "- `people`: 1 of its 1 records (an e-mail address in 1)" in readme.render(again)
    res = again.store.write("people", [person("Bolt")], "lead", None)
    assert (res.accepted, res.flagged) == (1, [])
    again.db.conn.close()


def test_agents_are_told_a_flag_is_a_question():
    text = prompts.system_prompt(config.RunConfig(run_id="x"))
    assert "The store is for what the task needs to know, not for everything a page shows." in text
    assert "That is a question, not a refusal: the record is stored." in text
    assert "every record kept, the lead's included, is counted in the run's README" in text
