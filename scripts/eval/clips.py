"""Three short clips of a streak to listen to: the best moment, the worst and the funniest, as the judge chose them in the three runs.

    python3 scripts/eval/clips.py voice|chat <run folder> <run folder> <run folder>

Of the three runs the strongest moment of each kind is taken. A conversation by voice is cut out of its recording. A chat has no sound, so its
moment is read aloud by two of the Mac's own voices, and written down beside it.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as c  # noqa: E402

LONGEST_S = 40.0
VOICES = {"PERSON": "Daniel", "VOX": "Samantha"}


def chosen(mode: str, folders: list[Path]) -> dict[str, tuple[Path, dict]]:
    source = {"voice": "timings.jsonl", "chat": "records.jsonl"}[mode]
    got = [(f, c.judged(f, f / source)["moments"]) for f in folders]
    return {m: max(((f, x[m]) for f, x in got), key=lambda p: p[1]["strength"]) for m in c.MOMENTS}


def _voice(folder: Path, at: float, out: Path) -> None:
    rows = c.lines(folder / "timings.jsonl")
    lead = next((float(r.get("zero_in_wav_s") or 0) for r in rows if r.get("kind") == "end"), 0.0)
    after = next((c.seconds(r["at"]) for r in rows if "said" in r and c.seconds(r["at"]) > at + 1), at + LONGEST_S)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(max(0, at + lead - 0.5)), "-t", str(min(LONGEST_S, after - at + 0.3)), "-i", str(folder / "audio.wav"), "-c:a", "aac", "-b:a", "96k", str(out)], check=True)


def _chat(folder: Path, at: float, out: Path) -> None:
    rows = sorted(c.lines(folder / "records.jsonl"), key=lambda r: r["at"])
    zero = datetime.fromisoformat(rows[0]["at"])
    row = min(rows, key=lambda r: abs((datetime.fromisoformat(r["at"]) - zero).total_seconds() - at))
    told = [("PERSON", row["question"]), ("VOX", row.get("answer") or "")]
    out.with_suffix(".md").write_text("\n\n".join(f"**{who}:** {text}" for who, text in told) + "\n")
    with tempfile.TemporaryDirectory() as d:
        parts = []
        for n, (who, text) in enumerate(told):
            parts.append(Path(d) / f"{n}.aiff")
            (Path(d) / f"{n}.txt").write_text(text or "nothing")
            subprocess.run(["say", "-v", VOICES[who], "-f", str(Path(d) / f"{n}.txt"), "-o", str(parts[-1])], check=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", *[a for p in parts for a in ("-i", str(p))], "-filter_complex", f"concat=n={len(parts)}:v=0:a=1", "-c:a", "aac", "-b:a", "96k", str(out)], check=True)


def save(mode: str, folders: list[Path]) -> Path:
    into = folders[-1].parent / f"streak-{folders[0].name.removeprefix('run-')}-to-{folders[-1].name.removeprefix('run-')}"
    into.mkdir(exist_ok=True)
    picked = chosen(mode, folders)
    for name, (folder, m) in picked.items():
        {"voice": _voice, "chat": _chat}[mode](folder, c.seconds(m["at"]), into / f"{name}.m4a")
    (into / "clips.json").write_text(json.dumps({n: {"run": f.name, **m} for n, (f, m) in picked.items()}, indent=1, ensure_ascii=False))
    return into


if __name__ == "__main__":
    print(save(sys.argv[1], [Path(p).resolve() for p in sys.argv[2:]]))
