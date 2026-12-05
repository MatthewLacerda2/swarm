"""The copy of what was read, kept with the record: taken through safeio from the
writer's folder, hashed and kept by the store, checked, deleted with its last record."""

from __future__ import annotations

import hashlib
import json
import os
import tracemalloc
from pathlib import Path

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

from taskswarm import config, copies, handlers, orchestrator, prompts, readme
from taskswarm import run as runmod
from taskswarm.copies import HELD, MB, text_of
from taskswarm.run import work_dir
from taskswarm.schema import UNIVERSAL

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
    assert acme["_copy"] == bolt["_copy"] == f"copies/{sha}"
    assert acme["copy_at"] == "<li>Acme</li>" and "copy" not in acme
    save(run, "<p>swapped after the write</p>")
    os.unlink(work_dir(run, "lead") / PAGE)
    data = (run.store.root / acme["_copy"]).read_bytes()
    assert data == HTML.encode() and hashlib.sha256(data).hexdigest() == sha
    # an agent can't point a record at a copy of its choosing: the stamp is the store's
    save(run, HTML)
    forged = read("Coil") | {"_copy": "copies/" + "0" * 64}
    await tool(run, "store_write", records=[forged])
    assert stored(run)[-1]["_copy"] == f"copies/{sha}"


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
    save(run, big, "same.txt")  # the same bytes under another name and suffix
    save(run, "<li>Bolt</li>" + "y" * 700_000, "b.html")
    assert "1 accepted" in (await tool(run, "store_write", records=[read("Acme", "a.html")]))[0]
    text, error = await tool(run, "store_write", records=[read("Bolt", "b.html")])
    assert error and "the run's copies have reached their limit of 1 MB" in text
    again = read("Acme", "same.txt", source="https://example.org/acme")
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


async def test_one_write_holds_a_few_copies_however_many_files_and_spellings_it_names(make_run):
    """Seen in review: copies were held by the path as spelled, so forty spellings of one
    9 MB page held forty copies in memory. A write holds at most HELD."""
    run = lead_run(make_run, copy_max_mb=3)
    size = 2 * MB
    save(run, "<li>Acme</li>" + "x" * size)
    for i in range(4):
        save(run, f"<li>N{i}</li>" + "y" * size, f"p{i}.html")
    acmes = [read("Acme", "./" * i + PAGE, source=f"https://example.com/{i}") for i in range(30)]
    others = [read(f"N{i}", f"p{i}.html") for i in range(4)]
    tracemalloc.start()
    text, _ = await tool(run, "store_write", records=acmes + others)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert "34 accepted" in text and len(kept(run)) == 5
    assert peak < 2 * (HELD + 2) * size, peak  # bytes and text of those held, and the one read


async def test_a_correction_reads_a_shared_copy_once(make_run, monkeypatch):
    run = lead_run(make_run)
    save(run, HTML)
    acmes = [read("Acme", source=f"https://example.com/{i}") for i in range(50)]
    await tool(run, "store_write", records=acmes)
    reads: list[Path] = []
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: reads.append(self) or real(self))
    why = "every page says 3 employees"
    text, error = await tool(
        run, "store_update", where={"name": "Acme"}, set={"employees": 3}, reason=why
    )
    assert not error and "50 records updated" in text
    assert len([p for p in reads if p.parent.name == "copies"]) == 1


async def test_a_later_reading_with_no_room_for_its_copy_is_refused(make_run):
    """Seen in review: the date moved on while the record kept the earlier copy, and the
    agent was not told that the run's copies were full."""
    run = lead_run(make_run, copies_max_mb=1)
    save(run, "<li>Acme</li>" + "a" * 600_000, "a.html")
    save(run, "<li>Acme</li>" + "b" * 600_000, "b.html")
    await tool(run, "store_write", records=[read("Acme", "a.html", retrieved="2026-12-01")])
    first = stored(run)[0]
    later = read("Acme", "b.html", retrieved="2026-12-03")
    text, error = await tool(run, "store_write", records=[later])
    assert error and "1 rejected, 0 already there" in text
    assert "the run's copies have reached their limit of 1 MB" in text
    assert stored(run) == [first] and '  e.g. {"name": "Acme"' in text


