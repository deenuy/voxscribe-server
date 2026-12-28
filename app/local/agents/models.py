"""One call to a role's model: the local model server, no streaming, a time limit, token counts.

Local only (VOX-AGT-002 item 7): an address that is not this machine, and a model name that the local
server would pass on to a hosted one, are refused before anything is sent. Nothing falls back to
another model. The model that answers the person is refused as well: the model server takes one
request at a time for each model, so a run on it would hold up the voice (ADR 0007). Logs carry the model's name, counts and codes, never a prompt or an answer.
"""
from __future__ import annotations

import ipaddress
import logging
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from app.local.config import same_model

log = logging.getLogger("app.local.agents.models")

NOT_LOCAL, NOT_INSTALLED, RESERVED = "not_local", "not_installed", "reserved_for_voice"
UNREACHABLE, TIMED_OUT, BAD_ANSWER = "unreachable", "timed_out", "bad_answer"


class ModelFailed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Completion:
    text: str
    tokens_in: int
    tokens_out: int


class RoleModel(Protocol):
    async def complete(self, model: str, messages: list[dict], *, max_tokens: int, timeout_s: float,
                       form: dict | None = None) -> Completion:
        """`form`: the JSON shape the reply must have; None for plain text. Raises ModelFailed."""


def is_local(host: str, model: str) -> bool:
    name = urlsplit(host if "://" in host else f"http://{host}").hostname or ""
    try:
        here = ipaddress.ip_address(name).is_loopback
    except ValueError:
        here = name == "localhost"
    tag = model.rpartition(":")[2]
    return here and not (tag == "cloud" or tag.endswith("-cloud"))


class LocalModel:
    # A transport of its own for tests; None is httpx's.
    transport: httpx.AsyncBaseTransport | None = None

    def __init__(self, settings) -> None:
        host = settings.ollama_host.strip().rstrip("/")
        self._host = host if "://" in host else f"http://{host}"
        self._context = settings.llm_num_ctx
        self._keep_alive = settings.llm_keep_alive
        self._voice = settings.voice_reply_model

    async def complete(self, model: str, messages: list[dict], *, max_tokens: int, timeout_s: float,
                       form: dict | None = None) -> Completion:
        if not is_local(self._host, model):
            raise ModelFailed(NOT_LOCAL)
        if same_model(model, self._voice):
            raise ModelFailed(RESERVED)
        body = {"model": model, "messages": messages, "stream": False, "think": False,
                "keep_alive": self._keep_alive,
                "options": {"temperature": 0, "num_ctx": self._context, "num_predict": max_tokens}}
        if form is not None:
            body["format"] = form
        try:
            # trust_env off: a proxy named in the environment is not this machine.
            async with httpx.AsyncClient(timeout=timeout_s, transport=self.transport, trust_env=False) as client:
                res = await client.post(f"{self._host}/api/chat", json=body)
            if res.status_code == 404:
                raise ModelFailed(NOT_INSTALLED)
            if res.status_code != 200:
                raise ModelFailed(f"status_{res.status_code}")
            data = res.json()
            return Completion(data["message"]["content"], int(data.get("prompt_eval_count") or 0),
                              int(data.get("eval_count") or 0))
        except httpx.TimeoutException:
            raise ModelFailed(TIMED_OUT) from None
        except httpx.HTTPError:
            raise ModelFailed(UNREACHABLE) from None
        except (ValueError, KeyError, TypeError):
            raise ModelFailed(BAD_ANSWER) from None
