"""A typed question about the weather, answered as a spoken one is (tool_graphs/weather.py): from the source of the weather, by code. Before
this the chat searched the web for it, which took many times as long and was less sure.

    typed(app, text) -> the sentences, or None when it is no such question, or nobody knows where they live
"""
from __future__ import annotations

import logging

from app.local.tool_graphs import weather
from app.local.tool_graphs.shape import CHECK, DO, SAY, Talk
from app.local.tools.runtime import CallContext

log = logging.getLogger("app.local.ask.weather")


async def typed(app, text: str) -> list[str] | None:
    args = weather.match(app, text)
    if args is None:
        return None
    talk = Talk(app=app, ctx=CallContext(session_id=None, turn_id=None), words=text, args=args)
    try:
        step = await weather.understand(talk)
        while step == DO:
            step = await weather.do(talk)
            if step == CHECK:
                step = await weather.check(talk)
        if step != SAY or talk.outcome is None or not talk.outcome.executed:
            return None                         # the web is asked, as before
        await weather.say(talk)
    except Exception as exc:  # noqa: BLE001 - the web is there
        log.warning("ask: the weather was not told error=%s", type(exc).__name__)
        return None
    return talk.said or None
