"""The README.md of a run's folder: what the run was and where everything in it is.

Written by the tool, never by an agent, from what the database and the store hold, so
it is the same for every run and can't drift from the files. It is rewritten each time
the run starts or stops. Whoever opens the folder later (a person, or an agent of
another run given it as data) reads this first and knows where to look.
"""

from __future__ import annotations

import datetime as dt
import json

from .copies import MB
from .derivations import DERIVATION
from .observations import counted
from .personal import KINDS
from .run import Run
from .schema import UNIVERSAL

STATUS = {
    "done": "done: the final review passed",
    "done_with_gaps": "done, with gaps: the final review found the result right, but not everything asked for "
    "could be delivered",
    "done_unverified": "finished, but the final review did not pass",
    "paused": "paused at the hard stop; `task-swarm resume` continues it",
    "stalled": "stalled: the lead stopped acting",
    "failed": "failed",
    "interrupted": "interrupted; `task-swarm resume` continues it",
    "running": "running, or killed while running; `task-swarm resume` continues it",
}


def _when(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.UTC).strftime("%Y-%m-%d %H:%M UTC")


def render(run: Run) -> str:
    db, cfg = run.db, run.cfg
    status = db.get_meta("status")
    reason = db.get_meta("status_reason")
    first = db.value("SELECT MIN(created) FROM agents")
    models = f"lead {cfg.lead_model}, workers and reviewers {cfg.worker_model}"
    others = sorted(
        {t["model"] for t in db.tasks() if t["model"] and t["model"] != cfg.worker_model}
    )
    if others:
        models += f" (some tasks on {', '.join(others)}; the task list says which)"
    if db.find_agent("planner") is not None:
        # a run given a planner has a goal only once the planner's plan was accepted
        drafted = f"plan drafted by {cfg.plan_model}"
        if not db.get_meta("goal"):
            drafted = f"planner {cfg.plan_model} (no plan yet)"
        models = f"{drafted}, " + models
    out = [
        f"# Run `{cfg.run_id}`",
        "Written by task-swarm each time the run starts or stops; edits are overwritten.",
        "\n".join(
            [
                f"- Status: {STATUS.get(status, status)}" + (f" ({reason})" if reason else ""),
                f"- Started: {_when(first) if first else 'not yet'}",
                f"- Spent: US$ {db.total_spent():.3f} of a budget of US$ {cfg.run_budget:.2f}",
                f"- Models: {models}",
            ]
        ),
        f"## The task, as the user gave it\n\n{db.get_meta('task')}",
    ]
    if goal := db.get_meta("goal"):
        out.append(
            f"## What the team set out to deliver\n\nGoal: {goal}\n\nDone when: {db.get_meta('done_when')}"
        )

    deliverable = db.get_meta("deliverable")
    where = []
    if deliverable:
        where.append(f"| `deliverable/{deliverable['file']}` | The result the lead handed in |")
    where += [
        f"| `store/{name}.jsonl` | {counted(n, run.store.keys.get(name))}: "
        f"{run.store.schema[name].get('description') or name} |"
        for name, n in run.store.counts.items()
    ]
    if run.store.schema:
        where.append(
            "| `store/schema.json` | The fields of every collection, as declared in the plan |"
        )
        where.append(
            f"| `store/signals.jsonl` | {run.store.signals} records that conflicted with a stored one |"
        )
        where.append(
            f"| `store/changes.jsonl` | {run.store.changes} corrections: which records were updated or "
            "deleted, by whom and why, and which derived records were computed from them (`rested_on`) |"
        )
        where.append(
            f"| `store/copies/` | {run.store.copies_bytes / MB:,.1f} MB of copies of what was read, each kept "
            "with the records that point at it (`_copy`) and named by its SHA-256 |"
        )
    chans = db.all(
        "SELECT c.name, c.created, c.created_by, COUNT(p.id) AS n FROM channels c"
        " LEFT JOIN posts p ON p.channel = c.name GROUP BY c.name ORDER BY c.created"
    )
    where += [
        f"| `channels/{c['name']}.jsonl` | {c['n']} tips agents posted for each other |"
        for c in chans
    ]
    where += [
        "| `work/<agent>/` | Each agent's own files: downloads, scripts, notes |",
        "| `outputs/<agent>/NNNN.txt` | The full output of every command an agent ran |",
        "| `run.db` | SQLite: the plan (`tasks`), every conversation (`messages`), costs (`usage`), commands, "
        "what happened when, web searches included (`events`) |",
    ]
    out.append("## Where things are\n\n| Path | What it holds |\n|---|---|\n" + "\n".join(where))

    if run.store.schema:
        universal = "\n".join(
            f"- `{name}`{'' if spec.get('required') else ' (optional)'}: {spec['about']}"
            for name, spec in UNIVERSAL.items()
        )
        derivation = "\n".join(f"- `{name}`: {spec['about']}" for name, spec in DERIVATION.items())
        out.append(
            "## The store\n\nOne JSON object per line. Unless a collection is derived, every record carries "
            f"these fields beside its collection's own:\n\n{universal}\n\nA record stored before task-swarm "
            "asked for `source_type`, `self_reported` and `as_of` (December 2026) has none of the three. The tool "
            "adds `_id` (the record's number), `_by` (the agent), `_task` and `_at` (when it was stored), "
            "and `_edited_by` and `_edited_at` on a record that was corrected.\n\nA record read at a web page "
            "points at a copy of what the agent read there (`_copy`, a file in `store/copies/` named by the SHA-256 "
            "of its bytes, so `sha256sum` shows it did not change after it was stored), and says where in it the "
            "value is (`copy_at`). The copy shows what the agent saved, not that the page served it. A record "
            "stored before task-swarm kept copies (December 2026) has neither.\n\nA record is a value as one "
            "source gave it. Records with the same key agree on the collection's `value` fields (below, after its "
            "key; every field it declares, where it names none), and each was read at a different source: all of "
            "them are the sources behind that value. Any other field is each record's own. A store written "
            "before task-swarm kept a second source (December 2026) has one record per key.\n\nA record of "
            "a derived collection was computed from other records, not read at a source. Instead of the fields "
            f"above, it carries:\n\n{derivation}\n\nA derived record stored before task-swarm asked for "
            "these (December 2026) has none of them.\n\n" + run.store.describe()
        )
        out.append(_personal(run))

    tasks = db.tasks()
    if tasks:
        lines = []
        for t in tasks:
            gaps = t["gaps"] if t["status"] in ("done", "partial") else None
            line = f"- `{t['id']}` ({t['status']}{', with gaps' if gaps and t['status'] == 'done' else ''}): {t['title']}"
            note = (
                t["summary"]
                if t["status"] == "done"
                else t["findings"]
                if t["status"] == "failed"
                else None
            )
            if note:
                line += "\n  " + " ".join(note.split())[:400]
            if gaps:
                line += "\n  Asked for and not delivered: " + " ".join(gaps.split())[:400]
            if t["model"] and t["model"] != run.cfg.worker_model:
                line += f"\n  Ran on {t['model']}."
            if t["checkpoint"]:
                line += (
                    f"\n  Checkpoint: {' '.join(t['checkpoint'].split())[:300]} Reviewer's answer: "
                    f"{t['holds'] or 'none yet'}."
                )
                rulings = [
                    d
                    for d in json.loads(t["decisions"] or "[]")
                    if d.startswith("Ruling on the checkpoint: ")
                ]
                if rulings:
                    line += " " + " ".join(rulings[-1].split())[:400]
            lines.append(line)
        out.append(
            "## Tasks\n\nA task's files are in `work/<task id>/` and its records have that `_task`.\n\n"
            + "\n".join(lines)
        )
    if chans:
        out.append(
            "## Channels\n\n"
            + "\n".join(
                f"- `{c['name']}`: {c['n']} posts, created {_when(c['created'])} by `{c['created_by']}`"
                for c in chans
            )
        )
    out.append(_searches(run))
    if deliverable:
        out.append(f"## What the lead said about the result\n\n{deliverable['summary']}")
    if findings := db.get_meta("final_findings"):
        out.append(f"## What the final reviewer found\n\n{findings}")
    return "\n\n".join(out) + "\n"


