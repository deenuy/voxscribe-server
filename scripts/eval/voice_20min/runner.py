"""Runs one 20-minute conversation by voice. What it says is given line by line, by whoever plays the person; the rig says, records and measures.

    runner.py start <n> --player-model <model>      checks the set-up, writes run.json with the version that is live, begins the recording
    runner.py start <n> --player-model <model> --room       the extra run after 3 of 3: the loudspeaker says the lines into the real microphone
    runner.py start <n> ... --memory-short          although the computer has too little memory left (short_of_memory.py)
    runner.py send '{"wake": 1}'                    then '{"say": "...", "topic": "..."}' and the other commands in rig/talk.py
    runner.py break <n> <MM:SS> "<what happened>"   logs a break. There is no command that takes one back
    runner.py finish <n>                            ends the recording, asks the judge, runs verify.py, prints the status

A run is begun from 00:00 and never continued. After a break: finish, repair, start the next number.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import common as c  # noqa: E402
import finish as f  # noqa: E402
import short_of_memory  # noqa: E402

CFG = c.config()
WORK = Path(CFG.get("work", "~/.voxscribe/eval-work")).expanduser()
ENV = {**os.environ, "VOX_EVAL_WORK": str(WORK)}


def folder(n: str) -> Path:
    return Path(CFG["voice_results"]).expanduser() / f"run-{n}"


def send(command: dict, timeout: float = 120) -> dict:
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(timeout)
        s.connect(str(WORK / "talk.sock"))
        s.sendall((json.dumps(command) + "\n").encode())
        return json.loads(s.makefile().readline())


def going_on() -> bool:
    """Whether a rig answers. A socket that nobody listens on is left from one that was stopped, and goes."""
    path = WORK / "talk.sock"
    if not path.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(30)
            s.connect(str(path))
            s.sendall(b'{"status": 1}\n')               # a question, and not only a knock: the rig reads one line from whoever comes
            s.makefile().readline()
            return True
    except TimeoutError:
        return True                                     # it listens, and is in the middle of a line
    except OSError:
        path.unlink(missing_ok=True)
        return False


def window() -> str:
    """The window that the pictures are taken of. Empty: there are none, and the run says so."""
    return subprocess.run(["swift", str(HERE / "rig" / "wins.swift"), CFG.get("app_name", "VoxScribe")], capture_output=True, text=True).stdout.strip()


def ready(room: bool = False) -> str:
    """Stops with the reason when something is not as it has to be. Returns the commit of the voice client."""
    def runs(pattern: str) -> bool:
        return subprocess.run(["pgrep", "-f", pattern], capture_output=True).returncode == 0
    tap = WORK / "tap.raw"
    size = tap.stat().st_size if tap.exists() else 0
    time.sleep(1)
    battery = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True).stdout
    source = subprocess.run(["SwitchAudioSource", "-c", "-t", "input"], capture_output=True, text=True).stdout.strip()
    out = subprocess.run(["SwitchAudioSource", "-c", "-t", "output"], capture_output=True, text=True).stdout.strip()
    loud = subprocess.run(["osascript", "-e", "output volume of (get volume settings) & output muted of (get volume settings)"], capture_output=True, text=True).stdout.replace(" ", "").split(",")
    left = int(battery.split("%")[0].split()[-1]) if "%" in battery else 100
    for wrong, why in ((not (WORK / "restore.sh").exists(), "there is no restore.sh to give the sound back"), (not room and source != "BlackHole 2ch", f"the microphone is {source}"),
                       (not room and not runs("room.py"), "room.py does not run"), (room and "BlackHole" in source + out, f"microphone {source} and loudspeaker {out} are not the real ones"),
                       (room and (loud[:1] in (["0"], [""]) or "true" in loud), "the loudspeaker is silent"), (not tap.exists() or tap.stat().st_size <= size, "the tap records nothing"),
                       (left < 40 and "AC Power" not in battery, f"the battery is at {left} percent"), (going_on(), "another run is going on")):
        if wrong:
            raise SystemExit(f"Not started: {why}.")
    return c.git("rev-parse", "HEAD", cwd=Path(CFG["client_dir"]).expanduser())


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = a.add_subparsers(dest="do", required=True)
    p = sub.add_parser("start")
    p.add_argument("n")
    p.add_argument("--player-model", required=True)
    p.add_argument("--room", action="store_true")
    p.add_argument("--memory-short", action="store_true", help="begin although the computer has too little memory left; run.json says so")
    sub.add_parser("send").add_argument("command")
    p = sub.add_parser("break")
    p.add_argument("n")
    p.add_argument("at")
    p.add_argument("what")
    sub.add_parser("finish").add_argument("n")
    got = a.parse_args()
    if got.do == "start":
        client, commit = ready(got.room), c.live_commit(CFG)
        if client != commit:
            raise SystemExit(f"Not started: the voice client is {client[:7]} and the engine {commit[:7]}.")
        seen = short_of_memory.look()
        if (why := short_of_memory.short(seen)) and not got.memory_short:
            raise SystemExit(f"Not started: {why}. Close programs, or start with --memory-short: then the run says so.")
        run = f.begin("voice", got.n + ("-room" if got.room else ""), folder(got.n).parent, commit, got.player_model, client_commit=client, app=c.app_version(), room=got.room, memory=seen)
        shown = window()
        print(f"pictures of window {shown}" if shown else "NO PICTURES: no window of the app was found")
        with open(WORK / "talk.out", "w") as out:
            rig = subprocess.Popen([str(Path(CFG["rig_python"]).expanduser()), "-u", str(HERE / "rig" / "talk.py"), str(run)], env={**ENV, "VOX_EVAL_WINDOW": shown, **({"VOX_EVAL_MIC": CFG.get("room_mic", "MacBook Pro Microphone"), "VOX_EVAL_SPEAKER": CFG.get("room_speaker", "MacBook Pro Speakers")} if got.room else {})}, stdout=out, stderr=out, start_new_session=True)
        for _ in range(60):
            if (WORK / "talk.sock").exists():
                return print("ready:", run)
            if rig.poll() is not None:
                break
            time.sleep(0.5)
        rig.terminate()
        f.not_begun(run)
        raise SystemExit(f"The rig did not start, see {WORK / 'talk.out'}")
    if got.do == "send":
        print(json.dumps(send(json.loads(got.command)), ensure_ascii=False))
    elif got.do == "break":
        f.log_break(folder(got.n), got.at, got.what)
    else:
        if going_on():
            send({"end": 1})
        subprocess.run([str(WORK / "restore.sh")], stdout=subprocess.DEVNULL)       # the owner's sound first: the judge takes its time
        f.finish("voice", folder(got.n))


if __name__ == "__main__":
    main()
