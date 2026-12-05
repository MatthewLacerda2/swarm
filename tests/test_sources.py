"""What a record says about its source: what kind it is, whether it is the subject
speaking about itself, and the date its information refers to; a table in the run's
--data folder as a source; and a store written before those fields existed."""

from __future__ import annotations

import json

from conftest import COLLECTIONS, GOAL, call, lead_script, record, stored, task

from taskswarm import config, orchestrator, prompts, readme
from taskswarm.schema import SOURCE_TYPES, UNIVERSAL, schema_problems
from taskswarm.store import Store
from taskswarm.tools import TOOLS

NEW = ("source_type", "self_reported", "as_of")


def make(tmp_path, data=None, collections=COLLECTIONS) -> Store:
    store = Store(tmp_path / "store", data)
    store.merge(collections)
    return store


def refusal(store: Store, rec, collection="companies") -> str:
    """Why the store refused the record, or "" when it took it."""
    res = store.write(collection, [rec], "t1", "t1")
    return next(iter(res.reasons), "")


def test_each_new_field_is_required_and_says_what_it_is_for(tmp_path):
    store = make(tmp_path)
    for name in NEW:
        why = refusal(store, {k: v for k, v in record("Acme").items() if k != name})
        assert why == f"`{name}` is required: {UNIVERSAL[name]['about']}"
    assert "one of register, filing, own" in UNIVERSAL["source_type"]["about"]
    # a derived record names its inputs instead (test_derivations.py)
    totals = {"totals": {"derived": True, "fields": {"n": {"type": "integer", "required": True}}}}
    assert "`inputs` is required" in refusal(make(tmp_path, collections=totals), {"n": 3}, "totals")


def test_the_values_a_source_can_be_described_with(tmp_path):
    store = make(tmp_path)
    good = {
        "as_of": ["2021", "2021-06", "2021-06-30", "unknown", "2031"],
        "source_type": SOURCE_TYPES,
    }
    for field, values in good.items():
        for value in values:
            assert refusal(store, record(f"A{value}", **{field: value})) == "", value
    bad = {
        # `$` would let the trailing newline through: "2021-06-30\n" is stored as another date
        "as_of": ["2021-13", "2021-02-30", "21", "2021-6", "last year", "", 2021, "Unknown"]
        + ["2021-06-30\n"],
        "retrieved": ["2026-11-01\n"],
        "source_type": ["blog", "Register", ""],
        "self_reported": ["yes", 1, None],
    }
    for field, values in bad.items():
        for value in values:
            assert refusal(store, record("B", **{field: value})), (field, value)
    assert "YYYY-MM-DD, YYYY-MM or YYYY, or `unknown`" in refusal(
        store, record("B", as_of="2021-6")
    )
    assert "must be one of" in refusal(store, record("B", source_type="blog"))
    assert schema_problems({"companies\n": COLLECTIONS["companies"]})


def test_a_table_in_the_data_folder_is_a_source(tmp_path):
    data = tmp_path / "data"
    (data / "receita").mkdir(parents=True)
    (data / "receita" / "est.parquet").write_bytes(b"PAR1")
    # a link out of the user's folder says nothing about the host; one inside it is a table
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "secret").write_text("x")
    (data / "big").symlink_to(tmp_path / "home")
    (data / "alias").symlink_to("receita")
    store = make(tmp_path, data)
    table = {
        "source": "data:receita/est.parquet",
        "source_type": "register",
        "self_reported": False,
    }
    assert refusal(store, record("Acme", **table)) == ""
    assert refusal(store, record("Bolt", **table | {"source": "data:receita"})) == ""
    assert refusal(store, record("Dent", **table | {"source": "data:alias/est.parquet"})) == ""
    for source, why in {
        "data:receita/nothing.parquet": "which is not in /task/data",
        "data:big/secret": "which is not in /task/data",
        "data:\ud800": "which is not in /task/data",
        "data:/task/data/receita": "no leading /task/data or /",
        "data:../store/companies.jsonl": "no `..`",
        "data:receita/": "path under /task/data",
        "data:": "path under /task/data",
        "file:///task/data/receita": "in a run given a folder of data, `data:<path>`",
    }.items():
        assert why in refusal(store, record("Coil", **table | {"source": source})), source
    assert refusal(store, record("Coil", **table | {"source_type": "own"})) == (
        "`source_type` must be `register` for a record read from a table in /task/data"
    )
    # a run without a data folder can't name one
    assert "this run was given no folder of data" in refusal(
        make(tmp_path / "bare"), record("Acme", **table)
    )
    # a derived record may name the table it was computed from
    totals = {"totals": {"derived": True, "fields": {"n": {"type": "integer", "required": True}}}}
    derived = make(tmp_path / "derived", data, totals)
    how = {"method": "counted the rows", "assumptions": ["the table is complete"]}
    rows = {"inputs": [{"table": "data:receita", "rows": "all"}]}
    assert refusal(derived, {"n": 3, "source": "data:receita"} | how | rows, "totals") == ""


