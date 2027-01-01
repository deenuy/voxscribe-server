"""Nothing leaves this machine past the gate (app/local/egress/gate.py).

The code of the engine is read for everything that can open a connection: an HTTP client, a socket, a library that talks to somebody, a
process that is started. Each file that has one stands below with the reason why nothing leaves there, or why it is the gate itself. A new one
fails here, and so does one more in a file that has some: the number is how often they stand there. Then: lead it through gate.client() or
gate.going_out(). Only what talks to this machine, or to the owner's own engine, is added to the list.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"

# What opens a connection, by the name it is called with.
OPENS = frozenset({"AsyncClient", "AsyncHTTPTransport", "HTTPTransport", "urlopen", "urlretrieve", "build_opener", "create_connection", "open_connection", "HTTPConnection",
                   "HTTPSConnection", "ClientSession", "streamable_http_client", "sse_client", "websocket_client", "open_hosted", "create_datagram_endpoint",
                   "WhisperModel", "WhisperASRProvider"})
VERBS = frozenset({"get", "post", "put", "patch", "delete", "head", "options", "request", "stream", "Client"})       # httpx.get(...)
STARTS = frozenset({"create_subprocess_exec", "create_subprocess_shell", "Popen", "system", "execv", "posix_spawn"})
# Modules whose use is a way out by itself.
TALKS = frozenset({"requests", "aiohttp", "urllib3", "http.client", "urllib.request", "socket", "websockets", "websocket", "smtplib", "ftplib", "poplib", "imaplib", "telnetlib",
                   "xmlrpc.client", "webbrowser", "paramiko", "grpc", "boto3", "openai", "anthropic", "ollama", "google.genai", "googleapiclient", "langfuse", "huggingface_hub",
                   "youtube_transcript_api", "yt_dlp", "sentry_sdk", "posthog", "subprocess"})

HERE = {
    # the gate, and what goes through it by another name
    "local/egress/gate.py": (3, "the gate"),
    "local/connectors/client.py": (6, "a server on the internet is asked through the gate (ServiceLink._out); the others are processes and services of this machine"),
    "local/connectors/added.py": (2, "opens the former; names are looked up to see whether an address is allowed"),
    "local/tools/google_maps.py": (1, "opens the former"),
    "local/youtube_import.py": (1, "the library that fetches captions runs inside gate.going_out"),
    "local/url_fetcher.py": (1, "names are looked up to refuse addresses of this home"),
    "local/llm_adapter.py": (2, "the reply model on this machine; one that is elsewhere is asked through the gate"),
    # a process of its own, without the database: what it is told is written down in connectors/executor.py before it is told
    "local/tools/weather.py": (1, "runs in the weather server"),
    # the model server and the services beside the engine
    "local/model_service.py": (2, "the model server of this machine"),
    "local/routers/models.py": (1, "the model server of this machine; what it fetches goes through the gate"),
    "local/routers/data.py": (1, "the model server of this machine"),
    "local/runtime_status.py": (2, "the model server of this machine, which is also started here"),
    "local/ask/models.py": (2, "the model server of this machine: another one is refused (is_local)"),
    "local/agents/models.py": (1, "the model server of this machine: another one is refused (is_local)"),
    "local/tools/web_search.py": (1, "asks whether the search service beside the engine is there, without a word; a search goes through the gate"),
    # programs of this machine
    "local/machine.py": (1, "asks macOS for the name of the chip"),
    "local/connector_secrets_keychain.py": (1, "the keychain of macOS"),
    "local/tool_pages/apple.py": (1, "opens the helper's window or the settings of macOS"),
    "local/tts_engine.py": (1, "turns sound into a file"),
    "local/voice/audition.py": (1, "plays a sound"),
    "local/voice/adapters/audio_portaudio.py": (1, "plays a sound"),
    "local/health/look.py": (3, "whether the router and the internet answer: a connection is opened and closed, and told nothing. Programs of macOS say how busy the computer is"),
    # the recognizer. Its model is fetched once, when it is installed: the name of the model, and no word of anybody
    "local/providers.py": (1, "the recognizer"),
    "local/voice/fidelity.py": (1, "the recognizer"),
    "local/voice/adapters/wake_confirm.py": (1, "the recognizer"),
    # the voice client, which talks to the owner's own engine and to nobody else
    "local/voice_client/link.py": (1, "the engine"),
}


def ways_out(source: str) -> list[str]:
    """Everything in this source that can open a connection or start a program, wherever it stands and whatever it was renamed to."""
    tree = ast.parse(source)
    found, httpx_names, types = [], {"httpx", "httpx2"}, _types(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                found += [t for t in TALKS if a.name == t or a.name.startswith(f"{t}.")]
                if a.name in ("httpx", "httpx2") and a.asname:
                    httpx_names.add(a.asname)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            named = {node.module, *(f"{node.module}.{a.name}" for a in node.names)}
            found += [t for t in TALKS if any(n == t or n.startswith(f"{t}.") for n in named)]
            found += [a.name for a in node.names if a.name in OPENS | STARTS or node.module in ("httpx", "httpx2") and a.name in VERBS]
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and id(node) not in types:
            if node.attr in OPENS or node.attr in STARTS and node.attr != "system":
                found.append(node.attr)
            elif isinstance(node.value, ast.Name) and (node.value.id in httpx_names and node.attr in VERBS or node.value.id == "os" and node.attr == "system"):
                found.append(f"{node.value.id}.{node.attr}")
    return found


def _types(tree: ast.AST) -> set[int]:
    """The parts that only name a type: `client: httpx.AsyncClient` opens nothing."""
    named = [n for x in ast.walk(tree) for n in (getattr(x, "annotation", None), getattr(x, "returns", None)) if n is not None]
    return {id(part) for n in named for part in ast.walk(n)}


def test_every_file_that_can_reach_somebody_is_known():
    found = {p.relative_to(APP).as_posix(): sorted(ways) for p in APP.rglob("*.py") if (ways := ways_out(p.read_text(encoding="utf-8")))}
    new = {name: ways for name, ways in found.items() if len(ways) > HERE.get(name, (0, ""))[0]}
    assert new == {}, "these can reach somebody past the gate: use gate.client() or gate.going_out() (app/local/egress/gate.py)"
    less = {name: len(found.get(name, ())) for name, (number, _) in HERE.items() if len(found.get(name, ())) < number}
    assert less == {}, "fewer than the list says: lower the number, or take the file out of the list"


@pytest.mark.parametrize("source", [
    "import httpx\nhttpx.get('https://a.test')",
    "import httpx as h\nh.Client()",
    "from httpx import AsyncClient",
    "def f():\n    import httpx\n    return httpx.AsyncClient()",
    "import requests",
    "from urllib.request import urlopen",
    "import urllib.request as r",
    "from app.local.connectors.client import open_hosted",
    "import asyncio\nasyncio.open_connection('a.test', 80)",
    "import asyncio\nasyncio.create_subprocess_exec('curl')",
    "import os\nos.system('curl a.test')",
    "import langfuse",
])
def test_a_way_out_is_seen_however_it_is_written(source):
    assert ways_out(source)


@pytest.mark.parametrize("source", [
    "from app.local.egress import gate\ngate.client(gate.PAGE)",
    "import httpx\ntry:\n    pass\nexcept httpx.HTTPError:\n    pass",
    "{}.get('a')",
    "import httpx\nasync def f(client: httpx.AsyncClient) -> httpx.AsyncClient:\n    return client",
])
def test_what_goes_through_the_gate_is_no_way_past_it(source):
    assert not ways_out(source)


def test_the_engine_and_the_worker_open_the_book():
    """A process that reaches others and does not say gate.use() would keep no record. The voice client reaches only the engine."""
    for name in ("local/app.py", "local/worker.py"):
        assert "gate.use(" in (APP / name).read_text(encoding="utf-8"), name
