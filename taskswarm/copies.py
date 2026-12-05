"""The copy of what was read, kept with the record.

A record read at a web page (its `source` an http(s) URL) carries a copy of what the
agent read there. The agent saves the page in its own folder as it read it and names
the file in `copy`; in `copy_at` it gives a piece of the file, as it is there, that
holds the value and occurs in it once: that is where in the copy the value is.

The orchestrator reads the file through safeio (the handler's `open`: inside the
agent's folder, no link followed, a regular file only), at most `copy_max_mb`, and
refuses anything that is not text. Text is read as UTF-8, else as Windows-1252, else
as Latin-1 (which has a letter for every byte, so reading never fails): nothing inside
the file chooses how it is read, so `copy_at` matches only what is literally in it. It
hashes the bytes it read and keeps exactly those bytes in <run>/store/copies/, named by their SHA-256, and stamps the record `_copy` with
that name. The agent's own file may change or go afterwards; the kept copy is read-only
to agents, and its name shows that it did not change. The hash does not show that the
URL served the copy: the reviewer's live fetch stays the check on that while the page
exists.

The run's copies take at most `copies_max_mb` in all; the same bytes are kept once,
whatever the file was called. A write holds at most `HELD` copies in memory, and the one
it is reading (`Copies`). A held copy takes up to five times `copy_max_mb` (its bytes,
and its text at up to four bytes a letter, when one letter outside Latin-1 is in it),
and reading one briefly up to twelve: at worst about twenty-two times `copy_max_mb` for
one write, however many records and files it names.
A kept copy that no record points at any more is deleted (`_sweep`), so a record removed
with `store_delete` takes its copy with it unless another record points at the same one.

A record stored before copies were kept (December 2026) has no `_copy`. It reads as
before and can be deleted; a correction of one read at a web page must give `copy`, like
any record that lacks what the gate now asks for. `Store.write` and `Store.change`
called without `Copies`, as no agent's tool calls them, neither ask for a copy nor take
one.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from .derivations import DATA

FOLDER = "copies"  # under the store
NAME_RE = re.compile(rf"{FOLDER}/[0-9a-f]{{64}}")
HELD = 2  # copies a write holds at once: records alternating between two files read each once
REFUSALS_HELD = 1_000  # files a write remembers it refused (a line each, no bytes)
SHOWN = "\0"  # where a refusal names the path, filled in with the path each record gives
MB = 1024 * 1024
# Formats that are not text, though their first bytes may hold no NUL.
BINARY = (b"%PDF-", b"PK\x03\x04", b"\x1f\x8b", b"\x89PNG", b"GIF8", b"\xff\xd8\xff", b"PAR1")
COPY_AT = (
    "a piece of the copy, as it is in the file (in an HTML page, from its source, tags and entities "
    "included), that holds the value and occurs in it once"
)


class Refused(Exception):
    """A copy that can't be read, with what to do instead."""


@dataclass(frozen=True)
class Copy:
    name: str  # where it is kept: copies/<sha256>, under the store
    data: bytes
    flat: str  # its text, each run of whitespace one space, to find `copy_at` in


def flat(text: str) -> str:
    return " ".join(text.split())


def text_of(data: bytes) -> str | None:
    """The bytes as text, or None when they are not text."""
    if b"\0" in data or data.startswith(BINARY):
        return None
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")  # never raises: every byte is a letter


def made(data: bytes, shown: str) -> Copy | str:
    """The copy of these bytes, or what is wrong with them (`shown`: the path given)."""
    if not data:
        return f"`copy` {shown} is empty"
    text = text_of(data)
    if text is None:
        return (
            f"`copy` {shown} is not text. A copy is kept only as text: the page's HTML, or the text, JSON, CSV "
            "or XML you read. For a PDF or another binary file, save the text you read in it and give that"
        )
    return Copy(f"{FOLDER}/{hashlib.sha256(data).hexdigest()}", data, flat(text))


