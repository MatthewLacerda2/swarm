"""The copy of what was read, kept with the record: taken through safeio from the
writer's folder, hashed and kept by the store, checked, deleted with its last record."""

from __future__ import annotations

import hashlib
import json
import os

from conftest import (
    COLLECTIONS,
    GOAL,
    PAGE,
    FakeLLM,
    at,
    lead_script,
    record,
    stored,
    task,
    worker,
)

from taskswarm import config, handlers, orchestrator, prompts, readme
from taskswarm import run as runmod
from taskswarm.run import work_dir

HTML = "<html><body><ul><li>Acme</li><li>Bolt</li><li>Coil</li></ul></body></html>"


def lead_run(make_run, **cfg):
    run, _ = make_run({}, **cfg)
    run.store.merge(COLLECTIONS)
    run.db.add_agent("lead", "lead")
    return run


def save(run, data: str | bytes, name: str = PAGE) -> None:
    path = work_dir(run, "lead") / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())


def read(name: str, copy: str = PAGE, **over) -> dict:
    """A record as the lead gives it, read at the page saved as `copy`."""
    return record(name, copy=copy, **({"copy_at": f"<li>{name}</li>"} | over))


async def tool(run, name: str, **inp) -> tuple[str, bool]:
    text, error, _ = await handlers.handle(
        run, "lead", False, name, {"collection": "companies"} | inp
    )
    return text, error


def kept(run) -> list[str]:
    folder = run.store.root / "copies"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


async def test_the_copy_is_kept_by_the_store_and_named_by_its_hash(make_run):
    """The agent's file can change or go after the write: the kept copy is the bytes read."""
    run = lead_run(make_run)
    save(run, HTML)
    text, error = await tool(run, "store_write", records=[read("Acme"), read("Bolt")])
    assert not error and "2 accepted" in text
    sha = hashlib.sha256(HTML.encode()).hexdigest()
    [acme, bolt] = stored(run)
    assert acme["_copy"] == bolt["_copy"] == f"copies/{sha}.html"
    assert acme["copy_at"] == "<li>Acme</li>" and "copy" not in acme
    save(run, "<p>swapped after the write</p>")
    os.unlink(work_dir(run, "lead") / PAGE)
    data = (run.store.root / acme["_copy"]).read_bytes()
    assert data == HTML.encode() and hashlib.sha256(data).hexdigest() == sha
    # an agent can't point a record at a copy of its choosing: the stamp is the store's
    save(run, HTML)
    forged = read("Coil") | {"_copy": "copies/" + "0" * 64}
    await tool(run, "store_write", records=[forged])
    assert stored(run)[-1]["_copy"] == f"copies/{sha}.html"


async def test_a_record_read_at_a_page_needs_its_copy_and_the_place_in_it(make_run):
    run = lead_run(make_run, copy_max_mb=1)
    save(run, HTML)
    save(run, b"%PDF-1.7 not text", "doc.pdf")
    save(run, b"PNG\0\0\0", "image.png")
    save(run, "", "empty.html")
    save(run, "x" * (1024 * 1024 + 1), "big.txt")
    refused = {
        "`copy` is required for a record read at a web page": record("Acme"),
        "`copy_at` is required with a copy": read("Acme") | {"copy_at": None},
        "`copy_at` is not in the copy": read("Acme", copy_at="<li>Acme Ltd</li>"),
        "`copy_at` occurs 3 times in the copy: give a longer piece": read("Acme", copy_at="<li>"),
        "`copy` doc.pdf is not text": read("Acme", copy="doc.pdf"),
        "`copy` image.png is not text": read("Acme", copy="image.png"),
        "`copy` empty.html is empty": read("Acme", copy="empty.html"),
        "`copy` big.txt is larger than 1 MB, the most one copy can be: keep the part": read(
            "Acme", copy="big.txt"
        ),
        "`copy` nothing.html can't be read": read("Acme", copy="nothing.html"),
    }
    for why, rec in refused.items():
        text, error = await tool(run, "store_write", records=[rec])
        assert error and why in text, (why, text)
    assert kept(run) == [] and run.store.counts["companies"] == 0
    # spacing in `copy_at` may differ from the file's; a page in another encoding is text too
    save(run, "<li>Caf\xe9\n   Acme</li>".encode("cp1252"), "latin.html")
    rec = read("Acme", copy="latin.html", copy_at="<li>Café Acme</li>")
    assert "1 accepted" in (await tool(run, "store_write", records=[rec]))[0]