def _personal(run: Run) -> str:
    """What the store recognised as personal data in the records it holds now (personal.py)."""
    counts = run.store.personal_counts()
    lines = [
        f"- `{name}`: {n:,} of its {run.store.counts[name]:,} records ("
        + ", ".join(f"{KINDS[k]} in {kinds[k]:,}" for k in KINDS if kinds[k])
        + ")"
        for name, (n, kinds) in counts.items()
    ]
    return (
        "## Personal data\n\nWhen a record is written or changed, the store looks in every field for what a "
        "pattern can recognise as personal data: a CPF whose check digits are right, an e-mail address, a "
        "Brazilian phone number. A person's name is not looked for. The store flags and never refuses: the agent "
        "that stored the record was asked to keep it only if its task needed it, and the reviewer of the task that "
        "stored it was shown it; a record the lead stored belongs to no task, and no reviewer was shown it. A match is not proof: a company's own phone number or address matches too, and about 1 in 100 "
        "other 11-digit numbers passes a CPF's check digits. A record "
        "stored before task-swarm looked (December 2026) is counted the same way, though nobody was asked about "
        "it. The records that hold some now:\n\n" + ("\n".join(lines) or "- none")
    )


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _at(t: float, since: float | None = None) -> str:
    """When a search was logged, in UTC to the minute like the rest of the README; only the
    time when it is the same day as `since`."""
    at = dt.datetime.fromtimestamp(t, dt.UTC)
    same_day = since is not None and dt.datetime.fromtimestamp(since, dt.UTC).date() == at.date()
    return at.strftime("%H:%M" if same_day else "%Y-%m-%d %H:%M")


