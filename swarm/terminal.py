"""An agent's terminal: the `bash` tool. The agent's sandbox starts on its first command
and is closed when the assignment ends. Each command's full output is saved under
outputs/, and the agent is shown its end. A command that sleeps while the agent has
tasks open is refused: whoever owns open tasks waits by ending its turn.
"""

from __future__ import annotations

import re
import time

from . import progress, sandbox
from .run import Run, work_dir

# `sleep 120`, `time.sleep(120)`: a wait, as opposed to a short pause between requests.
WAIT_RE = re.compile(r"\bsleep\b[\s(]*(\d+(?:\.\d+)?)")
WAIT_SECONDS = 15


class _Box:
    """The agent's sandbox, started on the first command."""

    def __init__(self, run: Run, agent: str) -> None:
        self.run, self.agent = run, agent
        self.box: sandbox.Sandbox | None = None

    async def get(self) -> sandbox.Sandbox:
        if self.box is None or not self.box.alive:
            await self.close()
            work_dir(self.run, self.agent)
            (self.run.cfg.run_dir / "outputs" / self.agent).mkdir(parents=True, exist_ok=True)
            self.box = sandbox.Sandbox(
                sandbox.agent_spec(self.run.cfg, self.agent, self.run.search_port)
            )
            await self.box.start()
        return self.box

    async def close(self) -> None:
        if self.box is not None:
            await self.box.close()
            self.box = None


def _waiting_command(run: Run, agent: str, cmd: str) -> str | None:
    """Refuse a command that sleeps while the agent has tasks open under it.

    Whoever owns open tasks waits by ending its turn: it is woken the moment one
    settles. Inside a sleeping command it hears nothing until the command returns.
    """
    waits = [float(n) for n in WAIT_RE.findall(cmd)]
    if not waits or max(waits) < WAIT_SECONDS:
        return None
    open_tasks = progress.moving(run, None if agent == "lead" else agent)
    if not open_tasks:
        return None
    return (
        f"Not run: this command sleeps {max(waits):g} seconds while you have tasks open ({', '.join(open_tasks)}). "
        "End your turn instead: you are woken the moment one of them settles, and a sleeping command can't be."
    )


async def _execute(
    run: Run, agent: str, seq: int, box: _Box, tool_use: dict, max_chars: int
) -> tuple[str, bool]:
    """Run one bash tool call. Returns (text for the model, is_error)."""
    inp = tool_use.get("input") or {}
    if inp.get("restart"):
        await box.close()
        await box.get()
        return "The terminal was restarted.", False
    cmd = inp.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        return "Error: the bash tool needs a non-empty `command`.", True
    if refusal := _waiting_command(run, agent, cmd):
        return refusal, True

    sb = await box.get()
    t0 = time.monotonic()
    res = await sb.run(cmd, run.cfg.command_timeout)
    seconds = time.monotonic() - t0

    out_path = run.cfg.run_dir / "outputs" / agent / f"{seq:04d}.txt"
    out_path.write_text(res.output)
    inside_path = f"{sandbox.ROOT}/outputs/{agent}/{out_path.name}"
    run.db.execute(
        "INSERT INTO commands(agent, cmd, exit_code, seconds, output_bytes, output_path, timed_out, created)"
        " VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
        (
            agent,
            cmd,
            res.exit_code,
            seconds,
            res.total_bytes,
            str(out_path),
            int(res.timed_out),
            time.time(),
        ),
    )

    text = res.output
    parts = []
    if len(text) > max_chars:
        parts.append(
            f"[output cut: last {max_chars:,} of {len(text):,} characters; full output in {inside_path}]"
        )
        text = text[-max_chars:]
    if res.dropped_bytes:
        parts.append(f"[{res.dropped_bytes:,} bytes from the middle of the output were not kept]")
    parts.append(text)
    is_error = False
    if res.timed_out:
        parts.append(
            f"[timed out after {run.cfg.command_timeout} s: the terminal was restarted, so "
            "running processes, the current directory and variables were lost]"
        )
        is_error = True
        run.db.event(agent, "command_timeout", {"cmd": cmd[:500]})
    elif res.sandbox_died:
        parts.append("[the shell exited: the terminal was restarted]")
        is_error = True
    elif res.exit_code:
        parts.append(f"[exit code {res.exit_code}]")
    if res.timed_out or res.sandbox_died:
        await box.close()
    return "\n".join(p for p in parts if p) or "(no output)", is_error
