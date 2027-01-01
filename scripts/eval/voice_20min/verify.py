"""The gate of the 20-minute conversation by voice. Passes or fails a run from its evidence, and writes result.json beside it.

    python3 scripts/eval/voice_20min/verify.py <run folder>

Reads audio.wav (both sides, recorded), timings.jsonl (each line as the rig logged it), breaks.jsonl and the judge's raw output. It reads no
scorecard, no report and no word of whoever ran the test. Exit code 0: pass, 1: fail.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import common as c  # noqa: E402
import net  # noqa: E402

MODE, SOURCE, AUDIO = "voice", "timings.jsonl", "audio.wav"
SILENT_MS = 8000
NOT_CHECKED = ["a stall of more than 3 s inside an answer, or sounds on top of each other", "an error that the app or a log shows", "whether the words that were heard fit the sound"]


def audio_seconds(path: Path) -> float:
    if not path.exists():
        return 0.0
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout.strip()
    return float(out or 0)


def last_sound(path: Path, length: float) -> float:
    """Where the last sound ends. Quiet at the end of a recording is no conversation."""
    if not path.exists():
        return 0.0
    log = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "silencedetect=noise=-45dB:d=3", "-f", "null", "-"], capture_output=True, text=True).stderr
    marks = re.findall(r"silence_(start|end): (-?[\d.]+)", log)
    if marks and (marks[-1][0] == "start" or float(marks[-1][1]) >= length - 0.2):
        return float(next(at for kind, at in reversed(marks) if kind == "start"))
    return length


def turns(rows: list[dict]) -> list[dict]:
    return [r for r in rows if "said" in r and r.get("kind") != "mmhm"]


def found(rows: list[dict]) -> list[dict]:
    """The breaks that the log of the lines shows."""
    out = []
    for r in turns(rows):
        asked_until = c.seconds(r["at"]) + float(r.get("line_s") or 0)
        if r.get("first_ms") is None:
            out.append({"at_s": asked_until, "what": "no answer could be heard", "by": "verify"})
        elif r["first_ms"] > SILENT_MS:
            out.append({"at_s": asked_until, "what": f"no sound for {r['first_ms'] / 1000:.1f} s", "by": "verify"})
        if r.get("NEW_SESSION"):
            out.append({"at_s": c.seconds(r["at"]), "what": "the conversation had ended, and another one began", "by": "verify"})
    for r in rows:
        if r.get("kind") == "end":
            out += [{"at_s": c.seconds(at), "what": what, "by": "rig"} for at, what in r.get("breaks", [])]
    return out + c.loops([(c.seconds(r["at"]), r.get("vox") or "") for r in turns(rows)])


def check(folder: Path) -> dict:
    source, audio = folder / SOURCE, folder / AUDIO
    rows = c.lines(source)
    length = audio_seconds(audio)
    lead = next((float(r.get("zero_in_wav_s") or 0) for r in rows if r.get("kind") == "end"), 0.0)
    begun = next((r["wall"] for r in rows if r.get("kind") == "wake"), None)
    last = next((r for r in rows if r.get("kind") == "end"), None)
    asked = [(c.seconds(r["at"]) + float(r.get("line_s") or 0), r.get("first_ms")) for r in turns(rows)]
    first = [(c.seconds(r["at"]), r["first_ms"]) for r in turns(rows) if r.get("first_ms") is not None]
    end = max((at for at, _ in first), default=0.0)
    # Without a recording the run has failed (needs). How far it came is then told by its lines, and not as 00:00.
    reached = last_sound(audio, length) - lead if length else max((at + (ms or 0) / 1000 for at, ms in asked), default=0.0)
    return c.verdict(MODE, folder, source, reached_s=max(0.0, reached), begun=begun, ended=next((r["wall"] for r in rows if r.get("kind") == "end"), None),
                     breaks=found(rows), needs={"20:00 of sound recorded": length >= c.LONG_S},
                     measured={"audio_s": round(length, 1), "lines_said": len(turns(rows)), "first_sound_ms_p50": c.percentile([ms for _, ms in first], 50), "first_sound_ms_p95": c.percentile([ms for _, ms in first], 95),
                               "p95_first_5_min": c.percentile([ms for at, ms in first if at < 300], 95), "p95_last_5_min": c.percentile([ms for at, ms in first if at > end - 300], 95)},
                     not_checked=NOT_CHECKED, waits=[(at, None if ms is None else at + ms / 1000) for at, ms in asked], drops=net.drops(folder, net.since(last["wall"], c.seconds(last["clock"])) if last and "clock" in last else None))


def exchanges(folder: Path) -> list[dict]:
    """The talk for the report: {at_s, sent, they, vox, ms}. `sent` is the time of day: the rig writes both clocks at the end."""
    rows = c.lines(folder / SOURCE)
    end = next((r for r in rows if r.get("kind") == "end"), None)
    zero = datetime.fromisoformat(end["wall"]).astimezone() - timedelta(seconds=c.seconds(end["clock"])) if end else None
    return [{"at_s": c.seconds(r["at"]), "sent": (zero + timedelta(seconds=c.seconds(r["at"]))).isoformat() if zero else None, "they": r["said"], "vox": r.get("vox") or "", "ms": r.get("first_ms")} for r in turns(rows)]


def taken(folder: Path) -> dict:
    """How turns were taken. An interruption is handled when Vox was speaking, was silent within a second and answered what was said. A mm-hm is ignored when Vox went on."""
    rows = c.lines(folder / SOURCE)
    cuts, hums = [r for r in rows if r.get("kind") == "cut"], [r for r in rows if r.get("kind") == "mmhm"]
    return {"interruptions tried": len(cuts), "interruptions handled": sum(bool(r.get("was_speaking") and (r.get("stop_ms") or 9999) <= 1000 and r.get("vox")) for r in cuts),
            "mm-hm tried": len(hums), "mm-hm ignored": sum(bool(r.get("went_on")) for r in hums)}


def evidence(folder: Path) -> str:
    """What the judge reads: the lines with their times, and the numbers. Nothing that anybody wrote about them."""
    rows, r = c.lines(folder / SOURCE), check(folder)
    told = []
    for x in rows:
        if x.get("kind") == "mmhm":
            told.append(f"[{x['at']}] PERSON says mm-hm while Vox speaks. Vox went on: {x.get('went_on')}")
        elif "said" in x:
            over = f" (spoken over Vox, which was silent after {x.get('stop_ms')} ms)" if x.get("kind") == "cut" else ""
            told.append(f"[{x['at']}] PERSON{over}: {x['said']}{' ' + x['then'] if x.get('then') else ''}\n    Vox heard: {x.get('heard', '(nothing)')}\n    VOX after {x.get('first_ms')} ms: {x.get('vox', '(nothing)')}")
    numbers = {k: r[k] for k in ("reached", "measured")}        # not the breaks that others found: the judge looks for itself
    return f"## What Vox knows about the person\n{c.known(folder)}\n\n## Numbers\n{json.dumps(numbers, indent=1)}\n\n## The conversation\n" + "\n".join(told)


if __name__ == "__main__":
    got = c.write(Path(sys.argv[1]).resolve(), check(Path(sys.argv[1]).resolve()))
    print(json.dumps(got, indent=1, ensure_ascii=False))
    sys.exit(0 if got["result"] == "pass" else 1)
