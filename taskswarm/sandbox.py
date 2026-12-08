"""An agent's sandbox while it runs: one persistent bash, started, given commands, stopped.

`Sandbox` starts the confined process that `confinement.full_command` builds from a
`SandboxSpec` (how it is confined is confinement.py's), then runs every command in that
one bash, so cd, variables and functions carry over; a command's stdin is /dev/null, so
it can't eat the protocol stream. Output comes back through the pipe, up to a marker
unique to the command; past MAX_CAPTURE bytes only the head and a rolling tail of
TAIL_KEEP bytes are kept. A command past its timeout, or whose output ends because the
sandbox died, kills the whole systemd scope. A sandbox found dead before a command or on
a broken pipe is only reported (`sandbox_died`); `close` is what cleans it up.

`agent_spec` is what an agent's sandbox is given: everyone's folders, the store, the
channels, the deliverable, saved outputs and the user's task (`config.TASK_FILE`, at
/task/task.md) read-only, its own folder read-write, the user's `--data` folder
read-only, and two things from the host read-only: the agents'
commands (`config.AGENT_BIN`) at /task/bin and, when it exists, uv from the user's home
(`config.UV_BINARY`) at /task/tools/uv. Its environment is `agent_env`'s, fixed; its
limits and `block_lan` come from `RunConfig`.

The orchestrator never reads or writes paths inside agent folders while handling output.
"""

from __future__ import annotations

import asyncio
import base64
import os
import re
import secrets
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import config
from .confinement import ROOT, Bind, SandboxError, SandboxSpec, _unit_safe, full_command

MAX_CAPTURE = 4 * 1024 * 1024
TAIL_KEEP = 1024 * 1024


@dataclass
class CommandResult:
    exit_code: int | None
    output: str
    total_bytes: int
    dropped_bytes: int
    timed_out: bool = False
    sandbox_died: bool = False


class Sandbox:
    """A persistent bash inside the sandbox."""

    def __init__(self, spec: SandboxSpec) -> None:
        self.spec = spec
        self.unit = f"taskswarm-{_unit_safe(spec.name)}-{secrets.token_hex(4)}"
        self.proc: asyncio.subprocess.Process | None = None
        self.stderr_lines: list[str] = []
        self._buf = bytearray()
        self._stderr_task: asyncio.Task | None = None

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def start(self, timeout: float = 30) -> None:
        cmd = full_command(self.spec, self.unit)
        self.proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        self._stderr_task = asyncio.create_task(self._drain_stderr())
        res = await self.run("echo ready", timeout=timeout)
        if res.exit_code != 0 or res.output.strip() != "ready":
            err = "\n".join(self.stderr_lines[-20:])
            await self.close()
            raise SandboxError(f"sandbox failed to start: {res.output!r} {err}")

    async def _drain_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        while True:
            line = await self.proc.stderr.readline()
            if not line:
                return
            self.stderr_lines.append(line.decode(errors="replace").rstrip())
            del self.stderr_lines[:-200]

    async def run(self, command: str, timeout: float) -> CommandResult:
        if not self.alive:
            return CommandResult(None, "", 0, 0, sandbox_died=True)
        assert self.proc and self.proc.stdin and self.proc.stdout
        nonce = secrets.token_hex(8)
        b64 = base64.b64encode(command.encode()).decode()
        # eval keeps cd/variables/functions in the persistent shell; stdin is
        # /dev/null so commands can't eat the protocol stream.
        line = (
            f"{{ eval \"$(printf '%s' '{b64}' | base64 -d)\"; }} </dev/null 2>&1; "
            f"printf '\\n__TASK_END_{nonce} %d\\n' \"$?\"\n"
        )
        marker = re.compile(rb"\n__TASK_END_" + nonce.encode() + rb" (\d+)\n")
        try:
            self.proc.stdin.write(line.encode())
            await self.proc.stdin.drain()
        except BrokenPipeError, ConnectionResetError:
            return CommandResult(None, "", 0, 0, sandbox_died=True)

        head = bytearray()
        tail = bytearray()
        total = 0
        dropped = 0
        pending = self._buf
        self._buf = bytearray()

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            m = marker.search(pending)
            if m:
                body = pending[: m.start()]
                self._buf = bytearray(pending[m.end() :])
                head, tail, total, dropped = _absorb(head, tail, total, dropped, body)
                out = bytes(head) + bytes(tail)
                return CommandResult(int(m.group(1)), out.decode(errors="replace"), total, dropped)
            # Keep enough unconsumed bytes to match a marker split across reads.
            keep = 64
            if len(pending) > keep:
                head, tail, total, dropped = _absorb(head, tail, total, dropped, pending[:-keep])
                pending = pending[-keep:]
            remaining = deadline - loop.time()
            if remaining <= 0:
                await self.kill()
                out = bytes(head) + bytes(tail) + bytes(pending)
                return CommandResult(
                    None, out.decode(errors="replace"), total, dropped, timed_out=True
                )
            try:
                chunk = await asyncio.wait_for(self.proc.stdout.read(65536), remaining)
            except TimeoutError:
                continue
            if not chunk:
                await self.kill()
                out = bytes(head) + bytes(tail) + bytes(pending)
                return CommandResult(
                    None, out.decode(errors="replace"), total, dropped, sandbox_died=True
                )
            pending += chunk

    async def kill(self) -> None:
        if self.proc and self.proc.returncode is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await self.proc.wait()
        subprocess.run(
            ["systemctl", "--user", "kill", "--signal=SIGKILL", f"{self.unit}.scope"],
            capture_output=True,
        )
        if self._stderr_task:
            self._stderr_task.cancel()

    async def close(self) -> None:
        if self.proc and self.proc.returncode is None and self.proc.stdin:
            try:
                self.proc.stdin.write(b"exit 0\n")
                await self.proc.stdin.drain()
                self.proc.stdin.close()
                await asyncio.wait_for(self.proc.wait(), 5)
            except TimeoutError, BrokenPipeError, ConnectionResetError:
                pass
        await self.kill()