async def test_a_page_in_another_encoding_is_refused_until_saved_as_utf8(make_run):
    """Nothing inside a file chooses how it is read: UTF-8, else Windows-1252."""
    run = lead_run(make_run)
    cyrillic = "<td>Газпром</td>"
    save(run, ('<meta charset="windows-1251">' + cyrillic).encode("cp1251"), "cp1251.html")
    save(run, cyrillic, "utf8.html")
    text, error = await tool(
        run, "store_write", records=[read("Acme", "cp1251.html", copy_at=cyrillic)]
    )
    said = "The copy is read as UTF-8, else as Windows-1252: if it is in another encoding, save it as UTF-8"
    assert error and said in text
    rec = read("Acme", "utf8.html", copy_at=cyrillic)
    assert "1 accepted" in (await tool(run, "store_write", records=[rec]))[0]


def test_what_a_file_declares_never_chooses_how_it_is_read():
    """Seen in review: a declared charset could raise out of the write, turn Windows-1252
    letters into control characters, or be taken from a link's query string."""
    hostile = [
        b'<meta charset="undefined"><li>Acme</li> caf\xe9',
        b'<meta charset="unicode_escape">\\u0041cme',
        b"<?xml encoding='utf_7'?>+AEE-cme",
        bytes(range(1, 256)),
    ]
    for data in hostile:
        assert isinstance(text_of(data), str)
    latin = "<p>café €</p><meta charset=iso-8859-1>".encode("cp1252")
    assert "café €" in (text_of(latin) or "")
    linked = '<a href="x?encoding=utf-16">café</a>'.encode("cp1252")
    assert text_of(linked) == '<a href="x?encoding=utf-16">café</a>'
    assert "+AEE-cme" in (text_of(hostile[2]) or "")


async def test_a_new_copy_is_logged_as_stored_and_copy_is_no_field_to_pick_by(make_run):
    run = lead_run(make_run)
    save(run, HTML)
    await tool(run, "store_write", records=[read("Acme")])
    why = "the page was saved again"

    async def logged(**inp) -> list[str]:
        text, error = await tool(run, "store_update", reason=why, **inp)
        assert not error, text
        return json.loads((run.store.root / "changes.jsonl").read_text().splitlines()[-1])["fields"]

    text, error = await tool(
        run, "store_update", where={"copy": PAGE}, set={"kind": "maker"}, reason=why
    )
    assert error and "`where` names fields the collection doesn't have: copy" in text
    assert await logged(ids=[1], set={"copy": PAGE, "kind": "maker"}) == ["kind"]  # the same bytes
    assert await logged(ids=[1], set={"copy": None, "employees": 3}) == ["employees"]
    save(run, "<p><li>Acme</li> again</p>", "new.html")
    assert await logged(ids=[1], set={"copy": "new.html", "kind": "reseller"}) == ["_copy", "kind"]


def test_the_lengths_agents_are_told_are_the_ones_enforced():
    told = prompts.system_prompt(config.RunConfig(run_id="x"))
    for field, said in (
        ("quote", "the words on the page that support it"),
        ("copy_at", "tags and entities included)"),
    ):
        assert f"{said}, up to {UNIVERSAL[field]['max_length']} characters" in told, field


EMAIL = "contato@acme.com.br"