async def test_a_hostile_path_never_reads_outside_the_writers_folder(make_run):
    """A link out of the folder, a link in a parent, `..`, another agent's folder, an
    absolute path elsewhere and a pipe: each is refused, and nothing outside is kept."""
    run = lead_run(make_run)
    secret = config.RUNS_ROOT.parent / "secret.html"
    secret.write_text("<li>Acme</li> the API key")
    home = work_dir(run, "lead")
    (home / "link.html").symlink_to(secret)
    (home / "up").symlink_to(secret.parent)
    os.mkfifo(home / "pipe.html")
    (work_dir(run, "other") / PAGE).write_text("<li>Acme</li>")
    paths = {
        "link.html": "can't be read",
        "up/secret.html": "can't be read",
        "../other/page.html": "must be inside your folder",
        "/task/work/other/page.html": "must be inside your folder",
        str(secret): "must be inside your folder",
        "pipe.html": "not a regular file",
        "/task/work/lead": "must be inside your folder",
    }
    for path, why in paths.items():
        text, error = await tool(run, "store_write", records=[read("Acme", copy=path)])
        assert error and why in text, (path, text)
    assert kept(run) == [] and run.store.counts["companies"] == 0
    for path in run.store.root.rglob("*"):  # the store holds nothing of the secret
        assert not path.is_file() or b"the API key" not in path.read_bytes(), path


async def test_the_runs_copies_have_a_limit_and_the_same_bytes_are_kept_once(make_run):
    run = lead_run(make_run, copies_max_mb=1)
    big = "<li>Acme</li>" + "x" * 700_000
    save(run, big, "a.html")
    save(run, big, "same.html")
    save(run, "<li>Bolt</li>" + "y" * 700_000, "b.html")
    assert "1 accepted" in (await tool(run, "store_write", records=[read("Acme", "a.html")]))[0]
    text, error = await tool(run, "store_write", records=[read("Bolt", "b.html")])
    assert error and "the run's copies have reached their limit of 1 MB" in text
    again = read("Acme", "same.html", source="https://example.org/acme")
    assert "1 accepted" in (await tool(run, "store_write", records=[again]))[0]
    assert len(kept(run)) == 1 and run.store.copies_bytes == len(big)


async def test_a_deleted_record_takes_its_copy_unless_another_points_at_it(make_run):
    run = lead_run(make_run)
    save(run, HTML)
    save(run, "<li>Coil</li>", "coil.html")
    records = [read("Acme"), read("Bolt"), read("Coil", "coil.html")]
    await tool(run, "store_write", records=records)
    assert len(kept(run)) == 2
    why = "it should never have been stored"
    text, _ = await tool(run, "store_delete", where={"name": "Coil"}, reason=why)
    assert "1 kept copies that no record points at any more were deleted" in text
    assert len(kept(run)) == 1
    text, _ = await tool(run, "store_delete", ids=[1], reason=why)
    assert "were deleted" not in text and len(kept(run)) == 1  # Bolt still points at it
    await tool(run, "store_delete", ids=[2], reason=why)
    assert kept(run) == [] and run.store.copies_bytes == 0
    assert "page.html" in os.listdir(work_dir(run, "lead"))  # the agent's own file is its own


