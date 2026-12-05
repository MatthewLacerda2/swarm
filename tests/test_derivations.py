"""A derived record names what it was computed from: the gate refuses one without its
inputs, method and assumptions, or whose inputs aren't there; a change to an input says
which derived records rested on it, and their owners are told; a reviewer is shown them
beside their inputs; a store from before reads and its run reopens."""

from __future__ import annotations

import json

from conftest import COLLECTIONS, GOAL, FakeLLM, call, lead_script, record, task

from taskswarm import config, handlers, orchestrator, plan, prompts, readme
from taskswarm import run as runmod
from taskswarm.config import MESSAGE_CHARS
from taskswarm.derivations import DERIVATION, SENTENCE_CHARS, _values, listed_derived
from taskswarm.schema import schema_problems
from taskswarm.store import Store
from taskswarm.store_tools import CUT

TOTALS = {
    "totals": {
        "derived": True,
        "description": "Makers per kind",
        "key": ["kind"],
        "fields": {"kind": {"type": "string", "required": True}, "n": {"type": "integer"}},
    }
}
HOW = {"method": "counted the makers of each kind", "assumptions": ["every maker is stored"]}


def total(kind: str, *ids: int, **over) -> dict:
    return (
        {"kind": kind, "n": len(ids), "inputs": [{"collection": "companies", "ids": list(ids)}]}
        | HOW
        | over
    )


def make(tmp_path, data=None) -> Store:
    store = Store(tmp_path / "store", data)
    store.merge(COLLECTIONS | TOTALS)
    store.write("companies", [record("Acme"), record("Bolt"), record("Coil")], "t1", "t1")
    return store


def refusal(store: Store, rec: dict, collection: str = "totals") -> str:
    return next(iter(store.write(collection, [rec], "t2", "t2").reasons), "")


def test_the_gate_refuses_a_derived_record_without_what_it_was_computed_from(tmp_path):
    store = make(tmp_path)
    assert refusal(store, {"kind": "maker"}) == "; ".join(
        f"`{n}` is required: {spec['about']}" for n, spec in DERIVATION.items()
    )
    for over, why in {
        "inputs": ([], "must be a list of what the record was computed from"),
        "assumptions": ([], "must be a list of sentences, at least one"),
        "method": ("", "`method` must be a non-empty string"),
    }.items():
        assert why[1] in refusal(store, total("maker", 1) | {over: why[0]}), over
    for inputs, why in [
        ([{"collection": "companies"}], "must be a list of what the record was computed from"),
        ([{"collection": "companies", "ids": []}], "without its `ids`"),
        (
            [{"collection": "people", "ids": [1]}],
            "names collection `people`, which the store doesn't have",
        ),
        (
            [{"collection": "companies", "ids": [1, 7, 9]}],
            "names `companies` records 7, 9, which are not in",
        ),
        ([{"table": "data:receita", "rows": "all"}], "this run was given no folder of data"),
        ([{"table": "receita", "rows": "all"}], "names a table as `data:<path>`"),
        ([{"collection": "companies", "ids": ["1"]}], 'gives the `ids` of `companies` as ["1"]'),
    ]:
        assert why in refusal(store, total("maker") | {"inputs": inputs}), inputs
    # a record read at a source names no inputs, and a derived collection doesn't declare them
    assert "only a record of a derived collection names its `inputs`" in refusal(
        store, record("Dent") | {"inputs": []}, "companies"
    )
    assert schema_problems({"t": TOTALS["totals"] | {"fields": {"method": {"type": "string"}}}})
    assert schema_problems({"t": {"fields": {"method": {"type": "string"}}}}) == []
    assert refusal(store, total("maker", 1, 2)) == ""
    # a deleted record's number is gone for good
    store.change("companies", "lead", lambda r: True, "Coil was a typo", ids=[3])
    assert "records 3, which are not in" in refusal(store, total("reseller", 3))


def test_rows_of_a_data_table_are_an_input(tmp_path):
    data = tmp_path / "data"
    (data / "receita").mkdir(parents=True)
    store = make(tmp_path, data)
    rows = {"table": "data:receita", "rows": "kind = maker"}
    assert refusal(store, total("maker") | {"inputs": [rows]}) == ""
    for over, why in [
        ({"table": "data:nothing"}, "`inputs` names `nothing`, which is not in /task/data"),
        ({"table": "data:../store"}, "no `..`"),
        ({"rows": " "}, "names `data:receita` without its `rows`"),
        ({"rows": ["k1"]}, 'gives the `rows` of `data:receita` as ["k1"]: write'),
    ]:
        assert why in refusal(store, total("reseller") | {"inputs": [rows | over]}), over


