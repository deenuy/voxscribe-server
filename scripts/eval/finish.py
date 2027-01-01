"""The end of a run, the same for both gates: the judge, the verdict, the clips when a streak is complete, and the status."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import clips
import common as c
import report
import status


def begin(mode: str, number: str, results: Path, commit: str, player_model: str, **tested) -> Path:
    """A folder of its own for the run. One that exists is never used again: a broken run stays, and counts."""
    used = sum(not (f / "excused.json").exists() for f in c.runs(results))
    if used >= c.LIMIT:
        raise SystemExit(f"Not started: {used} of {c.LIMIT} runs are used. Report what still fails, and why.")
    tested["travel_mode"] = c.config().get("speed") == "travel"
    folder = results / f"run-{number}"
    (folder / "screenshots").mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps({"mode": mode, "run": number, "commit": commit, **tested, "player_model": player_model, "started": datetime.now().astimezone().isoformat(timespec="seconds")}, indent=1))
    return folder


def log_break(folder: Path, at: str, what: str, by: str = "tester") -> None:
    c.seconds(at)                       # a time that cannot be read is told now
    with open(folder / "breaks.jsonl", "a") as f:
        f.write(json.dumps({"at": at, "what": what, "by": by, "logged": datetime.now().astimezone().isoformat(timespec="seconds")}) + "\n")


def finish(mode: str, folder: Path) -> dict:
    gate = status.checker(mode)
    if not (folder / "judge-raw.jsonl").exists():           # asked once: nobody asks again until a better number comes
        c.judge(folder, Path(gate.__file__).parent / "rubric.md", gate.evidence(folder), folder / gate.SOURCE)
    result = c.write(folder, gate.check(folder))
    done = [(f, status.state(f, gate.check)[0]) for f in c.runs(folder.parent) if (f / "result.json").exists()]
    if result["result"] == "pass" and c.streak([r for _, r in done], result["commit"]) >= c.STREAK:
        print("clips:", clips.save(mode, [f for f, _ in done[-c.STREAK:]]))
    if not (folder / "around.json").exists() and result["started"] and result["ended"]:
        (folder / "around.json").write_text(json.dumps(c.around(result["started"], result["ended"]), indent=1))
    status.main([mode])
    print("\n" + report.write(mode, folder))
    report.summary()
    print("\nmost points lost in this run (say beside each which pull request repairs it, or that none does):")
    for x in result["top_losses"]:
        print(f"  {x['points_lost']:>4}  {x['name']}: {x['evidence'][:200]}")
    return result
