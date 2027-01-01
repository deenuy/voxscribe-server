"""LLM adapter: streaming Ollama client for spoken replies.

Streams token-by-token from Ollama's /api/chat endpoint (multi-turn).
Default model: llama3.2 (3B class, per VOICE-AUTOPILOT.md model split).
Configurable via app.state.settings.voice_reply_model.

The model server's address is the configured one (OLLAMA_HOST), given to configure() when
the engine starts. The wake loop ensures that only short replies (2-3 sentences max) are
requested by the system prompt; latency budget is 800 ms to first audio on idle machine.

Multi-turn: pass `history` as a list of {"role": "user"|"assistant", "content": ...}
dicts (last N turns) to maintain conversation context across wake-loop turns.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator

import httpx

from app.local.config import Config
from app.local.egress import gate
from app.local.tools.apple import without_titles
from app.local.usage import meter
from app.local.usage.answers import Answer
from app.local.voice.replying import while_replying

log = logging.getLogger("app.local.llm_adapter")

_host = Config.ollama_host   # until configure(): the setting's own default
_DEFAULT_REPLY_MODEL = "llama3.2"   # 3B class; fast spoken replies
_DEFAULT_MODEL = _DEFAULT_REPLY_MODEL  # backward-compat alias
_REQUEST_TIMEOUT = 30.0   # llama3.2 first-token <3s warm; 30s covers cold load
_KEEP_ALIVE = "10m"       # keep model in VRAM between turns (no reload penalty)
_HISTORY_TURNS = 5        # keep last N user+assistant pairs in context
# How a spoken reply is written. The voice model comes with a temperature of 1 and a penalty of 1.5 on every word that was just used: it
# went looking for unusual words, and wrote odd and wrong sentences. Compared on 2026-12-31 on 21 lines of a made-up talk: 18 words a
# reply against 28, 4 comparisons against 8, and what was said before was named right.
SPOKEN = {"temperature": 0.6, "top_p": 0.9, "presence_penalty": 0}
WHOLE_CHARS = 24_000      # of a Whole conversation: about 6,000 tokens, half of what the model server keeps for one request
WHOLE_STEP = 20           # so many messages go at a time when it is longer than that

def configure(host: str) -> None:
    """Set the model server's address (at start-up, from the configuration). An address without a
    scheme, as the model server's own setting allows, is taken as http."""
    global _host
    host = host.strip().rstrip("/")
    _host = host if "://" in host else f"http://{host}"


def chat_url() -> str:
    return f"{_host}/api/chat"


_KNOWN: dict[str, tuple[str, bool]] = {}      # a model as it is set -> (the model that answers, whether it can think first)


async def usable(model: str) -> tuple[str, bool]:
    """The model that answers for this one, and whether thinking has to be turned off for it. A model that the server does not
    have is answered for by the fallback, so that a setting for a model that was never downloaded costs no reply. Asked once
    for each model; the fallback itself is never asked about. When the server cannot say, the model is taken as it is."""
    if model == _DEFAULT_REPLY_MODEL or model in _KNOWN:
        return _KNOWN.get(model, (model, False))
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            shown = await client.post(f"{_host}/api/show", json={"model": model})
        if shown.status_code == 404:
            log.warning("llm_adapter: model=%s is not on the model server, answering with %s", model, _DEFAULT_REPLY_MODEL)
            _KNOWN[model] = (_DEFAULT_REPLY_MODEL, False)
        elif shown.status_code == 200:
            _KNOWN[model] = (model, "thinking" in (shown.json().get("capabilities") or ()))
    except Exception as exc:  # noqa: BLE001 - see above
        log.info("llm_adapter: the model server did not describe model=%s (%s)", model, type(exc).__name__)
    return _KNOWN.get(model, (model, False))


class _Aloud:
    """Leaves out what a model wrote to itself before its answer, between <think> and </think>: none of it is for the ear."""

    _OPEN, _CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self._head, self._state = "", "start"       # start, inside, aloud

    def said(self, token: str) -> str:
        if self._state == "aloud":
            return token
        self._head += token
        if self._state == "start":
            begun = self._head.lstrip()
            if self._OPEN.startswith(begun[:len(self._OPEN)]) and len(begun) < len(self._OPEN):
                return ""                           # may still become the opening mark
            if not begun.startswith(self._OPEN):
                self._state, out, self._head = "aloud", self._head, ""
                return out
            self._state = "inside"
        if self._CLOSE not in self._head:
            return ""
        self._state, out, self._head = "aloud", self._head.split(self._CLOSE, 1)[1].lstrip(), ""
        return out


def _seconds(nanoseconds: object) -> float | None:
    known = isinstance(nanoseconds, (int, float)) and not isinstance(nanoseconds, bool) and nanoseconds >= 0
    return nanoseconds / 1e9 if known else None


def _build_system_prompt() -> str:
    from datetime import UTC, datetime
    now = datetime.now(UTC)
    date_str = now.strftime("%A, %B %-d, %Y")  # e.g. "Saturday, October 18, 2026"
    time_str = now.strftime("%-I:%M %p UTC")   # e.g. "12:30 AM UTC"
    return (
        f"You are a helpful voice assistant. Today is {date_str}, {time_str}. "
        "Reply in 1-2 short sentences only. "
        "Be direct and conversational. No markdown, no lists, no headers. "
        "Keep replies under 30 words."
    )


