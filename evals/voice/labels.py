"""A sheet for a person to fill in: answers whose quality no rule can decide (warmth, the natural way of talking,
whether it helped). Nothing here judges. A model may be asked to only after a person has labelled enough of these for
its verdicts to be compared with theirs.

    uv run python -m evals.voice.labels --engine http://127.0.0.1:8000 --out labels.csv

Holds the suite's made-up conversations and writes one row for each answer of the reply model, with the turns before
it. The question is the first line of every case. The columns `label` (yes or no) and `why` (one line) are left
empty: a person fills them in. The file stays on this machine: the answers
are the assistant's own words, so do not commit it.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import csv
import os
import sys

import httpx

from evals.voice import suite
from evals.voice.__main__ import NotFit, headers, preflight

COLUMNS = ("case_id", "case", "reply", "label", "why")
QUESTION = "Would you want to hear this answer, here, from a good friend who is quick and kind?"


def rows(judged: list[suite.Judged]) -> list[tuple[str, ...]]:
    out, before, conversation = [], [], None
    for j in judged:
        if j.conversation != conversation:
            conversation, before = j.conversation, []
        if j.route == suite.MODEL and j.answer:
            case = "\n".join([QUESTION, *before, f"Person: {j.say}"])
            out.append((f"{j.conversation}-turn-{j.turn}", case, j.answer, "", ""))
        before += [f"Person: {j.say}", f"Assistant: {j.answer}"]
    return out


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.voice.labels", description="Make a sheet for a person to label.")
    parser.add_argument("--engine", default=os.environ.get("VOXSCRIBE_ENGINE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--out", required=True, help="the CSV file to write")
    args = parser.parse_args(argv)
    async with httpx.AsyncClient(base_url=args.engine.rstrip("/"), headers=headers(), trust_env=False) as http:
        try:
            await preflight(http)
        except NotFit as exc:
            print(f"NOT RUN. {exc}", file=sys.stderr)
            return 2

        async def forget(meeting: str) -> None:
            with contextlib.suppress(httpx.HTTPError):
                await http.delete(f"/v1/meetings/{meeting}", timeout=15)

        judged = [j for c in suite.conversations() for j in await suite.hold(http, c, forget)]
    found = rows(judged)
    with open(args.out, "w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(COLUMNS)
        writer.writerows(found)
    print(f"{len(found)} answers to label, in {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
