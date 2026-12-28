"""Hold the voice suite's conversations with a running engine.

    uv run python -m evals.voice --engine http://127.0.0.1:8000

The engine's token is read from VOXSCRIBE_TOKEN and, where people sign in, a person's identity token from
VOXSCRIBE_IDENTITY_TOKEN. Neither is an argument, and neither is printed.

It ends with 0 when every threshold in evals/thresholds.json is met, 1 when one is missed, and 2 when the
engine is not fit to be asked: not reachable, or without a model it is configured to use.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import ipaddress
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx

from evals.voice import suite

SAID = {
    "runtime_down": "The local model server on the engine's machine does not answer, so {name} cannot be used.",
    "not_installed": "{name}, the model that {role}, is not installed on the engine's machine. Install it there with:"
                     " ollama pull {name}",
}
ROLES = {"reply": "answers in a conversation", "llm": "writes summaries and works in runs",
         "liveLlm": "helps live", "embedding": "searches your sources"}


class NotFit(Exception):
    """The engine cannot be evaluated, in words for the person who runs this."""


async def preflight(http: httpx.AsyncClient) -> list[str]:
    """Raises NotFit. Returns what is wrong and does not stop a conversation."""
    try:
        res = await http.get("/v1/health", timeout=15)
        providers = res.json()["providers"]
    except (httpx.HTTPError, ValueError, KeyError):
        raise NotFit("The engine does not answer at this address.") from None
    if "reply" not in providers:
        raise NotFit("This engine is too old to say whether its reply model is there. Update it first.")
    warnings = []
    for key, role in ROLES.items():
        state = providers.get(key) or {}
        if state.get("ok"):
            continue
        words = SAID.get(state.get("reason"), "{name} is not ready.").format(
            name=str(state.get("name", key)).removeprefix("ollama:"), role=role)
        if key == "reply":
            raise NotFit(words)
        warnings.append(words)
    items = await http.get("/v1/reminders", timeout=15)
    if items.status_code in (401, 403):
        raise NotFit("The engine refused the token. Set VOXSCRIBE_TOKEN, and VOXSCRIBE_IDENTITY_TOKEN where people"
                     " sign in.")
    if items.status_code != 200:
        raise NotFit(f"The engine answered {items.status_code} to a plain question about reminders.")
    since = datetime.now(UTC) - timedelta(hours=12)
    late = [i for i in items.json()["items"]
            if i["state"] in ("fired", "missed") and datetime.fromisoformat(i["dueAt"]) > since]
    if late:
        warnings.append(f"{len(late)} reminder(s) came due in the last 12 hours. One that nobody has heard yet would"
                        " be given to this run instead of the person. Hear them first, or use --reminders-heard.")
    return warnings


async def _timers(http: httpx.AsyncClient) -> set[str]:
    items = (await http.get("/v1/reminders", timeout=15)).json()["items"]
    return {i["id"] for i in items if i["state"] == "scheduled"}


async def _told(http: httpx.AsyncClient) -> set[str]:
    """The ids of the remembered items that say, word for word, what the suite asks to have remembered.
    Nothing else is ever listed here, because what this returns is deleted after the run."""
    found, cursor, told = set(), None, suite.told()
    while True:
        res = await http.get("/v1/memory", params={"limit": 100, **({"cursor": cursor} if cursor else {})}, timeout=15)
        if res.status_code != 200:
            return found
        page = res.json()
        found |= {i["id"] for i in page["items"] if suite.plain(i["content"]) in told}
        if (cursor := page["nextCursor"]) is None:
            return found


def on_the_engines_machine(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _headers() -> dict[str, str]:
    token, person = (os.environ.get(n, "").strip() for n in ("VOXSCRIBE_TOKEN", "VOXSCRIBE_IDENTITY_TOKEN"))
    return {**({"Authorization": f"Bearer {token}"} if token else {}), **({"X-Identity-Token": person} if person else {})}


def show(judged: list[suite.Judged], found: dict, short: list[str], *, answers: bool, times_count: bool) -> None:
    for j in judged:
        if j.outcome != suite.RIGHT or answers:
            detail = f" ({j.why})" if j.why else f" (expected {j.expected_route})" if j.outcome == suite.WRONG_ROUTE else ""
            print(f"  {j.outcome:<11} {j.conversation} turn {j.turn} [{j.route or 'none'}] {j.say}{detail}")
            if answers:
                print(f"{'':14}{j.answer or '(nothing)'}")
    print(f"\nTurns         {found['turns']}\nAnswered      {found['answered']} ({found['answered_percent']} percent)")
    print(f"Right         {found['right']} ({found['right_percent']} percent)\nNot right     {found['not_right']}")
    print(f"Wrong route   {found['wrong_routes']}\nLost          {found['fallbacks']}")
    for route, t in found["first_sentence"].items():
        print(f"First sentence, by a {route:<6} median {t['p50_ms']} ms, 95th percentile {t['p95_ms']} ms, {t['turns']} turns")
    if not times_count:
        print("The times include the network, so they are shown and not judged. Run this on the engine's machine for that.")
    if owed := sum(j.owed for j in judged):
        print(f"\nTELL THE PERSON: {owed} reminder line(s) they were owed were given to this run.")
    print("\nPASSED" if not short else "\nNOT PASSED\n" + "\n".join(f"  - {line}" for line in short))


async def run(http: httpx.AsyncClient, url: str, args: argparse.Namespace) -> int:
    try:
        warnings = await preflight(http)
    except NotFit as exc:
        print(f"NOT RUN. {exc}", file=sys.stderr)
        return 2
    for words in warnings:
        print(f"Note: {words}", file=sys.stderr)
    if any("--reminders-heard" in w for w in warnings) and not args.reminders_heard:
        print("NOT RUN.", file=sys.stderr)
        return 2

    async def forget(meeting: str) -> None:
        with contextlib.suppress(httpx.HTTPError):
            await http.delete(f"/v1/meetings/{meeting}", timeout=15)

    async def forget_what_was_told() -> None:
        for item in await _told(http) - known:
            await http.delete(f"/v1/memory/{item}", timeout=15)

    before, known, judged = await _timers(http), await _told(http), []
    try:
        for _ in range(args.repeat):
            for conversation in suite.conversations():
                if args.only and conversation["id"] not in args.only:
                    continue
                judged += await suite.hold(http, conversation, forget)
                await forget_what_was_told()
                print(".", end="", file=sys.stderr, flush=True)
    finally:                    # a timer that a lost turn left running would ring for the person
        await forget_what_was_told()
        for item in await _timers(http) - before:
            await http.delete(f"/v1/reminders/{item}", timeout=15)
        print(file=sys.stderr)
    found, limits = suite.scores(judged), json.loads(suite.THRESHOLDS.read_text())["voice"]
    times_count = on_the_engines_machine(url)
    short = suite.missed(found, limits, times_count=times_count)
    show(judged, found, short, answers=args.show, times_count=times_count)
    if args.out:
        about = {"suite": "voice", "at": datetime.now(UTC).isoformat(), "times_count": times_count}
        with open(args.out, "w") as out:
            json.dump(suite.as_record(found, short, judged, about), out, indent=2)
    return 1 if short else 0


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.voice", description="Hold conversations with a running engine.")
    parser.add_argument("--engine", default=os.environ.get("VOXSCRIBE_ENGINE_URL", "http://127.0.0.1:8000"),
                        help="its address (or VOXSCRIBE_ENGINE_URL)")
    parser.add_argument("--repeat", type=int, default=1, help="hold every conversation this many times")
    parser.add_argument("--only", action="append", help="one conversation, by id; may be repeated")
    parser.add_argument("--show", action="store_true", help="print every answer, not only what went wrong")
    parser.add_argument("--out", help="write the scores to this file, without the answers")
    parser.add_argument("--reminders-heard", action="store_true", help="the person has heard the reminders that came due")
    args = parser.parse_args(argv)
    url = args.engine.rstrip("/")
    async with httpx.AsyncClient(base_url=url, headers=_headers(), trust_env=False) as http:
        return await run(http, url, args)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