@dataclass
class Copies:
    """Where one agent's copies are read from, and the limits on them. `open` turns the
    path the agent gave into an open file in its folder, or raises Refused; the handler
    gives it, reading through safeio.

    A write holds at most HELD copies (`_held`, the most recently used), each under what
    it was read from: the file's identity, so that a file named again under any spelling
    is not read again, or the name a kept copy is stored under. It remembers the files it
    refused by identity (`_refused`), without their bytes. So records alternating between
    two files read each once (three or more taken in turn are read again each time), and a
    write holds at most HELD copies and the one it is reading, each its bytes (at most
    `max_bytes`) and its text (one to four times that), however many files it names."""

    open: Callable[[str], int]
    max_bytes: int  # one copy
    room: int  # the run's copies in all
    _held: OrderedDict[object, Copy] = field(default_factory=OrderedDict)
    _refused: OrderedDict[object, str] = field(default_factory=OrderedDict)

    def _got(self, origin: object, path: str) -> Copy | str | None:
        """What a write already has from this origin: its copy, or why it was refused."""
        if origin in self._held:
            self._held.move_to_end(origin)
            return self._held[origin]
        if origin in self._refused:
            return self._refused[origin].replace(SHOWN, path)
        return None

    def _hold(self, origin: object, got: Copy | str, path: str) -> Copy | str:
        if isinstance(got, Copy):
            while len(self._held) >= HELD:  # the least recently used goes
                self._held.popitem(last=False)
            self._held[origin] = got
        else:
            self._refused[origin] = got
            while len(self._refused) > REFUSALS_HELD:
                self._refused.popitem(last=False)
            return got.replace(SHOWN, path)
        return got

    def read(self, path: object) -> Copy | str:
        """The copy of the file the agent named, or what is wrong with it."""
        if not isinstance(path, str) or not path.strip():
            return "`copy` must be the path of the file in your folder that holds what you read"
        try:
            fd = self.open(path)
        except Refused as e:
            return str(e)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            origin = ("file", st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
            if (got := self._got(origin, path)) is not None:
                return got
            if st.st_size > self.max_bytes:
                return self._too_large(path)
            data = f.read(self.max_bytes + 1)  # never more, however the file grows meanwhile
        if len(data) > self.max_bytes:
            return self._too_large(path)
        return self._hold(origin, made(data, SHOWN), path)

    def kept(self, root: Path, name: object) -> Copy | str:
        """A copy the store keeps, read again to check a corrected `copy_at` against it."""
        lost = f"the copy the record points at, {name}, is not in the store: give `copy` again"
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            return lost
        if (got := self._got(("kept", name), name)) is not None:
            return got
        try:
            data = (root / name).read_bytes()
        except OSError:
            return lost
        return self._hold(("kept", name), made(data, SHOWN), name)

    def _too_large(self, path: str) -> str:
        return (
            f"`copy` {path} is larger than {self.max_bytes // MB:,} MB, the most one copy can be: keep "
            "the part of the file that holds the value, as it is, and give that"
        )


def needs_copy(rec: dict, spec: dict) -> bool:
    """Whether a record that passed the gates was read at a web page."""
    src = rec.get("source")
    return not spec.get("derived") and isinstance(src, str) and not src.startswith(DATA)


def at_problem(copy: Copy, at: object) -> str | None:
    """What is wrong with `copy_at` as a place in this copy, or None."""
    if not isinstance(at, str) or not flat(at):
        return f"`copy_at` is required with a copy: {COPY_AT}"
    n = copy.flat.count(flat(at))
    if n == 0:
        return (
            "`copy_at` is not in the copy: copy it from the file as it is (in an HTML page, from its source, "
            "tags and entities included); only the spacing may differ. The copy is read as UTF-8, else as "
            "Windows-1252: if it is in another encoding, save it as UTF-8 and give that"
        )
    if n > 1:
        return f"`copy_at` occurs {n} times in the copy: give a longer piece, so that it points at one place"
    return None


class StoreCopies:
    """The part of Store that keeps copies. It uses the Store's `root`, `schema` and
    `_records`; its callers hold the lock."""

    root: Path
    lock: threading.Lock
    schema: dict
    copies_bytes: int = 0  # what the kept copies take now

    def _records(self, name: str) -> Iterator[dict]:
        raise NotImplementedError

    def _copy_problem(
        self, rec: dict, spec: dict, given: object, kept: object, copies: Copies
    ) -> tuple[str | None, Copy | None]:
        """What is wrong with a record's copy, or the copy it points at: the one `given`
        (a path in the agent's folder), else the one it already has (`kept`)."""
        copy: Copy | str | None = None
        if given is not None:
            copy = copies.read(given)
        elif kept is not None:
            copy = copies.kept(self.root, kept)
        if isinstance(copy, str):
            return copy, None
        if copy is None:
            if needs_copy(rec, spec):
                return (
                    "`copy` is required for a record read at a web page: save what you read there in your folder "
                    "as you read it (the page's HTML, or the text or JSON the address gave), give the file's path "
                    f"in `copy`, and in `copy_at` {COPY_AT}"
                ), None
            if rec.get("copy_at") is not None:
                return (
                    "`copy_at` says where in the copy the value is, and the record has no copy: give `copy` too",
                    None,
                )
            return None, None
        return at_problem(copy, rec.get("copy_at")), copy

    def _keep(self, copy: Copy, copies: Copies) -> str | None:
        """Keep a copy in the store, unless it is there already or there is no room for it."""
        path = self.root / copy.name
        if path.exists():
            return None
        if self.copies_bytes + len(copy.data) > copies.room:
            return (
                f"the run's copies have reached their limit of {copies.room // MB:,} MB, so no record with a new "
                "copy can be stored. Say so in your report: the user can raise the limit"
            )
        path.parent.mkdir(exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_bytes(copy.data)
        os.replace(tmp, path)
        self.copies_bytes += len(copy.data)
        return None

    def _sweep(self) -> int:
        """Delete the kept copies no record points at any more (and any write a crash cut
        short); count what is left. Returns how many were deleted."""
        folder = self.root / FOLDER
        if not folder.is_dir():
            return 0
        held = {r.get("_copy") for name in self.schema for r in self._records(name)}
        gone, self.copies_bytes = 0, 0
        for path in folder.iterdir():
            if f"{FOLDER}/{path.name}" in held:
                self.copies_bytes += path.stat().st_size
            else:
                path.unlink(missing_ok=True)
                gone += 1
        return gone

    def copied(self, task: str) -> tuple[int, int]:
        """Of the records of `task` and its sub-tasks read at a web page: how many point at
        a copy, and how many were stored without one."""
        have = without = 0
        with self.lock:
            for name, spec in self.schema.items():
                for rec in self._records(name):
                    by = str(rec.get("_task") or "")
                    if (by == task or by.startswith(task + ".")) and needs_copy(rec, spec):
                        have += "_copy" in rec
                        without += "_copy" not in rec
        return have, without
