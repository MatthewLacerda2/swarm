"""A second source for a stored value is kept as a record of its own; the same source read
again is one record; corrections keep the records of one key in agreement; a store from
before reads and its run resumes; a reviewer is shown every source behind a value."""

from __future__ import annotations

import json
from collections.abc import Sequence

from conftest import COLLECTIONS, GOAL, PAGE, FakeLLM, at, lead_script, record, task, worker

from taskswarm import config, handlers, orchestrator, prompts, readme
from taskswarm import run as runmod
from taskswarm.observations import READING
from taskswarm.run import work_dir
from taskswarm.schema import UNIVERSAL, schema_problems
from taskswarm.store import Store

A, B, C = "https://register.example/acme", "https://news.example/acme", "https://blog.example/acme"


def make(tmp_path) -> Store:
    store = Store(tmp_path / "store")
    store.merge(COLLECTIONS)
    return store


def lines(store: Store) -> list[dict]:
    return [json.loads(line) for line in (store.root / "companies.jsonl").read_text().splitlines()]


def acme(src: str, **over) -> dict:
    return record("Acme", employees=12, source=src) | over


def test_a_second_source_for_the_same_value_is_kept_as_its_own_record(tmp_path):
    store = make(tmp_path)
    store.write("companies", [acme(A, source_type="register", self_reported=False)], "t1", "t1")
    res = store.write("companies", [acme(B, source_type="news", self_reported=False)], "t2", "t2")
    assert (res.accepted, res.confirmed, res.duplicates, res.conflicts) == (1, 1, 0, 0)
    text = res.text("companies")
    assert "1 of the accepted confirm a stored record" in text and "another source" in text
    assert [(r["_id"], r["source"], r["_task"]) for r in lines(store)] == [
        (1, A, "t1"),
        (2, B, "t2"),
    ]
    assert store.counts["companies"] == 2
    # a third source in the same call, and the same value twice from it: one new record
    res = store.write("companies", [acme(C), acme(C)], "t3", "t3")
    assert (res.accepted, res.confirmed, res.duplicates) == (1, 1, 1)
    # other values from a source not yet seen are still a conflict, kept out of the store
    res = store.write("companies", [acme("https://x.example", employees=99)], "t3", "t3")
    assert (res.accepted, res.conflicts) == (0, 1) and len(lines(store)) == 3


def test_the_same_source_read_again_is_one_record_with_the_later_retrieved(tmp_path):
    store = make(tmp_path)
    store.write("companies", [acme(A, retrieved="2026-11-01")], "t1", "t1")
    res = store.write("companies", [acme(A, retrieved="2026-11-20")], "t2", "t2")
    assert (res.accepted, res.duplicates) == (0, 1)
    assert "One source read twice is one record, which keeps the later `retrieved`" in res.text(
        "companies"
    )
    [one] = lines(store)
    assert (one["retrieved"], one["_by"], one["_id"]) == ("2026-11-20", "t1", 1)
    # a change like any other: stamped with who read it again, and logged with that task
    assert one["_edited_by"] == "t2" and store.changes == 1
    [log] = [json.loads(x) for x in (store.root / "changes.jsonl").read_text().splitlines()]
    assert (log["by"], log["task"], log["ids"], log["fields"]) == ("t2", "t2", [1], ["retrieved"])
    # an earlier reading changes nothing, nor does the page with a fragment or a final `/`
    store.write("companies", [acme(A, retrieved="2026-10-01")], "t2", "t2")
    res = store.write("companies", [acme(A + "/#top"), acme(A + "/")], "t3", "t3")
    assert (res.accepted, res.duplicates, store.changes) == (0, 2, 1)
    again = Store(tmp_path / "store")
    assert lines(again)[0]["retrieved"] == "2026-11-20"
    assert again.write("companies", [acme(A, retrieved="2026-11-02")], "t2", "t2").duplicates == 1
    assert again.write("companies", [acme(B)], "t2", "t2").confirmed == 1