async def test_a_later_reading_is_indexed_and_told_for_what_it_brought(make_run):
    """Seen in review: a later reading's `copy_at` was stored without being looked at for
    personal data; then it was told with every flag the record had, to whoever read it."""
    run = lead_run(make_run)
    save(run, "<li>Acme</li> 9 9999-9999", "a.html")
    save(run, f"<li>Acme</li> {EMAIL}", "b.html")
    first = read("Acme", "a.html", retrieved="2026-12-01", quote="call (61) 9 9999-9999")
    await tool(run, "store_write", records=[first])
    later = read("Acme", "b.html", retrieved="2026-12-03", copy_at=f"<li>Acme</li> {EMAIL}")
    text, _ = await tool(run, "store_write", records=[later])
    assert "1 of those already there were read again, and the `copy_at` you gave for them" in text
    assert "`copy_at`: an e-mail address, in record 1" in text and "`quote`" not in text
    assert sorted(f for f, _ in run.store.personal["companies"][1][1]) == ["copy_at", "quote"]
    # another task's record: its reader is told who decides, and that one what to do
    run.db.add_agent("w2", "worker", "w2")
    (work_dir(run, "w2") / "c.html").write_text(f"<li>Acme</li> {EMAIL} again")
    again = read("Acme", "c.html", retrieved="2026-12-05", copy_at=f"{EMAIL} again")
    text, _, _ = await handlers.handle(
        run, "w2", False, "store_write", {"collection": "companies", "records": [again]}
    )
    assert "Record 1 was read again" in text and "so `lead` was told and decides" in text
    assert "store_update" not in text
    [told] = run.db.all("SELECT body FROM inbox WHERE to_agent = 'lead'")
    assert (
        "`w2` read again records of `companies`" in told["body"] and "store_update" in told["body"]
    )


async def test_a_record_stored_and_read_again_in_one_write_is_told_once(make_run):
    run = lead_run(make_run)
    save(run, "<li>Acme</li> (61) 9 9999-9999 x", "a.html")
    a = read("Acme", "a.html", retrieved="2026-12-01", quote="call (61) 9 9999-9999")
    a2 = read("Acme", "a.html", retrieved="2026-12-02")
    text, _ = await tool(run, "store_write", records=[a, a2])
    assert "1 of the accepted hold what looks like personal data" in text
    assert "read again" not in text
    [event] = run.db.all("SELECT detail FROM events WHERE kind = 'store_write'")
    assert json.loads(event["detail"])["flagged"] == 1


async def test_giving_the_same_copy_again_restores_one_gone_missing(make_run):
    """Seen in review: the store asked for `copy` again, and the same file was taken as no change."""
    run = lead_run(make_run)
    save(run, HTML)
    await tool(run, "store_write", records=[read("Acme")])
    name = stored(run)[0]["_copy"]
    (run.store.root / name).unlink()
    why = "the quote was cut short"
    text, error = await tool(run, "store_update", ids=[1], set={"quote": "x"}, reason=why)
    assert error and "is not in the store: give `copy` again" in text
    text, error = await tool(
        run, "store_update", ids=[1], set={"quote": "y", "copy": PAGE}, reason=why
    )
    assert not error and (run.store.root / name).read_text() == HTML
    assert not (await tool(run, "store_update", ids=[1], set={"quote": "z"}, reason=why))[1]


async def test_records_alternating_between_files_read_each_once(make_run, monkeypatch):
    run = lead_run(make_run)
    save(run, "<li>Acme</li><li>Bolt</li>", "a.html")
    save(run, "<li>Acme</li><li>Bolt</li> b", "b.html")
    save(run, b"%PDF-1.7", "doc.pdf")
    made: list[bytes] = []
    real = copies.made
    monkeypatch.setattr(copies, "made", lambda data, shown: made.append(data) or real(data, shown))
    records = [
        read(name, page, source=f"https://example.com/{page}/{i}")
        for i in range(20)
        for name, page in (("Acme", "a.html"), ("Bolt", "b.html"), ("Coil", "doc.pdf"))
    ]
    text, _ = await tool(run, "store_write", records=records)
    assert "40 accepted, 20 rejected" in text and "`copy` doc.pdf is not text" in text
    assert len(made) == 3  # each file read once, the refused one too