def _absorb(
    head: bytearray, tail: bytearray, total: int, dropped: int, data: bytearray
) -> tuple[bytearray, bytearray, int, int]:
    """Keep the first MAX_CAPTURE - TAIL_KEEP bytes and a rolling tail."""
    total += len(data)
    room = (MAX_CAPTURE - TAIL_KEEP) - len(head)
    if room > 0:
        head += data[:room]
        data = data[room:]
    if data:
        tail += data
        if len(tail) > TAIL_KEEP:
            cut = len(tail) - TAIL_KEEP
            dropped += cut
            del tail[:cut]
    return head, tail, total, dropped


# ---------------------------------------------------------------------------
# Specs used by the orchestrator


def agent_env(agent_id: str) -> dict[str, str]:
    return {
        "HOME": f"{ROOT}/work/{agent_id}",
        "USER": agent_id,
        "LOGNAME": agent_id,
        "TASK_AGENT": agent_id,
        "PATH": f"{ROOT}/bin:{ROOT}/tools:/usr/local/bin:/usr/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TERM": "dumb",
        "TMPDIR": "/tmp",
        "PAGER": "cat",
        "GIT_PAGER": "cat",
        "PYTHONUNBUFFERED": "1",
    }


def agent_spec(
    cfg: config.RunConfig, agent_id: str, search_port: int = config.SEARXNG_PORT
) -> SandboxSpec:
    """Everyone's folders, the store, the channels, the deliverable, saved outputs and the user's task
    read-only; its own folder read-write."""
    run_dir = cfg.run_dir
    binds = [
        Bind(run_dir / "work", f"{ROOT}/work"),
        Bind(run_dir / "store", f"{ROOT}/store"),
        Bind(run_dir / "channels", f"{ROOT}/channels"),
        Bind(run_dir / "deliverable", f"{ROOT}/deliverable"),
        Bind(run_dir / "outputs", f"{ROOT}/outputs"),
        Bind(run_dir / config.TASK_FILE, f"{ROOT}/{config.TASK_FILE}"),
        Bind(config.AGENT_BIN, f"{ROOT}/bin"),
        Bind(run_dir / "work" / agent_id, f"{ROOT}/work/{agent_id}", writable=True),
    ]
    if config.UV_BINARY.exists():
        binds.append(Bind(config.UV_BINARY, f"{ROOT}/tools/uv"))
    if cfg.data_dir:
        binds.append(Bind(Path(cfg.data_dir), f"{ROOT}/data"))
    return SandboxSpec(
        name=agent_id,
        home_inside=f"{ROOT}/work/{agent_id}",
        binds=binds,
        env=agent_env(agent_id),
        network=True,
        memory_gb=cfg.sandbox_memory_gb,
        cpus=cfg.sandbox_cpus,
        tasks=cfg.sandbox_tasks,
        block_lan=cfg.block_lan,
        state_dir=run_dir / "sys",
        search_port=search_port,
    )
