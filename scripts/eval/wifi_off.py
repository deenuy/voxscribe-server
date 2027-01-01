"""Takes the client's own Wi-Fi away for ten seconds in the middle of a chat or a talk, gives it back, and says what came of the question.

    python3 scripts/eval/wifi_off.py chat --when before|waiting|answering         says what it would do, and does nothing
    python3 scripts/eval/wifi_off.py chat --when before|waiting|answering --yes   does it
    python3 scripts/eval/wifi_off.py voice ...

Whoever tests asks one question in the app, in the chat or aloud, when this says so. Passed: the engine has it once, its answer was there within 15 s of the cut, and nobody
pressed anything. What the screen showed or Vox said is the tester's to write down: this sees only the engine's records.

The Wi-Fi comes back by itself. Before it is switched off, two processes of their own are started that switch it on, after the time and once more twenty seconds later. They
live on when this script, its terminal or whoever called it is gone. Nothing else is changed, and no word of the question is read: the records are asked for counts and times.
It runs on a Mac whose way to the server is the Wi-Fi. With a cable it refuses, since the cut would be none.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as c  # noqa: E402

OFF_S, WITHIN_S, AGAIN_S, LOOK_S = 10, 15.0, 20, 60
TOOL = "/usr/sbin/networksetup"
WHEN = {"before": "The Wi-Fi goes off now. Ask your question as soon as it is off.",
        "waiting": "Ask a question that needs a look-up. The Wi-Fi goes off 1 second after you press Return here, so press it as you send.",
        "answering": "Ask for a long story. Press Return here when the answer has begun."}
# One row for each time the engine ran something since the cut, without its words: when, how long, and a mark that is the same for the same words.
ROWS = {"chat": "SELECT json_build_object('at', created_at, 'end', finished_at, 'same', md5(question)) FROM ask_runs WHERE modality = 'text' AND created_at >= '{since}' ORDER BY created_at",
        "voice": "SELECT json_build_object('at', t.started_at, 'end', r.created_at, 'same', md5(t.user_text)) FROM turns t LEFT JOIN replies r ON r.meeting_id = t.meeting_id AND r.turn_n = t.turn_n"
                 " WHERE t.started_at::timestamptz >= '{since}' ORDER BY t.started_at"}


def run(*args: str) -> str:
    return subprocess.run(args, capture_output=True, text=True, timeout=20).stdout


def wifi(ports: str) -> str | None:
    """The device of the Wi-Fi in `networksetup -listallhardwareports`."""
    found = re.search(r"Hardware Port: Wi-Fi\nDevice: (\w+)", ports)
    return found.group(1) if found else None


def way(route: str) -> str | None:
    """The device the computer reaches the outside through, in `route -n get default`."""
    found = re.search(r"interface: (\w+)", route)
    return found.group(1) if found else None


def give_back(device: str, after_s: int) -> None:
    """A process of its own, with no tie to this one, that switches the Wi-Fi on."""
    subprocess.Popen(["/bin/sh", "-c", f"trap '' HUP INT TERM; sleep {after_s}; {TOOL} -setairportpower {device} on"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def verdict(rows: list[dict], cut: datetime) -> dict:
    """What the records say. `rows` are of the time since shortly before the cut."""
    times = [datetime.fromisoformat(r["end"]) for r in rows if r.get("end")]
    times = [t if t.tzinfo else t.replace(tzinfo=UTC) for t in times]
    after = [(t - cut).total_seconds() for t in times if t > cut]
    twice = len(rows) - len({r["same"] for r in rows})
    done = min(after) if after else None
    return {"runs": len(rows), "run_twice": twice, "answered_after_s": round(done, 1) if done is not None else None,
            "passed": len(rows) == 1 and twice == 0 and done is not None and done <= WITHIN_S}


def records(cfg: dict, mode: str, since: datetime) -> list[dict]:
    sql = f"SET default_transaction_read_only = on;\n{ROWS[mode].format(since=since.isoformat())};"
    out = subprocess.run(["ssh", "-o", "ConnectTimeout=5", cfg["host"], f"{cfg['psql']} -X -q -At -d {cfg.get('database', 'voxscribe')}"], input=sql, capture_output=True, text=True, timeout=30).stdout
    return [json.loads(x) for x in out.splitlines() if x.startswith("{")]


def main() -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("mode", choices=ROWS)
    a.add_argument("--when", choices=WHEN, required=True)
    a.add_argument("--yes", action="store_true", help="switch the Wi-Fi off. Without it nothing is done")
    got, cfg = a.parse_args(), c.config()
    device, through = wifi(run(TOOL, "-listallhardwareports")), way(run("/sbin/route", "-n", "get", "default"))
    if device is None or through != device:
        print(f"refused: this computer does not reach the outside through its Wi-Fi (Wi-Fi: {device}, way out: {through})")
        return 2
    print(f"{got.mode}, {got.when}: Wi-Fi {device} off for {OFF_S} s. {WHEN[got.when]}")
    if not got.yes:
        print("nothing was done: say --yes")
        return 0
    input("Press Return. ")
    if got.when == "waiting":
        time.sleep(1)
    give_back(device, OFF_S)
    give_back(device, OFF_S + AGAIN_S)
    cut = datetime.now(UTC)
    subprocess.run([TOOL, "-setairportpower", device, "off"], check=True)
    print("off")
    time.sleep(OFF_S)
    until = time.monotonic() + LOOK_S
    while time.monotonic() < until and f"{device}): On" not in run(TOOL, "-getairportpower", device):
        time.sleep(0.5)
    print(f"on again after {(datetime.now(UTC) - cut).total_seconds():.0f} s")
    begun = cut.timestamp() - (0 if got.when == "before" else 30)
    found: dict = {}
    while time.monotonic() < until:
        try:
            found = verdict(records(cfg, got.mode, datetime.fromtimestamp(begun, UTC)), cut)
        except (subprocess.TimeoutExpired, json.JSONDecodeError):
            pass
        if found.get("answered_after_s") is not None:
            break
        time.sleep(1)
    print(json.dumps({"tag": "NET", "mode": got.mode, "when": got.when, "cut": cut.isoformat(), **found}, indent=1))
    return 0 if found.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
