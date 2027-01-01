"""Where the two 20-minute gates stand, each for itself. Every report begins with what this prints.

    python3 scripts/eval/status.py [voice|chat]            one line for each, as the console report wants it
    python3 scripts/eval/status.py --full [voice|chat]     every run with its minutes, result, commit and reason

Each run is checked again from its evidence. A result.json that says something else than the evidence is shown as such and counts as a fail.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as c  # noqa: E402

NAMES = {"voice": "VoxScribe voice", "chat": "Ask VoxScribe desktop chat"}


def checker(mode: str):
    path = Path(__file__).resolve().parent / f"{mode}_20min" / "verify.py"
    spec = importlib.util.spec_from_file_location(f"verify_{mode}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def state(folder: Path, check) -> tuple[dict | None, str]:
    """(the verdict that the evidence gives now, a remark). None: the run goes on, or nobody finished it."""
    if not (folder / "result.json").exists():
        return None, "begun, not finished: no result.json"
    told, now = json.loads((folder / "result.json").read_text()), check(folder)
    same = all(told.get(k) == now.get(k) for k in ("mode", "commit", "client_commit", "app", "result", "score", "minutes_reached", "evidence_sha256"))
    return (now, "") if same else ({**now, "result": "fail"}, "result.json does not fit the evidence")


def table(mode: str, folder: Path, commit: str | None) -> str:
    check, out, counted = checker(mode).check, [], []
    for run in c.runs(folder):
        r, remark = state(run, check)
        name = run.name.removeprefix("run-")
        if r is None:
            out.append(f"  run {name:<10} {remark}")
            continue
        counted.append(r)
        why = remark or (f"{'[NET] ' if r['break_kind'] == 'NET' else ''}break at {r['break_at']}: {r['break_reason'][:110]}" if r["break_reason"] else ", ".join(r["failed_on"]))
        if not r["counts_toward_the_limit"]:
            why += "   [not counted toward the limit, by the owner's word]"
        out.append(f"  run {name:<10} {r['reached']} of 20:00   {r['result'].upper():<5} score {r['score'] if r['score'] is not None else 'none':<5} commit {(r['commit'] or 'unknown')[:7]}   {why}")
    probes = len([p for p in folder.glob("run-probe*") if p.is_dir()]) if folder.is_dir() else 0
    n = c.streak([r for r in counted if not r.get("room")], commit)
    tested, used = counted[-1]["commit"] if counted else None, sum(not (f / "excused.json").exists() and not f.name.endswith("-room") for f in c.runs(folder))
    waiting = len(out) - len(counted)
    travel = bool(counted) and counted[-1]["speed"]["mode"] == c.TRAVEL
    passed = "gate not passed" if n < c.STREAK else "GATE PASSED IN TRAVEL MODE, the full speed gate is still to run" if travel else "GATE PASSED"
    if mode == "voice" and n >= c.STREAK and not c.in_the_room(counted, commit):
        passed = f"{c.STREAK} of {c.STREAK}, NOT DONE: the run with loudspeaker and real microphone is still to pass"
    return "\n".join([f"{NAMES[mode]}: streak {min(n, c.STREAK)} of {c.STREAK}   {passed}",
                      f"  runs so far: {len(counted)}{f' finished, {waiting} not finished' if waiting else ''}, {used} of {c.LIMIT} allowed runs used{f' ({probes} short tries beside them)' if probes else ''}", *out,
                      f"  commit tested last: {(tested or 'none')[:7]}   newest commit of main: {(commit or 'unknown')[:7]}{'   NOT TESTED YET' if commit and tested != commit else ''}"])


def line(mode: str, folder: Path, commit: str | None) -> str:
    check = checker(mode).check
    found = c.runs(folder)
    done = [r for r in (state(f, check)[0] for f in found) if r is not None]
    used, last = sum(not (f / "excused.json").exists() and not f.name.endswith("-room") for f in found), done[-1] if done else None
    n, travel = min(c.streak([r for r in done if not r.get("room")], commit), c.STREAK), c.config().get("speed") == "travel"
    told = f"last {last['reached']}/20:00 {last['result'].upper()} · commit {(last['commit'] or 'unknown')[:7]}" if last else "no run yet"
    return f"  {mode.capitalize():<6} streak {n}/{c.STREAK} · runs {used}/{c.LIMIT} · {told}{' · travel mode' if travel else ''}{f' · room run: ' + ('passed' if c.in_the_room(done, commit) else 'not yet') if mode == 'voice' and n >= c.STREAK else ''}{' · one is going on' if len(done) < len(found) else ''}"


def main(modes: list[str], full: bool = False) -> None:
    cfg, commit = c.config(), c.current_commit()
    if not full:
        print("STATUS\n" + "\n".join(line(m, Path(cfg.get(f"{m}_results", "/nowhere")).expanduser(), commit) for m in modes))
        return
    if cfg.get("speed") == "travel":
        print(f"{c.TRAVEL}: in new runs the speed is measured and judged, and decides nothing. The rules for breaks stay.\n")
    print("\n\n".join(table(m, Path(cfg.get(f"{m}_results", "/nowhere")).expanduser(), commit) for m in modes))


if __name__ == "__main__":
    main([m for m in sys.argv[1:] if m in NAMES] or list(NAMES), "--full" in sys.argv)