async def test_a_run_given_a_data_folder_checks_its_tables(make_run, tmp_path):
    """The Store a run opens knows the run's --data folder, on resume too."""
    (tmp_path / "lib" / "cnes").mkdir(parents=True)
    table = {
        "source": "data:cnes",
        "source_type": "register",
        "self_reported": False,
        "as_of": "2026-09",
    }
    run, fake = make_run(
        {
            "lead": lead_script(GOAL | {"collections": COLLECTIONS, "tasks": [task("find")]}),
            "find": [
                [call("store_write", collection="companies", records=[record("Acme", **table)])],
                [
                    call(
                        "store_write",
                        collection="companies",
                        records=[record("Bolt", source="data:x")],
                    )
                ],
                [call("report", summary="Stored one maker, read from the CNES table.")],
            ],
        },
        data_dir=str(tmp_path / "lib"),
    )
    assert await orchestrator.execute(run) == "done"
    assert [(r["name"], r["source"]) for r in stored(run)] == [("Acme", "data:cnes")]
    assert any("`source` names `x`, which is not in /task/data" in t for t in fake.seen["find"])
    assert run.store.data == tmp_path / "lib"
    assert "names it in `source` as `data:`" in prompts.system_prompt(run.cfg)


def test_a_store_from_before_the_new_fields_still_reads(tmp_path):
    """Records written before `source_type`, `self_reported` and `as_of` load and count as they
    are and can be deleted. A new record needs the three, and so does an old one corrected:
    the update that supplies them passes."""
    store = make(tmp_path)
    old = [
        {k: v for k, v in record(n).items() if k not in NEW} | {"_id": i}
        for i, n in ((1, "Acme"), (2, "Bolt"))
    ]
    (store.root / "companies.jsonl").write_text("".join(json.dumps(r) + "\n" for r in old))
    again = Store(tmp_path / "store")
    assert again.counts["companies"] == 2
    assert again.write("companies", [record("Acme")], "t", "t").duplicates == 1
    assert "`as_of` is required" in refusal(
        again, {k: v for k, v in record("Coil").items() if k != "as_of"}
    )

    def update(new_values: dict):
        return again.change(
            "companies",
            "lead",
            lambda r: True,
            "the page gives a date",
            ids=[1],
            new_values=new_values,
        )

    # one refusal names all three, so the fix takes one try
    assert update({"employees": 3}).problems == [
        "record 1: " + "; ".join(f"`{n}` is required: {UNIVERSAL[n]['about']}" for n in NEW)
    ]
    assert update({"employees": 3} | {k: record("Acme")[k] for k in NEW}).changed == 1
    assert again.change("companies", "lead", lambda r: True, "Bolt resells", ids=[2]).changed == 1


def test_a_collection_that_declared_a_now_universal_field_keeps_its_own(tmp_path):
    """Two real runs declared their own `as_of` (a free string in one). A resumed run checks
    it as declared and may still re-plan the collection (a field of a collection with
    records can't be removed); a new collection may not declare it."""
    facts = {
        "facts": {
            "fields": {"fact": {"type": "string", "required": True}, "as_of": {"type": "string"}}
        }
    }
    store = make(tmp_path, collections=facts)
    rec = {k: v for k, v in record("x").items() if k not in ("name", "as_of")} | {"fact": "a"}
    assert refusal(store, rec | {"as_of": "undated snapshot"}, "facts") == ""
    assert refusal(store, rec | {"fact": "b"}, "facts") == ""
    assert "don't declare them" in schema_problems(facts)[0]
    store.write("facts", [rec], "t1", "t1")
    grown = {"facts": {"fields": facts["facts"]["fields"] | {"unit": {"type": "string"}}}}
    assert store.merge_problems(grown) == []
    assert "don't declare them" in store.merge_problems({"other": facts["facts"]})[0]


def test_every_agent_and_the_run_folder_are_told_the_fields(make_run):
    run, _ = make_run({})
    run.store.merge(COLLECTIONS)
    tools = {t["name"]: json.dumps(t) for t in TOOLS}
    told = {
        "the system prompt": prompts.system_prompt(config.RunConfig(run_id="x")),
        "store_write": tools["store_write"],
        "plan": tools["plan"],
        "the run's README": readme.render(run),
    }
    for where, text in told.items():
        for name in (n for n, spec in UNIVERSAL.items() if spec.get("required")):
            assert f"`{name}`" in text, (where, name)
    for kind in SOURCE_TYPES:
        assert f"`{kind}`" in told["the system prompt"], kind
    assert "has none of the three" in told["the run's README"]