async def test_a_correction_is_checked_against_the_copy_and_can_give_a_new_one(make_run):
    run = lead_run(make_run)
    save(run, HTML)
    await tool(run, "store_write", records=[read("Acme")])
    old = stored(run)[0]["_copy"]
    why = "the page says something else"
    text, error = await tool(
        run, "store_update", ids=[1], set={"copy_at": "<li>Zed</li>"}, reason=why
    )
    assert error and "`copy_at` is not in the copy" in text
    text, error = await tool(run, "store_update", ids=[1], set={"employees": 4}, reason=why)
    assert not error and stored(run)[0]["_copy"] == old  # the copy stays with the record
    save(run, "<p>Acme has <b>5</b> employees</p>", "new.html")
    new = {"copy": "new.html", "copy_at": "<b>5</b>", "employees": 5}
    text, error = await tool(run, "store_update", ids=[1], set=new, reason=why)
    [rec] = stored(run)
    assert not error and rec["_copy"] != old and rec["copy_at"] == "<b>5</b>"
    assert kept(run) == [rec["_copy"].removeprefix("copies/")]
    assert "1 kept copies that no record points at any more were deleted" in text


async def test_a_page_read_again_later_keeps_the_later_copy(make_run):
    run = lead_run(make_run)
    save(run, HTML)
    await tool(run, "store_write", records=[read("Acme", retrieved="2026-11-01")])
    save(run, "<p>today</p><li>Acme</li>", "later.html")
    later = read("Acme", "later.html", retrieved="2026-11-02")
    text, _ = await tool(run, "store_write", records=[later])
    assert "keeps the later `retrieved` and the copy read then" in text
    [rec] = stored(run)
    assert rec["retrieved"] == "2026-11-02" and (run.store.root / rec["_copy"]).read_text() == (
        "<p>today</p><li>Acme</li>"
    )
    assert kept(run) == [rec["_copy"].removeprefix("copies/")]
    log = json.loads((run.store.root / "changes.jsonl").read_text().splitlines()[-1])
    assert log["fields"] == ["_copy", "copy_at", "retrieved"]


async def test_a_store_from_before_copies_reads_and_its_run_resumes(make_run):
    """Records stored before copies were kept read as before: shown, deleted, and corrected
    once given a copy. A copy a crash left with no record is deleted when the run opens."""
    run = lead_run(make_run)
    old = [
        record(n) | {"_id": i, "_by": "w", "_task": "w", "_at": "2026-11-30T00:00:00Z"}
        for i, n in [(1, "Acme"), (2, "Bolt")]
    ]
    (run.store.root / "companies.jsonl").write_text("".join(json.dumps(r) + "\n" for r in old))
    (run.store.root / "copies").mkdir()
    (run.store.root / "copies" / ("1" * 64)).write_text("cut short")
    run.db.conn.close()
    again = runmod.open_run(config.RunConfig(**run.cfg.to_dict()), FakeLLM({}))
    assert kept(again) == [] and again.store.counts["companies"] == 2
    assert again.store.copied("w") == (0, 2)
    assert "has neither" in readme.render(again)
    why = "the page says 4 employees"
    text, error = await tool(again, "store_update", ids=[1], set={"employees": 4}, reason=why)
    assert error and "`copy` is required for a record read at a web page" in text
    save(again, HTML)
    fixed = {"employees": 4, "copy": PAGE, "copy_at": "<li>Acme</li>"}
    assert not (await tool(again, "store_update", ids=[1], set=fixed, reason=why))[1]
    assert not (await tool(again, "store_delete", ids=[2], reason="a reseller, no maker"))[1]
    assert again.store.copied("w") == (1, 0)
    again.db.conn.close()


async def test_the_reviewer_the_agents_and_the_run_folder_are_told(make_run):
    plan = GOAL | {"collections": COLLECTIONS, "tasks": [task("a")]}
    run, fake = make_run({"lead": lead_script(plan), "a": worker(record("Acme"))})
    assert await orchestrator.execute(run) == "done"
    [rec] = stored(run)
    assert rec["copy_at"] == at(record("Acme")) and rec["_copy"].startswith("copies/")
    shown = fake.seen["a.review1"][0]
    assert "# Copies of what was read\n\n1 records of the task point at a copy" in shown
    assert "no copy" not in shown
    system = prompts.system_prompt(run.cfg)
    assert "A copy can be at most 10 MB, and the run's copies 500 MB in all" in system
    text = (run.cfg.run_dir / "README.md").read_text()
    assert (
        "| `store/copies/` |" in text
        and "- `copy_at` (optional): where in the record's copy" in text
    )
