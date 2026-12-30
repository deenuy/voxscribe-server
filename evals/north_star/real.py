"""The same assistant with the person's own calendar, lists, books and the web: does the running engine tell what is really there?

    VOXSCRIBE_TOKEN=... python -m evals.north_star.real --catalogue FILE --out FOLDER [--engine http://127.0.0.1:8710]

For the owner on the engine's own computer, and only with their word. It reads and changes nothing: it asks questions, presses no card, and reads the calendar with the one
request that lists entries. Mail is never asked about. Its questions are taken out of the history again, those and no others. What was said stays in FOLDER, on this
computer; what is printed has counts and no word of the person.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import yaml

from app.local.tools import apple, builtin
from evals.north_star import truth
from evals.north_star.__main__ import typed


async def entries(now: datetime, leave_out: tuple[str, ...]) -> list:
    """Fourteen days of the real calendar, and the week behind. Reads only."""
    app = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(apple_calendars_exclude=leave_out, vox_timezone=str(now.tzinfo))))
    read = apple.executor(app, builtin.APPLE_EVENTS)
    got = await read({"start": (now - timedelta(days=7)).astimezone(UTC).isoformat(), "end": (now + timedelta(days=14)).astimezone(UTC).isoformat()})
    return list(got.items)


async def main() -> int:
    o = argparse.ArgumentParser(prog="python -m evals.north_star.real", description=__doc__.splitlines()[0])
    o.add_argument("--catalogue", type=Path, required=True)
    o.add_argument("--out", type=Path, required=True)
    o.add_argument("--engine", default="http://127.0.0.1:8710")
    o.add_argument("--zone", default="America/Toronto")
    o.add_argument("--leave-out", default="", help="calendars that the engine leaves out, with commas")
    given = o.parse_args()
    if not (token := os.environ.pop("VOXSCRIBE_TOKEN", "")):
        raise SystemExit("VOXSCRIBE_TOKEN is not in the environment")
    cases = [c for c in yaml.safe_load(given.catalogue.read_text(encoding="utf-8"))["cases"] if c.get("real")]
    now = datetime.now(ZoneInfo(given.zone))
    folder = given.out / f"{now:%Y%m%d-%H%M%S}-real"
    folder.mkdir(parents=True, mode=0o700)
    rows = []
    async with httpx.AsyncClient(base_url=given.engine, headers={"Authorization": f"Bearer {token}"}, timeout=200) as http:
        events = await entries(now, tuple(x.strip().casefold() for x in given.leave_out.split(",") if x.strip()))
        reminders = [i["text"] for i in (await http.get("/v1/reminders")).raise_for_status().json()["items"]]
        promises = [c["what"] for c in (await http.get("/v1/commitments")).raise_for_status().json()["commitments"] if c["direction"] == "i_owe" and c["state"] in ("open", "waiting")]
        for case in cases:
            row = {"case_id": case["id"], "ask": case["ask"], "truth": case["truth"]}
            thread = None
            try:
                run = await typed(http, case["ask"], None)
                thread = run["threadId"]
                said = " ".join([run["answer"] or "", *(json.dumps(b, ensure_ascii=False) for b in run["blocks"])])
                row |= {"wrong": truth.wrong(case["truth"], said, events=events, titles=reminders if case["truth"] == "reminders" else promises, now=now), "ms": run["ms"], "said": said}
            except Exception as exc:  # noqa: BLE001 - a crash is a failed case
                row |= {"wrong": [type(exc).__name__], "ms": None, "said": ""}
            finally:
                if thread:
                    await http.delete(f"/v1/ask/recent/ask/{thread}")
            rows.append(row)
            print(f"{case['id']:<8}{case['truth']:<20}{'right' if not row['wrong'] else '; '.join(row['wrong'])}", flush=True)
    path = folder / "results.jsonl"
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    path.chmod(0o600)
    print(f"{sum(not r['wrong'] for r in rows)} of {len(rows)} right")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