def test_a_correction_keeps_the_records_of_a_key_in_agreement(tmp_path):
    store = make(tmp_path)
    store.write("companies", [acme(A), acme(B), record("Bolt", source=C)], "t1", "t1")

    def update(why: str, **kw):
        return store.change("companies", "lead", lambda r: True, why, **kw)

    res = update("the news got it wrong", ids=[2], new_values={"employees": 13})
    assert res.changed == 0 and res.problems == [
        "record 2: record 1 (task `t1`) has the key acme with another value. The records of one key "
        "are one value read at different sources, so they must agree: change them together, or "
        "delete the wrong one"
    ]
    res = update("both pages were read again", ids=[2], new_values={"source": A})
    assert res.problems == [
        "record 2: record 1 (task `t1`) has the key acme from the same source, and one source is "
        "one record: delete one of them"
    ]
    assert (
        update("both say 13 now", where={"name": "acme"}, new_values={"employees": 13}).changed == 2
    )
    # a record renamed into a key it agrees with, from a source of its own, joins its records
    assert (
        update(
            "Bolt is Acme's old name", ids=[3], new_values={"name": "Acme", "employees": 13}
        ).changed
        == 1
    )
    assert [r["name"] for r in lines(store)] == ["Acme"] * 3
    assert store.write("companies", [acme(C, employees=13)], "t1", "t1").duplicates == 1
    # deleting one source leaves the others
    assert update("the blog copied the register", ids=[3]).changed == 1
    assert [r["_id"] for r in lines(store)] == [1, 2]


def test_a_store_from_before_second_sources_reads_and_its_run_resumes(make_run):
    """A store saved before second sources were kept has one record per key, possibly some
    without a number. The run resumes on it: a confirmation joins the old record, the old
    record's own source is already there, and a correction of it still passes."""
    run, _ = make_run({})
    run.store.merge(COLLECTIONS)
    old = [
        acme(A) | {"_id": 1, "_by": "w", "_task": "w", "_at": "2026-11-30T00:00:00Z"},
        record("Bolt") | {"_by": "w", "_task": "w"},
    ]
    (run.store.root / "companies.jsonl").write_text("".join(json.dumps(r) + "\n" for r in old))
    run.db.conn.close()
    again = runmod.open_run(config.RunConfig(**run.cfg.to_dict()), FakeLLM({}))
    again.db.add_agent("lead", "lead")
    assert again.store.counts["companies"] == 2
    assert "each was read at a different source" in readme.render(again)
    res = again.store.write("companies", [acme(B), acme(A), record("Bolt")], "lead", None)
    assert (res.accepted, res.confirmed, res.duplicates) == (1, 1, 2)
    assert [r["_id"] for r in lines(again.store)] == [1, 2, 3]
    assert (
        again.store.change(
            "companies",
            "lead",
            lambda r: True,
            "both say 14",
            where={"name": "Acme"},
            new_values={"employees": 14},
        ).changed
        == 2
    )
    again.db.conn.close()


async def test_a_reviewer_is_shown_every_source_behind_a_value(make_run):
    plan = GOAL | {"collections": COLLECTIONS, "tasks": [task("a"), task("b", ["a"])]}
    scripts = {
        "lead": lead_script(plan),
        "a": worker(acme(A, source_type="register", self_reported=False)),
        "b": worker(
            acme(B, source_type="news", self_reported=False, as_of="unknown"), record("Bolt")
        ),
    }
    run, fake = make_run(scripts)
    assert await orchestrator.execute(run) == "done"
    assert "1 of the accepted confirm a stored record" in "\n".join(fake.seen["b"])
    shown = fake.seen["b.review1"][0]
    assert "# Values read at more than one source" in shown
    assert f"record 1, task `a`: {A} (register, not self-reported, as of 2026-10)" in shown
    assert f"record 2, task `b`: {B} (news, not self-reported, as of unknown)" in shown
    section = shown.split("# Values read at more than one source")[1].split("The worker's files")[0]
    assert "Bolt" not in section
    # `a` was reviewed before `b` confirmed its record: there was nothing to show
    assert "more than one source" not in fake.seen["a.review1"][0]
    (work_dir(run, "lead") / PAGE).write_text(at(acme(C)))
    given = acme(C) | {"copy": PAGE, "copy_at": at(acme(C))}
    text, _, _ = await handlers.handle(
        run, "lead", False, "store_write", {"collection": "companies", "records": [given]}
    )
    assert "confirm a stored record" in text


def test_a_refusal_names_who_holds_the_other_records_and_what_to_do(tmp_path):
    """Once t2 confirmed t1's record, t1 alone can't correct it: it is told whose the other
    record is and who can change both. A derived record has no source to tell apart."""
    store = make(tmp_path)
    store.write("companies", [acme(A)], "t1", "t1")
    store.write("companies", [acme(B)], "t2", "t2")
    res = store.change(
        "companies",
        "t1",
        lambda r: r["_by"] == "t1",
        "12 is wrong",
        ids=[1],
        new_values={"employees": 3},
    )
    assert "record 1: record 2 (task `t2`) has the key acme with another value" in res.problems[0]
    assert "changed by that task, by the owner of that task, or by `lead`" in res.problems[1]
    regions = {
        "regions": {
            "derived": True,
            "key": ["region"],
            "fields": {
                "region": {"type": "string", "required": True},
                "total": {"type": "integer"},
            },
        }
    }
    store.merge(regions)
    how = {"inputs": [{"collection": "companies", "ids": [1]}], "method": "m", "assumptions": ["a"]}
    north, south = {"region": "north", "total": 4}, {"region": "south", "total": 4}
    assert store.write("regions", [north | how, south | how], "lead", None).accepted == 2
    res = store.change(
        "regions", "lead", lambda r: True, "same region", ids=[2], new_values={"region": "north"}
    )
    assert res.problems == [
        "record 2: record 1 (task `lead`) has the key north with the same value. Without a source, "
        "a key is one record: delete one of them"
    ]