def _searches(run: Run) -> str:
    """Every web search the gate logged, when, which ones were not answered and which were
    refused at the run's limit: so "searched and found nothing", "never searched", "the
    engines were blocked" and "wanted to and could not" read differently. The same search not
    answered several times in a row (an agent retrying blocked engines) is one line, with the
    first and the last time. The gate logs only the first refusals (searches.REFUSALS_LOGGED)
    and counts them all, so the list says when it shows fewer than were refused. A run saved
    before refusals were logged (December 2026) has none, and its section claims none: their
    count is given only when there is one."""
    rows = run.db.all(
        "SELECT kind, detail, created FROM events"
        " WHERE kind IN ('search', 'search_unanswered', 'search_refused') ORDER BY id"
    )
    if not rows:
        return "## Web searches\n\nNo web search was logged."
    lines: list[list] = []  # [the line, how many times in a row, first time, last time]
    unanswered = refused = 0
    for r in rows:
        d = json.loads(r["detail"])
        q = _one_line(d["q"]).replace("`", "'")  # a code span can't break
        text = f"`{q}`" if q else "(an empty query)"
        if "page" in d:
            text += f", page {_one_line(str(d['page']))}"
        if r["kind"] == "search_unanswered":
            unanswered += 1
            text += f": **not answered**, {_one_line(d['why'])}"
        elif r["kind"] == "search_refused":
            refused += 1
            text += ": **refused**, the limit was reached when it was asked"
        if lines and r["kind"] == "search_unanswered" and lines[-1][0] == text:
            lines[-1][1] += 1
            lines[-1][3] = r["created"]
        else:
            lines.append([text, 1, r["created"], r["created"]])
    limit = run.cfg.max_searches
    counted = (
        f"counted against the run's limit of {limit}" if limit else "counted (no limit is set now)"
    )
    listed = "\n".join(
        f"{n}. {_at(first)}"
        + (f" to {_at(last, first)}" if _at(last) != _at(first) else "")
        + f", {text}"
        + (f" ({times} times in a row)" if times > 1 else "")
        for n, (text, times, first, last) in enumerate(lines, 1)
    )
    answered = len(rows) - unanswered - refused
    totals = f"{answered} answered, {counted}; {unanswered} not answered and not counted"
    if total := max(refused, run.db.get_meta("search_refusals", {}).get("total", 0)):
        totals += (
            f"; {total} refused and not counted, because the limit was reached when they were "
            "asked, counting the searches still waiting for their answer"
        )
    if refused < total:
        totals += (
            f". {refused} of the {total} refused are listed: the first ones, and a search "
            "refused again, with no search let through in between, only once"
        )
    return (
        "## Web searches\n\nIn the order they were logged, from the `search`, "
        "`search_unanswered` and `search_refused` events in `run.db` (the total of refused "
        "searches from its `search_refusals` meta key). Each line starts with when it was "
        "logged, in UTC: a search when its answer came back, a refused one when it was asked. "
        f"{totals}. A search not answered says nothing about what is published.\n\n" + listed
    )


def write(run: Run) -> None:
    path = run.cfg.run_dir / "README.md"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(render(run), encoding="utf-8")
    tmp.replace(path)
