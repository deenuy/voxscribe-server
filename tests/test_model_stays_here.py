"""Meetings, notes, tasks and memory never go to a model outside this computer (privacy rules, rule 4)."""
from __future__ import annotations

import pytest
from voxscribe.knowledge.llm_stream import OllamaStreamingLLM, ProviderUnavailable

from app.local.providers import OllamaStreamingAdapter


@pytest.mark.parametrize(("model", "host"), [("big-model:cloud", "http://localhost:11434"), ("big-model:120b-cloud", "http://localhost:11434"), ("small", "https://models.example.com")])
def test_a_model_elsewhere_gets_nothing(monkeypatch, model, host):
    sent = []
    monkeypatch.setattr(OllamaStreamingLLM, "stream", lambda *a, **k: sent.append(a) or iter(()))
    with pytest.raises(ProviderUnavailable):
        OllamaStreamingAdapter(OllamaStreamingLLM(model=model, host=host)).complete("s", "what was said")
    assert sent == []


def test_the_one_here_answers(monkeypatch, caplog):
    monkeypatch.setattr(OllamaStreamingLLM, "stream", lambda *a, **k: iter(["yes"]))
    assert OllamaStreamingAdapter(OllamaStreamingLLM(model="small:9b")).complete("s", "p") == "yes"
