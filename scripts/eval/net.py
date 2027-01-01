"""The network during a run, looked at every second, so that a drop is proven and not guessed. finish.begin starts it, finish ends it.

    python3 scripts/eval/net.py <run folder>

net.jsonl gets a line for each change: {"down": time, "side": "client"|"server"} and {"up": time, "seconds": n}. It asks only whether the server's ssh port and a
public address take a connection. So it knows the network and nothing of the engine: an engine that stands still on a good network is Vox's fault and no drop.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as c  # noqa: E402

EVERY_S, WAIT_S = 1.0, 1.5
RECOVERED_S = 15.0              # the owner, 1 January 2027: a drop that Vox recovers from within 15 s is no break


def reaches(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=WAIT_S):
            return True
    except OSError:
        return False


def watch(folder: Path) -> None:
    host, down = c.config()["host"].split("@")[-1], None
    (folder / "net.pid").write_text(str(os.getpid()))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with open(folder / "net.jsonl", "a", buffering=1) as f:
        f.write(json.dumps({"begun": datetime.now().astimezone().isoformat()}) + "\n")
        while True:
            at = datetime.now().astimezone()
            good = reaches(host, 22)
            if not good and down is None:
                down = at
                f.write(json.dumps({"down": at.isoformat(), "side": "server" if reaches("1.1.1.1", 443) else "client"}) + "\n")
            elif good and down is not None:
                f.write(json.dumps({"up": at.isoformat(), "seconds": round((at - down).total_seconds(), 1)}) + "\n")
                down = None
            time.sleep(EVERY_S)


def begin(folder: Path) -> None:
    with open(os.devnull, "w") as nothing:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(folder)], stdout=nothing, stderr=nothing, start_new_session=True)


def end(folder: Path) -> None:
    pid = folder / "net.pid"
    if pid.exists():
        try:
            os.kill(int(pid.read_text()), signal.SIGTERM)
        except (OSError, ValueError):
            pass
        pid.unlink(missing_ok=True)


def drops(folder: Path, zero: datetime | None) -> list[dict]:
    """[{from_s, to_s, side}] on the clock of the run. One that had not ended reaches to the end of the run."""
    out: list[dict] = []
    for row in c.lines(folder / "net.jsonl"):
        if zero is not None and "down" in row:
            out.append({"from_s": (datetime.fromisoformat(row["down"]) - zero).total_seconds(), "to_s": None, "side": row["side"]})
        elif out and "up" in row and zero is not None:
            out[-1]["to_s"] = (datetime.fromisoformat(row["up"]) - zero).total_seconds()
    return out


def sort(breaks: list[dict], waits: list[tuple[float, float | None]], found: list[dict]) -> tuple[list[dict], list[dict]]:
    """(the breaks that count, the drops that were recovered from). `waits`: for each question when it was asked, and when its answer began. A break in a wait that
    a drop fell into carries the mark NET. When the answer began within 15 s of the drop it is none."""
    recovered, marked = [], []
    for b in breaks:
        wait = next(((a, z) for a, z in waits if a - 1 <= b["at_s"] <= (z if z is not None else a + 120) + 1), None)
        drop = next((d for d in found if wait and d["from_s"] <= (wait[1] if wait[1] is not None else float("inf")) and (d["to_s"] is None or d["to_s"] >= wait[0])), None)
        if drop is None:
            marked.append(b)
        elif wait[1] is not None and wait[1] - drop["from_s"] <= RECOVERED_S and "no answer" not in b["what"]:
            recovered.append({**b, "net": True, "recovered_after_s": round(wait[1] - max(drop["from_s"], 0), 1)})
        else:
            marked.append({**b, "net": True})
    return marked, recovered


def since(text: str, seconds: float) -> datetime:
    """The start of a run of which one moment is known on both clocks."""
    return datetime.fromisoformat(text).astimezone() - timedelta(seconds=seconds)


if __name__ == "__main__":
    watch(Path(sys.argv[1]).resolve())
