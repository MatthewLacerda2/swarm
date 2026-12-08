"""A run saved while the tool was still called task-swarm, before it was renamed swarm.

Nothing a run reads back names the tool: the stored config holds no path of the tool's
(the folder is found by the run's id under the runs root, wherever that is now), and the
README.md the old version left is written again when the run starts. Old units and nft
tables are never read back either: a sandbox gets a new unit name and a new rules file
each time it starts. Real sandboxes, no API calls.
"""

from __future__ import annotations

import json
import shutil

from conftest import COLLECTIONS, GOAL, FakeLLM, lead_script, record, stored, task, worker

from swarm import config, orchestrator
from swarm import run as runmod
from swarm.db import DB

OLD = "task-swarm"


async def test_a_run_saved_under_the_old_name_resumes(make_run, tmp_path, monkeypatch):
    plan = GOAL | {"collections": COLLECTIONS, "tasks": [task("a"), task("b", ["a"])]}
    scripts = {
        "lead": lead_script(plan),
        "a": worker(record("Acme")),
        "b": worker(summary="b is done"),
    }
    # every call costs about US$ 0.01: the hard stop pauses the run before it is done
    run, _ = make_run(scripts, output_tokens=20_000, run_budget=0.03, hard_stop_ratio=1.2)
    assert await orchestrator.execute(run) == "paused"
    run.db.conn.close()

    # As the old version left it: in the old runs root (~/.local/share/task-swarm/runs),
    # its README naming the old command, then moved to the new one with the folders.
    folder = run.cfg.run_dir
    readme = folder / "README.md"
    readme.write_text(readme.read_text().replace("swarm", OLD))
    assert f"`{OLD} resume`" in readme.read_text()
    old_root = config.RUNS_ROOT
    new_root = tmp_path / "swarm" / "runs"
    new_root.parent.mkdir()
    shutil.move(old_root, new_root)
    monkeypatch.setattr(config, "RUNS_ROOT", new_root)

    db = DB(new_root / run.cfg.run_id / "run.db")
    kept = db.get_meta("config")
    assert "swarm" not in json.dumps(kept) and str(tmp_path) not in json.dumps(kept)
    cfg = config.RunConfig.from_dict(kept | {"run_budget": 5.0})  # a bigger budget, to finish
    db.set_meta("config", cfg.to_dict())
    db.conn.close()

    again = runmod.open_run(cfg, FakeLLM(scripts))
    assert await orchestrator.execute(again) == "done"
    assert [r["name"] for r in stored(again)] == ["Acme"]
    text = (again.cfg.run_dir / "README.md").read_text()
    assert OLD not in text and "Written by swarm" in text
    again.db.conn.close()