class Whole(list):
    """A conversation that goes along whole, and not only its last turns: what was said in the first minute is known in the twentieth.
    When it is too long its oldest part goes in one piece and not turn by turn, so that what the model server has read already stays the
    beginning of the next request."""

    def begins(self) -> int:
        """The first message that still goes along."""
        sizes = [len(str(m.get("content") or "")) for m in self]
        left, at = sum(sizes), 0
        while left > WHOLE_CHARS and at + WHOLE_STEP < len(self):
            left -= sum(sizes[at:at + WHOLE_STEP])
            at += WHOLE_STEP
        return at


def chat_messages(user_text: str, system_prompt: str | None = None,
                  history: list[dict] | None = None,
                  recency_note: str | None = None) -> list[dict]:
    """The messages of one reply request: the system prompt, the last turns, what is said again
    just before the person's words, then their words.

    Small models weight early and late tokens most strongly, so what must be fresh is said again
    last. `recency_note` is that text (the date and time, a note about this turn); "" repeats
    nothing. None repeats the whole system prompt, which is what a caller that passes no note
    has always had."""
    messages: list[dict] = [{"role": "system", "content": system_prompt or _build_system_prompt()}]
    if history:
        # user and assistant for each turn; no entry read out of a calendar goes along
        messages.extend(without_titles(history[history.begins():] if isinstance(history, Whole) else history[-(2 * _HISTORY_TURNS):]))
    late = system_prompt if recency_note is None else recency_note
    if system_prompt and late:
        messages.append({"role": "system", "content": late})
    messages.append({"role": "user", "content": user_text})
    return messages


@while_replying
async def stream_reply(
    user_text: str,
    *,
    model: str = _DEFAULT_REPLY_MODEL,
    system_prompt: str | None = None,
    history: list[dict] | None = None,
    recency_note: str | None = None,
    options: dict | None = None,
    answer: Answer | None = None,
) -> AsyncIterator[str]:
    """Stream reply tokens from Ollama using the chat endpoint.

    Yields text chunks as they arrive. Each chunk may be a partial word.
    The caller is responsible for splitting into sentences for TTS.

    Pass `history` as [{"role": "user", "content": "..."}, {"role": "assistant", "content": "..."}]
    to maintain multi-turn conversation context. Bounded to _HISTORY_TURNS pairs, or as Whole says.

    `options` are the model server's own (a limit on the length, for one), and SPOKEN without them. `answer` is filled with how the answer was
    written; without it the meter still keeps that of the newest reply.

    Raises RuntimeError if Ollama is not available. When the person's own limit holds back a model outside their
    machine, the line that says so comes in place of an answer (app/local/usage/meter.py).
    """
    messages = chat_messages(user_text, system_prompt, history, recency_note)
    model, thinks = await usable(model)

    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "keep_alive": _KEEP_ALIVE,
    }
    if thinks:
        payload["think"] = False        # a spoken reply begins at once
    aloud = _Aloud()
    payload["options"] = SPOKEN if options is None else options

    log.info("llm_adapter: request model=%s history_turns=%d prompt_len=%d", model,
             len(history) // 2 if history else 0, len(user_text))
    try:
        with meter.Call(provider="ollama", model=model, own_machine=meter.on_own_machine(_host, model), feature="reply",
                        chars_in=sum(len(m["content"]) for m in messages), answer=answer or Answer(model)) as call:
            await call.permit()
            call.asked(messages)
            outside = None if call.own_machine else "the model's provider"
            async with gate.client(gate.MODEL, to=outside, timeout=_REQUEST_TIMEOUT) if outside else httpx.AsyncClient(timeout=_REQUEST_TIMEOUT) as client:
                async with client.stream("POST", chat_url(), json=payload) as resp:
                    if resp.status_code != 200:
                        call.code = f"status_{resp.status_code}"
                        raise RuntimeError(f"the reply model's server answered {resp.status_code}")
                    async for line in resp.aiter_lines():
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        token = aloud.said(obj.get("message", {}).get("content", ""))
                        if token:
                            call.wrote(token)
                            yield token
                        if obj.get("done"):
                            call.counted(obj.get("prompt_eval_count"), obj.get("eval_count"),
                                         writing_s=_seconds(obj.get("eval_duration")), loading_s=_seconds(obj.get("load_duration")))
                            break
                    else:
                        call.cut_off()
    except meter.LimitReached:
        yield meter.LIMIT_LINE
    except httpx.ConnectError as exc:
        raise RuntimeError("the reply model's server is not reachable") from exc


async def collect_reply(
    user_text: str,
    *,
    model: str = _DEFAULT_MODEL,
    timeout_s: float = 10.0,
    history: list[dict] | None = None,
) -> str:
    """Collect the full reply as a single string. Used for gate check."""
    parts: list[str] = []
    try:
        async with asyncio.timeout(timeout_s):
            async for token in stream_reply(user_text, model=model, history=history):
                parts.append(token)
    except TimeoutError:
        log.warning("llm_adapter: collect_reply timed out after %.1f s", timeout_s)
    return "".join(parts).strip()