def test_a_change_to_an_input_names_the_derived_records_that_rested_on_it(tmp_path):
    store = make(tmp_path)
    store.write("totals", [total("maker", 1, 2), total("reseller", 3)], "t2", "t2")
    res = store.change(
        "companies", "t1", lambda r: True, "Bolt resells", ids=[2], new_values={"kind": "reseller"}
    )
    assert res.rested_on == [("totals", store_line(store, "totals", 0))]
    assert (
        "1 derived records were computed from them, and stay as they are: `totals` record 1 (task `t2`)"
        in (res.text("companies", "update"))
    )
    res = store.change(
        "companies", "t1", lambda r: True, "Acme and Coil are gone", where={"_task": "t1"}
    )
    assert [r["_id"] for _, r in res.rested_on] == [1, 2]
    log = [json.loads(x) for x in (store.root / "changes.jsonl").read_text().splitlines()]
    assert [e.get("rested_on") for e in log] == [{"totals": [1]}, {"totals": [1, 2]}]
    # the derived records stay, and their reviewer sees what became of their inputs
    assert store.counts["totals"] == 2 and store.counts["companies"] == 0
    shown = listed_derived(store.derived_of("t2"))
    assert "`companies` record 1: no longer in the store" in shown
    assert "Method: counted the makers of each kind\n  Assumptions: every maker is stored" in shown


def store_line(store: Store, name: str, n: int) -> dict:
    return json.loads((store.root / f"{name}.jsonl").read_text().splitlines()[n])


def teams(make_run):
    """Tasks `a` and `b` under the lead, `b` split into `b.x` and `b.y`; `a` stored Acme
    and Bolt, and `b`, `b.x` and `a` each a total computed from them."""
    run, _ = make_run({})
    ok, _ = plan.apply(
        run, GOAL | {"collections": COLLECTIONS | TOTALS, "tasks": [task("a"), task("b")]}
    )
    assert ok
    run.db.update_task("b", status="running")
    assert plan.apply(run, {"tasks": [task("x"), task("y")]}, owner="b")[0]
    for tid in ("a", "b", "b.x"):
        run.db.add_agent(tid, "worker", tid)
        run.db.update_task(tid, status="running")
    run.db.add_agent("lead", "lead")
    run.store.write("companies", [record("Acme"), record("Bolt")], "a", "a")
    run.store.write("totals", [total("maker", 1)], "b", "b")
    run.store.write("totals", [total("reseller", 2)], "b.x", "b.x")
    run.store.write("totals", [total("other", 1)], "a", "a")
    return run


async def test_the_owner_of_a_derived_record_is_told_when_its_input_changes(make_run):
    run = teams(make_run)
    delete = {"collection": "companies", "ids": [1, 2], "reason": "both were resellers"}
    text, err, _ = await handlers.handle(run, "a", False, "store_delete", delete)
    assert not err and "3 derived records were computed from them" in text
    # `a` is asked to check only the record it can change
    assert "Check that those you can change still hold (`totals` record 3 (task `a`))" in text
    # b's records go to b's owner, the lead; b.x's to b, whose task runs; a's own to nobody
    assert "Told: `lead`, `b`, who own the tasks that wrote them." in text
    [to_lead] = run.db.take_inbox("lead")
    assert "`a` deleted records of `companies` (reason: both were resellers)" in to_lead["body"]
    assert "`totals` record 1 (task `b`)" in to_lead["body"]
    [to_b] = run.db.take_inbox("b")
    assert "`totals` record 2 (task `b.x`)" in to_b["body"] and not run.db.take_inbox("a")


async def test_a_reviewer_is_shown_each_derived_record_beside_its_inputs(make_run):
    steps = [
        [call("store_write", collection="totals", records=[total("maker", 1, 2)])],
        [call("report", summary="Counted the makers.", how="From the stored companies.")],
    ]
    plan_input = GOAL | {
        "collections": COLLECTIONS | TOTALS,
        "tasks": [task("a"), task("b", ["a"])],
    }
    scripts = {
        "lead": lead_script(plan_input),
        "a": [
            [
                call(
                    "store_write",
                    collection="companies",
                    records=[record("Acme", employees=3), record("Bolt")],
                )
            ],
            [call("report", summary="Stored two.", how="Read each site.")],
        ],
        "b": steps,
    }
    run, fake = make_run(scripts)
    assert await orchestrator.execute(run) == "done"
    shown = fake.seen["b.review1"][0]
    assert "# Values the task computed" in shown
    assert '- `totals` record 1: {"kind": "maker", "n": 2}' in shown
    assert (
        "  - `companies` record 1, task `a`: https://example.com/Acme (own, self-reported, as of 2026-10): "
        '{"name": "Acme", "employees": 3}'
    ) in shown
    assert "Values the task computed" not in fake.seen["a.review1"][0]