def prices(value: Sequence[str] | None = ("price",)) -> dict:
    """The collection of the issue that found it: a price, and a note each writer words."""
    spec = {
        "key": ["product"],
        "fields": {
            "product": {"type": "string", "required": True},
            "price": {"type": "number"},
            "note": {"type": "string"},
        },
    }
    return {"prices": spec if value is None else spec | {"value": list(value)}}


def plan_price(src: str, price: float, note: str | None = None) -> dict:
    rec = record("x", source=src, product="Basic plan", price=price)
    del rec["name"]
    return rec | ({"note": note} if note else {})


def test_two_sources_agree_on_the_value_fields_alone(tmp_path):
    """A note worded freely by each writer is each record's own: two sources that give the
    same price confirm it, a different price is still a conflict, and correcting one
    record's note leaves its sibling's as it is."""
    store = Store(tmp_path / "store")
    store.merge(prices())
    a = plan_price(A, 25, "monthly plan, billed yearly")
    b = plan_price(B, 25, "price for the annual billing option")
    assert store.write("prices", [a], "t1", "t1").accepted == 1
    res = store.write("prices", [b], "t2", "t2")
    assert (res.accepted, res.confirmed, res.conflicts) == (1, 1, 0)
    stored = [json.loads(x) for x in (store.root / "prices.jsonl").read_text().splitlines()]
    assert [(r["source"], r["note"]) for r in stored] == [(A, a["note"]), (B, b["note"])]
    res = store.write("prices", [plan_price(C, 30, a["note"])], "t3", "t3")
    assert (res.accepted, res.conflicts) == (0, 1)
    res = store.change(
        "prices", "lead", lambda r: True, "say which plan", ids=[2], new_values={"note": "annual"}
    )
    assert res.changed == 1 and res.problems == []
    stored = [json.loads(x) for x in (store.root / "prices.jsonl").read_text().splitlines()]
    assert [r["note"] for r in stored] == [a["note"], "annual"]
    # a reopened store compares the same fields
    assert (
        Store(tmp_path / "store").write("prices", [plan_price(C, 25, "x")], "t3", "t3").confirmed
        == 1
    )


def test_the_same_source_with_another_note_is_told_its_note_was_not_kept(tmp_path):
    """A source read again with the same value is the record already stored: a field of its
    own that differs is not taken silently, nor overwritten; the writer is told which and
    how to correct it, and a field that agrees says nothing."""
    store = Store(tmp_path / "store")
    store.merge(prices())
    store.write("prices", [plan_price(A, 25, "first wording")], "t1", "t1")
    res = store.write("prices", [plan_price(A + "/", 25, "corrected wording")], "t2", "t2")
    assert (res.accepted, res.duplicates, res.conflicts) == (0, 1, 0)
    assert res.unkept == {1: ["note"]}
    text = res.text("prices")
    assert (
        "Given again from the same source, a record differs from the stored one outside the key "
        "and the value (record 1: `note`): those fields were not kept" in text
    )
    assert "`store_update`" in text
    [one] = [json.loads(x) for x in (store.root / "prices.jsonl").read_text().splitlines()]
    assert one["note"] == "first wording"
    # the same wording, spaced or cased otherwise, is the same note; a reopened store knows it
    again = Store(tmp_path / "store")
    res = again.write("prices", [plan_price(A, 25, " First  wording")], "t2", "t2")
    assert (res.duplicates, res.unkept) == (1, {})
    # what a reading says of its source is the record's own too; one stored record is named once
    read = {"source_type": "news", "self_reported": False, "as_of": "2025", "quote": "25"}
    res = again.write(
        "prices",
        [plan_price(A, 25, "first wording") | read, plan_price(A, 25, "other"), plan_price(A, 25)],
        "t2",
        "t2",
    )
    assert res.unkept == {1: ["source_type", "self_reported", "as_of", "quote", "note"]}
    assert res.text("prices").count("record 1:") == 1
    # once corrected, the store compares with the correction
    again.change("prices", "lead", lambda r: True, "reworded", ids=[1], new_values={"note": "new"})
    assert again.write("prices", [plan_price(A, 25, "new")], "t2", "t2").unkept == {}
    assert set(READING) <= set(UNIVERSAL)


