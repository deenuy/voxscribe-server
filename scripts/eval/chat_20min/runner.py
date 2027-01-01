"""Runs one 20-minute conversation in the app's desktop chat. The messages are typed into the app, by whoever plays the person. This script never
types and never talks to the engine's chat: it writes down the version, and takes the times and the words out of the engine's own records.

    runner.py start <n> --player-model <model> --app <version>     writes run.json with the version that is live
    runner.py break <n> <MM:SS> "<what happened>"                   logs a break that only the screen shows: a closed or frozen window
    runner.py finish <n> --thread <conversation>                    reads the conversation, asks the judge, runs verify.py, prints the status

A run is begun from 00:00 in a new conversation and never continued. After a break: finish, repair, start the next number.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import common as c  # noqa: E402
import finish as f  # noqa: E402

CFG = c.config()
RECORDS = """SET default_transaction_read_only = on;
SELECT json_build_object('run', r.id, 'at', r.created_at, 'finished', r.finished_at, 'question', r.question, 'answer', r.answer, 'intent', r.intent, 'ms', r.latency_ms,
  'first_ms', r.checks->>'firstMs', 'interrupted', r.interrupted, 'model', r.model) FROM ask_runs r WHERE r.thread_id = '{thread}' ORDER BY r.created_at;"""


def folder(n: str) -> Path:
    return Path(CFG["chat_results"]).expanduser() / f"run-{n}"


def records(thread: str) -> str:
    """The conversation as the engine kept it, one line for each message. Reading only."""
    out = subprocess.run(["ssh", CFG["host"], f"{CFG['psql']} -X -q -At -d {CFG.get('database', 'voxscribe')}"], input=RECORDS.format(thread=uuid.UUID(thread)), capture_output=True, text=True, check=True).stdout
    return "".join(x + "\n" for x in out.splitlines() if x.startswith("{"))


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = a.add_subparsers(dest="do", required=True)
    p = sub.add_parser("start")
    p.add_argument("n")
    p.add_argument("--player-model", required=True)
    p.add_argument("--app", required=True)
    p = sub.add_parser("break")
    p.add_argument("n")
    p.add_argument("at")
    p.add_argument("what")
    p = sub.add_parser("finish")
    p.add_argument("n")
    p.add_argument("--thread", required=True)
    got = a.parse_args()
    if got.do == "start":
        print("ready:", f.begin("chat", got.n, folder(got.n).parent, c.live_commit(CFG), got.player_model, app=got.app))
    elif got.do == "break":
        f.log_break(folder(got.n), got.at, got.what)
    else:
        if not (folder(got.n) / "records.jsonl").exists():
            (folder(got.n) / "records.jsonl").write_text(records(got.thread))
        f.finish("chat", folder(got.n))


if __name__ == "__main__":
    main()