async def test_a_long_reason_is_cut_in_the_message_and_kept_whole_in_the_log(make_run):
    run = teams(make_run)
    reason = "why " * 12_500
    delete = {"collection": "companies", "ids": [1], "reason": reason}
    await handlers.handle(run, "a", False, "store_delete", delete)
    [to_lead] = run.db.take_inbox("lead")
    assert len(to_lead["body"]) <= MESSAGE_CHARS and CUT in to_lead["body"]
    assert "These derived records were computed from them" in to_lead["body"]
    [log] = [json.loads(x) for x in (run.store.root / "changes.jsonl").read_text().splitlines()]
    assert log["reason"] == reason.strip()


def test_a_re_read_is_no_change_of_an_input_and_a_correction_is(tmp_path):
    store = make(tmp_path)
    store.write("totals", [total("maker", 1), total("reseller", 2)], "t2", "t2")
    later = record("Acme", retrieved="2026-11-20")
    assert store.write("companies", [later], "t3", "t3").duplicates == 1
    assert "changed after" not in listed_derived(store.derived_of("t2"))
    fix = {"employees": 4}
    store.change("companies", "t1", lambda r: True, "Acme has four", ids=[1], new_values=fix)
    shown = listed_derived(store.derived_of("t2")).split("`totals` record 2")
    assert "changed after the derived record was written" in shown[0]
    assert "changed after" not in shown[1]
    # once the derived record is corrected, it was written after its input changed
    store.change("totals", "t2", lambda r: True, "recounted with 4", ids=[1], new_values={"n": 1})
    assert "changed after" not in listed_derived(store.derived_of("t2"))


def test_a_value_too_long_to_show_is_left_out_whole():
    rec = {"a": 1234, "b": "x" * 300, "c": 5}
    assert (
        _values(rec, ["a", "b", "c"], 200)
        == '{"a": 1234, "c": 5} and 1 more fields, in /task/store'
    )


def test_a_derived_key_given_again_says_the_stored_record_kept_its_inputs(tmp_path):
    store = make(tmp_path)
    store.write("totals", [total("maker", 1, 2)], "t2", "t2")
    res = store.write("totals", [total("maker", 2, 3)], "t3", "t3")
    assert (res.accepted, res.duplicates) == (0, 1)
    assert "stored record 1 already holds the same key with the same values" in res.text("totals")
    assert "One source read twice" not in res.text("totals")
    assert store_line(store, "totals", 0)["inputs"] == [{"collection": "companies", "ids": [1, 2]}]


def test_agents_are_told_the_limits_on_method_and_assumptions():
    told = prompts.system_prompt(config.RunConfig(run_id="x"))
    assert f"at least one, a sentence each, up to {SENTENCE_CHARS} characters each" in told
    assert f"in a sentence, up to {SENTENCE_CHARS} characters" in told
    assert f"at most {SENTENCE_CHARS} characters" in DERIVATION["assumptions"]["about"]


def test_a_store_from_before_derived_inputs_reads_and_its_run_reopens(make_run):
    """A derived record stored before inputs were asked for has none: it reads, is shown
    as such, can be deleted, and a correction of it must give all three fields."""
    run, _ = make_run({})
    run.store.merge(COLLECTIONS | TOTALS)
    old = {
        "kind": "maker",
        "n": 4,
        "_id": 1,
        "_by": "w",
        "_task": "w",
        "_at": "2026-11-30T00:00:00Z",
    }
    (run.store.root / "totals.jsonl").write_text(json.dumps(old) + "\n")
    run.db.conn.close()
    again = runmod.open_run(config.RunConfig(**run.cfg.to_dict()), FakeLLM({}))
    assert again.store.counts["totals"] == 1
    assert "A derived record stored before task-swarm asked for these" in readme.render(again)
    assert "It names no inputs: it was stored before" in listed_derived(again.store.derived_of("w"))

    def update(**values):
        return again.store.change(
            "totals", "lead", lambda r: True, "recounted", ids=[1], new_values=values
        )

    assert update(n=5).problems == [
        "record 1: "
        + "; ".join(f"`{n}` is required: {spec['about']}" for n, spec in DERIVATION.items())
    ]
    again.store.write("companies", [record("Acme")], "lead", None)
    assert update(**total("maker", 1)).changed == 1
    assert (
        again.store.change("totals", "lead", lambda r: True, "not needed now", ids=[1]).changed == 1
    )
    again.db.conn.close()
