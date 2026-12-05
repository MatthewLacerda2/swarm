"""The run's web searches: counted by a gate between the sandbox and SearXNG, announced
as they run out, refused past the limit. A fake SearXNG, real sandboxes, no API calls."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import urllib.error
import urllib.request

import pytest
from conftest import COLLECTIONS, GOAL, bash, call, lead_script, task

from taskswarm import config, orchestrator, prompts, readme, searches, status


@pytest.fixture
async def searxng(monkeypatch):
    """A stand-in for SearXNG: answers every search with one result that repeats the query."""
    asked = []

    async def serve(reader, writer):
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        target = head.split(" ")[1]
        asked.append(target)
        answer = {
            "results": [{"title": "A page", "url": "https://example.com/a", "content": target}]
        }
        if "blocked" in target:
            answer = {"results": [], "unresponsive_engines": [["google cse", "too many requests"]]}
        body = json.dumps(answer).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
            b"Connection: close\r\n\r\n" % len(body) + body
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(searches, "UPSTREAM", f"http://127.0.0.1:{port}/search")
    yield asked
    server.close()


def _get(port: int, path: str, method: str = "GET"):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e), dict(e.headers)


async def get(gate, path: str, method: str = "GET"):
    return await asyncio.to_thread(_get, gate.port, path, method)


async def test_gate_counts_passes_on_and_refuses(make_run, searxng, monkeypatch):
    run, _ = make_run({}, max_searches=3)
    gate = searches.SearchGate(run)
    await gate.start()
    try:
        assert await get(gate, "/count") == (
            200,
            {"used": 0, "limit": 3},
            (await get(gate, "/count"))[2],
        )
        for n in (1, 2, 3):
            code, data, headers = await get(gate, f"/search?q=truck+{n}&format=json")
            assert code == 200 and data["results"][0]["url"] == "https://example.com/a"
            assert headers["X-Searches-Used"] == str(n) and headers["X-Searches-Limit"] == "3"
        assert searxng == [
            f"/search?q=truck+{n}&format=json" for n in (1, 2, 3)
        ]  # passed on as asked

        code, data, headers = await get(gate, "/search?q=one+more&format=json")
        assert (
            code == 429
            and "3 web searches are used up" in data["error"]
            and headers["X-Searches-Used"] == "3"
        )
        assert len(searxng) == 3  # never reached SearXNG
        # refused, not counted, and logged with what was asked: a further page too
        assert (await get(gate, "/search?q=one+more&pageno=2&format=json"))[0] == 429
        refused = run.db.all("SELECT agent, detail FROM events WHERE kind = 'search_refused'")
        assert [(e["agent"], json.loads(e["detail"])) for e in refused] == [
            (None, {"q": "one more"}),
            (None, {"q": "one more", "page": "2"}),
        ]
        # asking for the count is free, and nothing else is served
        assert (await get(gate, "/count"))[1] == {"used": 3, "limit": 3}
        assert (await get(gate, "/"))[0] == 404 and (await get(gate, "/search?q=x", "POST"))[
            0
        ] == 405

        # the count is the run's, in its database, with what was searched for
        assert run.db.get_meta("searches") == 3 and searches.SearchGate(run).used == 3
        said = [
            json.loads(e["detail"])["q"]
            for e in run.db.all("SELECT detail FROM events WHERE kind = 'search'")
        ]
        assert said == ["truck 1", "truck 2", "truck 3"]
        # the marks passed are given once
        assert gate.crossed() == 100 and gate.crossed() is None
    finally:
        await gate.close()


async def test_a_search_that_got_no_answer_is_not_counted(make_run, monkeypatch):
    run, _ = make_run({}, max_searches=3)
    monkeypatch.setattr(searches, "UPSTREAM", "http://127.0.0.1:9/search")  # nothing listens there
    gate = searches.SearchGate(run)
    await gate.start()
    try:
        code, data, _ = await get(gate, "/search?q=x&format=json")
        assert code == 502 and "did not answer" in data["error"]
        assert gate.used == 0 and gate.crossed() is None
        # logged all the same, with why
        logged = run.db.all("SELECT kind, detail FROM events WHERE kind LIKE 'search%'")
        assert [e["kind"] for e in logged] == ["search_unanswered"]
        why = json.loads(logged[0]["detail"])["why"]
        assert why.startswith("the search service did not answer: ") and "refused" in why
    finally:
        await gate.close()


async def test_no_limit_counts_and_never_refuses(make_run, searxng):
    run, _ = make_run({}, max_searches=0)
    assert "web searches in all" not in prompts.system_prompt(run.cfg)
    gate = searches.SearchGate(run)
    await gate.start()
    try:
        for _ in range(4):
            assert (await get(gate, "/search?q=x&format=json"))[0] == 200
        assert gate.used == 4 and gate.crossed() is None
    finally:
        await gate.close()
    # a run stored before searches had a limit keeps none when it resumes
    old = {k: v for k, v in run.cfg.to_dict().items() if k != "max_searches"}
    assert (
        config.RunConfig.from_dict(old).max_searches == 0
        and config.RunConfig(run_id="x").max_searches == 100
    )


def searches_past_the_limit() -> list:
    """`find`: one search the engines don't answer and five that count, then three past the
    limit of 5, made with `search`, with curl straight to the search port and with `--json`."""
    first = 'search --left; search "blocked maker"; for i in 1 2 3 4; do search "maker $i" | tail -n 1; done; sleep 0.5'
    second = (
        'search "maker 5"; search "maker 6"; echo "exit $?"; '
        "curl -s -o /dev/null -w 'direct %{http_code}\\n' 'http://127.0.0.1:8888/search?q=x&format=json'; "
        "search --json 'maker 7' 2>/dev/null; search --left; sleep 0.5"
    )
    return [
        [bash(first)],
        [bash(second)],
        [bash("echo still here")],
        [call("report", summary="Looked up the makers.", how="Searched.")],
    ]


async def test_a_run_is_told_as_its_searches_run_out_and_then_refused(make_run, searxng):
    run, fake = make_run(
        {
            "lead": lead_script(GOAL | {"collections": COLLECTIONS, "tasks": [task("find")]}),
            "find": searches_past_the_limit(),
        },
        max_searches=5,
    )
    assert "- The run has 5 web searches in all, shared by everyone." in prompts.system_prompt(
        run.cfg
    )
    assert await orchestrator.execute(run) == "done"

    saw = "\n".join(fake.seen["find"])
    # every search says where the count stands, and warns from 80%
    assert "[search 0 of 5 for the whole run, 5 left]" in saw
    assert "[search 3 of 5 for the whole run, 2 left]" in saw
    assert (
        "[search 4 of 5 for the whole run, 1 left: keep them for what can't be found another way]"
        in saw
    )
    assert (
        "https://example.com/a" in saw
        and "[search 5 of 5 for the whole run, 0 left: `search` refuses from now on]" in saw
    )
    # past the limit: refused, whichever way the search is made
    assert (
        "search refused: the run's 5 web searches are used up" in saw
        and "exit 2" in saw
        and "direct 429" in saw
    )
    # a search the engines did not answer is said to be that, and is not counted
    assert (
        "no results, because the search engines did not answer (google cse: too many requests)"
        in saw
    )
    assert len(searxng) == 6 and run.db.get_meta("searches") == 5
    # the worker and the lead are told at the marks; a reviewer is not
    assert (
        sum(
            "Web searches: 80% used (4 of 5 for the whole run, shared by everyone)" in t
            for t in fake.seen["find"]
        )
        == 1
    )
    assert sum("The run's 5 web searches are used up" in t for t in fake.seen["find"]) == 1
    lead_saw = "\n".join(fake.seen["lead"])
    assert (
        "Web searches: 80% used (4 of 5" in lead_saw
        and "The run's 5 web searches are used up" in lead_saw
    )
    assert not any(
        "Web searches" in t or "searches are used up" in t for t in fake.seen["find.review1"]
    )
    assert "Web searches 5 of 5" in status.render("t")


def _logged_at(run, start: dt.datetime, minutes: list[int]) -> None:
    """Set when each search event was logged, in id order: `start` plus so many minutes."""
    events = run.db.all("SELECT id FROM events WHERE kind LIKE 'search%' ORDER BY id")
    for event, m in zip(events, minutes, strict=True):
        run.db.execute(
            "UPDATE events SET created = ? WHERE id = ?",
            ((start + dt.timedelta(minutes=m)).timestamp(), event["id"]),
        )


async def test_the_readme_lists_the_searches_and_marks_the_unanswered_and_refused(
    make_run, searxng
):
    searched = (
        "search 'maker 1'; search --page 2 'maker 1'; search 'blocked maker'; "
        "search 'blocked maker'; search 'the `tick` maker'; "
        "search 'one more'; search 'one more'; search 'last one'; sleep 0.5"
    )
    run, _ = make_run(
        {
            "lead": lead_script(GOAL | {"collections": COLLECTIONS, "tasks": [task("find")]}),
            "find": [[bash(searched)], [call("report", summary="Looked.", how="Searched.")]],
        },
        max_searches=3,
    )
    assert "No web search was logged." in readme.render(run)  # before anyone searched
    assert await orchestrator.execute(run) == "done"

    assert (
        "## Web searches\n\nIn the order they were logged"
        in (run.cfg.run_dir / "README.md").read_text()
    )
    # when each was logged: set to span midnight, so a line names its day
    _logged_at(run, dt.datetime(2026, 12, 5, 23, 57, tzinfo=dt.UTC), [0, 1, 2, 4, 5, 6, 6])
    told = readme.render(run)
    assert (
        "## Web searches\n\nIn the order they were logged, from the `search`, "
        "`search_unanswered` and `search_refused` events in `run.db` (the total of refused "
        "searches from its `search_refusals` meta key). Each line starts with when it was "
        "logged, in UTC: a search when its answer came back, a refused one when it was asked. "
        "3 answered, counted against the run's limit of 3; 2 not answered and not counted; 3 "
        "refused and not counted, because the limit was reached when they were asked, counting "
        "the searches still waiting for their answer. 2 of the 3 refused are listed: the first "
        "ones, and a search refused again, with no search let through in between, only once."
        in told
    )
    assert (
        "1. 2026-12-05 23:57, `maker 1`\n"
        "2. 2026-12-05 23:58, `maker 1`, page 2\n"
        "3. 2026-12-05 23:59 to 2026-12-06 00:01, `blocked maker`: **not answered**, the engines "
        "did not answer (google cse: too many requests) (2 times in a row)\n"
        "4. 2026-12-06 00:02, `the 'tick' maker`\n"
        "5. 2026-12-06 00:03, `one more`: **refused**, the limit was reached when it was asked\n"
        "6. 2026-12-06 00:03, `last one`: **refused**, the limit was reached when it was asked\n"
        in told
    )
    assert run.db.get_meta("searches") == 3 and len(searxng) == 5  # refused never reach it


async def test_what_refused_searches_leave_in_the_run_is_bounded(make_run):
    """A refusal costs no round trip, so a retry loop past the limit can send thousands a
    second: what it leaves in `run.db` and the README is bounded whatever it asks, and the
    total of refusals is kept, across a resume too."""
    run, _ = make_run({}, max_searches=1)
    run.db.set_meta("searches", 1)
    gate = searches.SearchGate(run)
    asked = ["x"] * 5 + [f"q{i}" for i in range(30)]
    for q in asked:
        assert (await gate._answer("GET", f"/search?q={q}&format=json"))[0] == 429
    resumed = searches.SearchGate(run)  # all it keeps is in the database
    for q in ["y"] * 10:
        assert (await resumed._answer("GET", f"/search?q={q}&format=json"))[0] == 429
    logged = [
        json.loads(e["detail"])["q"]
        for e in run.db.all("SELECT detail FROM events WHERE kind = 'search_refused'")
    ]
    assert logged == ["x"] + [f"q{i}" for i in range(searches.REFUSALS_LOGGED - 1)]
    assert run.db.get_meta("search_refusals")["total"] == 45 and gate.used == 1
    told = readme.render(run)
    assert "; 45 refused and not counted" in told and "20 of the 45 refused are listed" in told
    assert ", `q18`: **refused**" in told and "`q19`" not in told


async def test_a_refusal_after_a_search_let_through_is_listed_again(make_run, searxng):
    run, _ = make_run({}, max_searches=1)
    gate = searches.SearchGate(run)
    for q, code in [("x", 200), ("y", 429), ("y", 429)]:
        assert (await gate._answer("GET", f"/search?q={q}&format=json"))[0] == code
    gate.limit = 2  # as after `resume --set max_searches=2`
    for q, code in [("z", 200), ("y", 429)]:
        assert (await gate._answer("GET", f"/search?q={q}&format=json"))[0] == code
    kinds = [
        (e["kind"], json.loads(e["detail"])["q"])
        for e in run.db.all("SELECT kind, detail FROM events ORDER BY id")
    ]
    assert kinds == [
        ("search", "x"),
        ("search_refused", "y"),  # its repeat right after is only counted
        ("search", "z"),
        ("search_refused", "y"),
    ]
    assert "; 3 refused and not counted" in readme.render(run)


async def test_a_run_saved_before_refusals_were_logged_reads_as_before(make_run):
    """A run folder from before `search_refused` was logged: it reached its limit, so some
    searches may have been refused, but none was logged and the README claims none."""
    run, _ = make_run({}, max_searches=2)
    run.db.event(None, "search", {"q": "maker 1"})
    run.db.event(None, "search_unanswered", {"q": "maker 2", "why": "the engines did not answer"})
    run.db.event(None, "search", {"q": "maker 3"})
    run.db.set_meta("searches", 2)
    told = readme.render(run)
    section = told[told.index("## Web searches") :]
    assert (
        "2 answered, counted against the run's limit of 2; 1 not answered and not counted. "
        "A search not answered says nothing about what is published.\n\n1. " in section
    )
    assert re.search(
        r"\n1\. [-\d]{10} \d\d:\d\d, `maker 1`\n2\. [-\d]{10} \d\d:\d\d, `maker 2`: \*\*not "
        r"answered\*\*, the engines did not answer\n3\. [-\d]{10} \d\d:\d\d, `maker 3`",
        section,
    )  # its events always had a time, so it shows too
    assert "refused and not counted" not in section and "**refused**" not in section
