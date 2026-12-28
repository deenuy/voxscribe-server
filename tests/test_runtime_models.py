"""One row for each model the engine uses: a name that reads well, its roles together, and only facts its server gave."""
from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from app.local import machine
from app.local import runtime_status as rt
from app.local.config import Config
from app.local.providers import LocalASRProvider
from app.local.runtime_models import readable, rows

LOCAL = Config(providers="local", llm_model="gemma4:12b", live_model="gemma4:12b")
GB = 1024**3
TAGS = [
    {"name": "llama3.2:latest", "size": 2 * GB, "details": {"parameter_size": "3.2B", "quantization_level": "Q4_K_M", "context_length": 131072}},
    {"name": "gemma4:12b", "size": 7 * GB, "details": {"parameter_size": "", "quantization_level": ""}},
    {"name": "nomic-embed-text:latest", "size": 274_302_450, "details": {"parameter_size": "137M", "quantization_level": "F16", "context_length": 2048}},
]
IN_MEMORY = {"name": "llama3.2:latest", "size": 4 * GB, "context_length": 4096, "details": {"parameter_size": "3.2B", "quantization_level": "Q4_K_M"}}


def found(probe=None, *, settings=LOCAL, loaded=False, usable=True, **more):
    speech = SimpleNamespace(loaded=loaded, compute_type="int8")
    return {m.roles[0]: m for m in rows(settings=settings, probe=probe, speech=speech, speech_usable=usable, **more)}


def probe(loaded=(), installed=TAGS):
    return {"loaded": list(loaded), "installed": list(installed)}


@pytest.mark.parametrize("identifier, name", [
    ("gemma4:12b", "Gemma 4 · 12B"), ("llama3.2:latest", "Llama 3.2"), ("llama3.2", "Llama 3.2"),
    ("nomic-embed-text:latest", "Nomic Embed Text"), ("gemma4:e4b", "Gemma 4 · E4B"), ("qwen3:1.7b", "Qwen 3 · 1.7B"),
    ("hf.co/someone/Llama-3.2-3B-Instruct-GGUF:Q4_K_M", "Llama 3.2 3B Instruct"),
    ("registry.example.com/library/thing:14b-instruct-q4_K_M", "Thing · 14B Instruct"),
    ("gpt-oss:20b", "GPT Oss · 20B"), ("something-nobody-knows", "Something Nobody Knows"),
    ("Zed", "Zed"), (":", ":"), ("q4", "q4"),
])
def test_a_name_is_made_by_rule_and_an_unknown_one_reads_well(identifier, name):
    assert readable(identifier) == name


@pytest.mark.parametrize("model, name", [
    ("small.en", "Whisper Small.en"), ("large-v3", "Whisper Large V3"), ("Systran/faster-whisper-small.en", "Whisper Small.en")])
def test_the_speech_model_is_named_by_its_size(model, name):
    assert found(probe(), settings=dataclasses.replace(LOCAL, asr_model=model))["transcription"].name == name


def test_a_model_with_two_roles_is_one_row_and_the_order_is_fixed():
    made = found(probe())
    assert [m.roles for m in made.values()] == [["reply"], ["transcription"], ["main", "live-assist"], ["embedding"]]
    assert made["main"].name == "Gemma 4 · 12B"
    apart = found(probe(), settings=dataclasses.replace(LOCAL, live_model="gemma4:e4b"))
    assert len(apart) == 5 and apart["live-assist"].state == "unavailable"


def test_two_spellings_of_one_model_are_one_row():
    settings = dataclasses.replace(LOCAL, llm_model="thing", live_model="thing:latest")
    for answer in (probe(), None, probe(installed=[*TAGS, {"name": "thing:latest"}])):
        assert found(answer, settings=settings)["main"].roles == ["main", "live-assist"]


def test_memory_is_what_is_in_use_and_never_the_size_of_the_file():
    made = found(probe([IN_MEMORY]))
    reply, main = made["reply"], made["main"]
    assert (reply.state, reply.memoryBytes, reply.fileBytes, reply.contextTokens, reply.contextMostTokens) == ("loaded", 4 * GB, 2 * GB, 4096, 131072)
    assert (main.state, main.memoryBytes, main.fileBytes, main.contextTokens) == ("on_demand", None, 7 * GB, None)
    assert (main.parameters, main.quantization) == (None, None)             # said empty: not known, not made up


def test_the_speech_model_is_loaded_only_when_it_is_in_memory():
    assert found(probe())["transcription"].state == "on_demand"
    held = found(probe(), loaded=True)["transcription"]
    assert (held.state, held.quantization, held.memoryBytes) == ("loaded", "int8", None)
    wrong = found(probe(), usable=False)["transcription"]
    assert (wrong.state, wrong.reasonCode) == ("error", "speech_missing")


def test_the_speech_provider_knows_whether_its_model_is_in_memory():
    pytest.importorskip("faster_whisper")
    speech = LocalASRProvider()
    assert speech.loaded is False
    speech._load_provider()
    assert speech.loaded is False                                           # made, and not read from disk yet
    speech._provider._model = object()
    assert speech.loaded is True


def test_a_model_that_somebody_waits_for_is_loading_until_it_is_in_memory():
    assert found(probe(), waited_for={"llama3.2"})["reply"].state == "loading"
    assert found(probe([IN_MEMORY]), waited_for={"llama3.2"})["reply"].state == "loaded"
    assert found(probe(), waited_for={"another"})["reply"].state == "on_demand"


def test_what_is_missing_or_down_has_its_reason():
    missing = found(probe(installed=TAGS[1:]))["reply"]
    assert (missing.state, missing.reasonCode, missing.id) == ("unavailable", "not_installed", "llama3.2:latest")
    down = found(None)
    assert {(m.state, m.reasonCode) for r, m in down.items() if r != "transcription"} == {("error", "runtime_down")}
    assert down["transcription"].state == "on_demand"                       # it does not use the model server
    assert found(None, starting=True)["reply"].state == "loading"


@pytest.mark.parametrize("name, kind", [
    ("Mac mini", "mac-mini"), ("MacBook Pro", "macbook"), ("MacBook Air", "macbook"), ("iMac", "imac"), ("Mac Studio", "mac-studio"),
    ("Mac Pro", "mac-pro"), (machine.UNKNOWN, "computer"), ("Something new", "computer")])
def test_the_picture_fits_the_machine(name, kind):
    assert machine.kind(name) == kind


async def test_the_page_asks_the_model_server_and_loads_nothing(client, monkeypatch):
    app = client._transport.app
    app.state.settings = dataclasses.replace(LOCAL, database_url=app.state.settings.database_url)
    asked = []

    async def answer(host):
        asked.append(host)
        return probe([IN_MEMORY])

    monkeypatch.setattr(rt, "probe_runtime", answer)
    monkeypatch.setattr(machine, "_name", "Mac mini")
    body = (await client.get("/v1/runtime")).json()
    assert [(m["name"], m["state"]) for m in body["models"]] == [
        ("Llama 3.2", "loaded"), ("Whisper Small.en", "on_demand"), ("Gemma 4 · 12B", "on_demand"), ("Nomic Embed Text", "on_demand")]
    assert body["loaded"] == 1 and len(asked) == 1 and body["runtime"] == {"name": "ollama", "reachable": True}

    async def down(_host):
        return None

    monkeypatch.setattr(rt, "probe_runtime", down)
    body = (await client.get("/v1/runtime")).json()
    assert body["runtime"]["reachable"] is False and body["loaded"] == 0