def test_a_derived_key_given_again_names_its_own_fields_without_a_source(tmp_path):
    store = make(tmp_path)
    store.write("companies", [acme(A)], "t1", "t1")
    fields = {
        "region": {"type": "string", "required": True},
        "total": {"type": "integer"},
        "basis": {"type": "string"},
    }
    store.merge(
        {"regions": {"derived": True, "key": ["region"], "value": ["total"], "fields": fields}}
    )
    how = {"inputs": [{"collection": "companies", "ids": [1]}], "method": "m", "assumptions": ["a"]}
    north = {"region": "north", "total": 4} | how
    store.write("regions", [north | {"basis": "one"}], "lead", None)
    res = store.write("regions", [north | {"basis": "two"}], "lead", None)
    assert (res.duplicates, res.kept, res.unkept) == (1, [1], {1: ["basis"]})
    text = res.text("regions")
    assert "Given again with the same key, a record differs" in text
    assert "from the same source" not in text


def test_without_value_every_field_is_compared(tmp_path):
    """A collection that names no `value` reads as before: a different note is a conflict."""
    store = Store(tmp_path / "store")
    store.merge(prices(None))
    store.write("prices", [plan_price(A, 25, "monthly plan, billed yearly")], "t1", "t1")
    res = store.write(
        "prices", [plan_price(B, 25, "price for the annual billing option")], "t2", "t2"
    )
    assert (res.accepted, res.conflicts) == (0, 1)


def test_an_empty_value_makes_the_key_the_whole_value(tmp_path):
    store = Store(tmp_path / "store")
    store.merge(prices([]))
    store.write("prices", [plan_price(A, 25, "one")], "t1", "t1")
    res = store.write("prices", [plan_price(B, 99, "two")], "t2", "t2")
    assert (res.accepted, res.confirmed, res.conflicts) == (1, 1, 0)
    assert "`prices` (2 records of 1 key), key: product, value: the key alone" in store.describe()


def test_the_run_readme_and_every_agent_see_the_value_fields(make_run):
    run, _ = make_run({})
    run.store.merge(prices())
    assert "`prices` (0 records), key: product, value: price" in readme.render(run)
    assert "`prices` (0 records), key: product, value: price" in run.store.describe()
    run.db.conn.close()


def test_a_number_written_with_a_decimal_point_is_the_same_value(tmp_path):
    """`25.0` and `25` are one number: a second source writing it either way confirms the
    first, in a write and in a correction."""
    store = Store(tmp_path / "store")
    store.merge(prices(None))
    store.write("prices", [plan_price(A, 25)], "t1", "t1")
    res = store.write("prices", [plan_price(B, 25.0)], "t2", "t2")
    assert (res.accepted, res.confirmed, res.conflicts) == (1, 1, 0)
    res = store.change(
        "prices", "lead", lambda r: True, "read again", ids=[1], new_values={"price": 25.0}
    )
    assert res.changed == 1 and res.problems == []
    assert store.write("prices", [plan_price(C, 25.5)], "t3", "t3").conflicts == 1


def test_value_names_fields_of_a_keyed_collection_and_is_fixed_once_it_holds_records(tmp_path):
    spec = prices()["prices"]
    assert schema_problems(prices()) == [] and schema_problems(prices([])) == []
    for why, bad in {
        "not a list": spec | {"value": "price"},
        "not a field": spec | {"value": ["cost"]},
        "not a name": spec | {"value": [["price"]]},
        "null": spec | {"value": None},
        "no key": {k: v for k, v in spec.items() if k != "key"},
    }.items():
        assert schema_problems({"prices": bad}), why
    assert (
        "needs a `key`" in schema_problems({"prices": {"fields": spec["fields"], "value": []}})[0]
    )
    store = Store(tmp_path / "store")
    store.merge(prices(["price", "note"]))
    assert store.merge_problems(prices()) == []  # no records yet: free to change
    store.write("prices", [plan_price(A, 25)], "t1", "t1")
    assert store.merge_problems(prices(["note", "price"])) == []  # the same fields
    for value in (["price"], [], None):
        [problem] = store.merge_problems(prices(value))
        assert "its `key`, `value` and `derived` can't change" in problem, value


def test_counts_say_how_many_keys_the_records_are(tmp_path):
    """A confirmation is a record of its own: the store's description, read by every agent,
    and the run's README say how many values the records hold."""
    store = make(tmp_path)
    store.write("companies", [acme(A), acme(B), acme(C), record("Bolt")], "t1", "t1")
    assert "`companies` (4 records of 2 keys)" in store.describe()
    assert "A count or a total takes one record per key." in prompts.system_prompt(
        config.RunConfig(run_id="x")
    )
