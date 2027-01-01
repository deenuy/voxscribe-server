"""Provider selection and initialization."""

import logging
import math
import threading
from typing import Literal

from voxscribe.audio_providers import WhisperASRProvider
from voxscribe.knowledge import (
    FakeEmbeddingProvider,
    FakeStreamingLLM,
    OllamaEmbeddingProvider,
    OllamaStreamingLLM,
)
from voxscribe.knowledge.llm_stream import ProviderUnavailable

from app.local.usage import meter

log = logging.getLogger(__name__)


class OllamaStreamingAdapter:
    """Adapter that wraps OllamaStreamingLLM to add complete() method.

    Core functions (summarize_meeting, Enricher) expect .complete() but
    OllamaStreamingLLM only provides .stream(). This adapter joins the stream.
    """

    def __init__(self, streaming_llm: OllamaStreamingLLM):
        self.streaming_llm = streaming_llm

    @property
    def name(self) -> str:
        return self.streaming_llm.name

    def complete(self, system: str, prompt: str, max_tokens: int = 2048) -> str:
        """Call stream() and join all tokens into a complete response."""
        try:
            return "".join(self.stream(system, prompt, max_tokens))
        except Exception as e:
            log.warning("model call failed error=%s", type(e).__name__)      # its text can carry the words that were sent
            raise

    def stream(self, system: str, prompt: str, max_tokens: int = 2048):
        """The words as they are written. Meetings, notes, tasks and memory go through here, so a model that would answer outside this
        computer (another address, or a "-cloud" name that the model server passes on) is refused before anything is sent."""
        if not meter.on_own_machine(getattr(self.streaming_llm, "url", ""), getattr(self.streaming_llm, "model", "")):
            raise ProviderUnavailable("the chosen model does not run on this computer, so nothing was sent to it")
        return self.streaming_llm.stream(system, prompt, max_tokens)


class FakeASRProvider:
    """Fake ASR for testing - uses core's scripted provider.

    Emits realistic cyclic transcript for UI/test validation.
    Tracks call count to return different script entries each time.
    """

    def __init__(self):
        # Build a realistic demo script with a mix of normal and question-like sentences
        self.script = [
            "The market analysis shows strong growth potential.",
            "We should consider the competitive landscape.",
            "What are our key differentiators?",
            "The timeline looks feasible for Q1.",
            "Customer feedback has been positive so far.",
            "How do we scale to handle demand?",
        ]
        self.name = "fake:deterministic"
        self.call_count = 0

    def transcribe(self, samples, sample_rate, session_id, initial_prompt=None):
        """Transcribe audio using scripted fake responses.

        Each call returns the next entry in the script, cycling through.
        This ensures repeated calls on the same audio buffer return different segments.
        """
        # Get the next script entry (cycling through the list)
        script_idx = self.call_count % len(self.script)
        text = self.script[script_idx]
        self.call_count += 1

        # Create a single TranscriptChunk for this call
        from voxscribe.models import TranscriptChunk

        # Use call count in the chunk ID to ensure uniqueness
        chunk_id = f"{session_id}-c{self.call_count}"

        # Estimate duration: 300ms per word
        duration = max(100, len(text.split()) * 300)
        start_ms = (self.call_count - 1) * (duration + 500)  # Add gap between chunks
        end_ms = start_ms + duration

        return [
            TranscriptChunk(
                chunk_id=chunk_id,
                session_id=session_id,
                text=text,
                t_start_ms=start_ms,
                t_end_ms=end_ms,
                confidence=0.95,
                gap_ms_before=0 if self.call_count == 1 else 500,
            )
        ]

    async def health(self) -> bool:
        return True


class LocalASRProvider:
    """Local ASR using faster-whisper.

    Lazy-loads the model and runs transcription off the event loop
    to avoid blocking the async handler.
    """

    def __init__(self, model_name: str = "small.en", device: str = "cpu", compute_type: str = "int8", *, short_window: bool = False):
        try:
            import faster_whisper  # noqa: F401
            self.model_name = model_name
            self.device = device
            self.compute_type = compute_type
            self.short_window = short_window    # for a conversation, where every decode is waited for (_ProbedModel)
            self.name = f"faster-whisper:{model_name}"
            self._provider = None
        except ImportError as e:
            raise RuntimeError("faster-whisper not installed. Install with: uv sync") from e

    def _load_provider(self):
        """Lazy-load WhisperASRProvider (which loads the model)."""
        if self._provider is None:
            self._provider = _NoSpeechWhisperProvider(
                model_size=self.model_name,
                device=self.device,
                compute_type=self.compute_type,
                short_window=self.short_window,
            )
            log.info(f"Loaded {self.name} model")
        return self._provider

    @property
    def loaded(self) -> bool:
        """Whether the model is in memory: it is read from disk with the first recording, not with the engine."""
        return self._provider is not None and self._provider._model is not None

    # Load thresholds for the beam-size profile (load-aware ASR, completion plan Phase 1).
    # beam_size=1 at load > 3: faster decode under CPU pressure, slightly lower WER.
    # beam_size=5 otherwise: accuracy-tuned default per WhisperASRProvider docs.
    _BEAM_LOAD_HIGH = 3.0
    _BEAM_SIZE_HIGH = 1
    _BEAM_SIZE_NORMAL = 5

    def transcribe(self, samples, sample_rate, session_id, initial_prompt=None):
        """Transcribe using faster-whisper with load-aware beam size.

        This is called from the event loop via asyncio.to_thread.
        """
        import os as _os
        provider = self._load_provider()
        load = _os.getloadavg()[0]
        target_beam = self._BEAM_SIZE_HIGH if load > self._BEAM_LOAD_HIGH else self._BEAM_SIZE_NORMAL
        if provider.beam_size != target_beam:
            log.info("load-aware ASR: beam_size %d→%d (load=%.1f)", provider.beam_size, target_beam, load)
            provider.beam_size = target_beam
        return provider.transcribe(samples, sample_rate, session_id, initial_prompt)

    def touch(self) -> None:
        """Load the model and run one short decode on it, so its weights are in memory.

        The normal path filters silence out before the model runs, so it cannot be used for
        this: the decode here goes to the model directly, on a second of faint noise, and its
        output is thrown away. Called before the first wake and while the device waits armed.
        """
        import numpy as np

        model = self._load_provider()._load()
        audio = (np.random.default_rng(0).standard_normal(16000) * 1e-3).astype(np.float32)
        segments, _info = model.transcribe(audio, beam_size=1, language="en", vad_filter=False,
                                           condition_on_previous_text=False)
        for _ in segments:      # a generator: the decode runs only when it is read
            pass

    def measure_no_speech(self, fn):
        """Run fn on this thread and return (its result, Whisper's no_speech_prob for it).

        The probability is the lowest over the segments the decodes inside fn produced (any
        segment Whisper is sure is speech makes the call speech), or None when they produced
        none. Used by the voice host's speech guard on the turn's final decode.
        """
        return self._load_provider().measure_no_speech(fn)

    @property
    def sure(self) -> float | None:
        return getattr(self._provider, "sure", None)

    async def health(self) -> bool:
        return True


class _NoSpeechProbe(threading.local):
    """Per-thread record of no_speech_prob, active only inside measure_no_speech."""

    active = False
    value: float | None = None
    weight = weighed = 0.0          # of the decodes: their length, and how likely each word was, by length


class _NoSpeechWhisperProvider(WhisperASRProvider):
    """WhisperASRProvider that can report faster-whisper's no_speech_prob.

    Core maps Whisper segments to TranscriptChunks and drops no_speech_prob; this wraps the
    loaded model so the segments it yields are observed on their way to core's mapping.
    """

    def __init__(self, *, short_window: bool = False, **kw) -> None:
        super().__init__(**kw)
        self._probe = _NoSpeechProbe()
        self.sure: float | None = None      # how likely the model held each word that it wrote down last, on average, from 0 to 1
        self._short_window = short_window

    def _load(self):
        model = super()._load()
        if not isinstance(model, _ProbedModel):
            model = self._model = _ProbedModel(model, self._probe, short_window=self._short_window)
        return model

    def measure_no_speech(self, fn):
        probe = self._probe
        probe.active, probe.value, probe.weight, probe.weighed = True, None, 0.0, 0.0
        try:
            return fn(), probe.value
        finally:
            if probe.weight:
                self.sure = round(math.exp(min(0.0, probe.weighed / probe.weight)), 3)
            probe.active, probe.value = False, None


# A short window: Whisper reads 30 seconds however little was said, and that is most of a decode. It reads what was said and
# SHORT_MARGIN_S of quiet instead. Measured 2026-12-31 on 24 made-up sentences: 344 ms in place of 812 at the median, 2.3 percent of the
# words wrong against 2.0. Now and then such a decode goes round in circles, so it is held to TOKENS_PER_S, tried once, and any that looks
# wrong is done again with the whole window.
SHORT_MOST_S = 18.0
SHORT_MARGIN_S = 8.0
TOKENS_PER_S, TOKENS_LEAST = 10, 16
FRAMES_PER_S = 100
WORST_COMPRESSION, WORST_LOGPROB = 2.4, -1.0       # Whisper's own limits for a decode to be tried again
SAID_TWICE = 5                                     # words in a row: nobody says them twice in one breath, and a decode that goes round does


def _goes_round(text: str) -> bool:
    words = "".join(c if c.isalnum() or c in "' " else " " for c in text.lower()).split()
    runs = [tuple(words[i:i + SAID_TWICE]) for i in range(len(words) - SAID_TWICE + 1)]
    return len(set(runs)) < len(runs)


class _ProbedModel:
    """Proxy over a faster-whisper WhisperModel that records no_speech_prob while active."""

    def __init__(self, model, probe: _NoSpeechProbe, *, short_window: bool = False) -> None:
        self._inner = model
        self._probe = probe
        self._short = threading.local() if short_window else None
        if short_window:
            whole = model.encode

            def encode(features):
                return whole(_trimmed(features) if getattr(self._short, "on", False) else features)
            model.encode = encode

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def _briefly(self, audio, kw):
        """(segments, info) of a decode with a short window, or None when it cannot be trusted."""
        most = TOKENS_LEAST + int(TOKENS_PER_S * len(audio) / 16_000)
        self._short.on = True
        try:
            found, info = self._inner.transcribe(audio, **kw | {"temperature": 0.0, "max_new_tokens": most, "condition_on_previous_text": False})
            segments = list(found)
        finally:
            self._short.on = False
        if _goes_round(" ".join(s.text for s in segments)) or any(len(s.tokens) >= most or s.compression_ratio > WORST_COMPRESSION or s.avg_logprob < WORST_LOGPROB for s in segments):
            log.info("asr: a short decode was done again with the whole window")
            return None
        return segments, info

    def transcribe(self, audio, **kw):
        brief = self._briefly(audio, kw) if self._short is not None and len(audio) <= SHORT_MOST_S * 16_000 else None
        segments, info = brief or self._inner.transcribe(audio, **kw)
        if not self._probe.active:
            return segments, info
        return self._observe(segments), info

    def _observe(self, segments):
        probe = self._probe
        for seg in segments:
            p = getattr(seg, "no_speech_prob", None)
            if p is not None and (probe.value is None or p < probe.value):
                probe.value = float(p)
            if (likely := getattr(seg, "avg_logprob", None)) is not None and (length := max(0.0, seg.end - seg.start)):
                probe.weight, probe.weighed = probe.weight + length, probe.weighed + length * float(likely)
            yield seg


def _trimmed(features):
    """The features up to where the sound ends, and the margin."""
    import numpy as np

    used = np.flatnonzero(np.abs(features).sum(axis=0))
    end = (int(used[-1]) + 1 if used.size else 0) + int(SHORT_MARGIN_S * FRAMES_PER_S)
    return np.ascontiguousarray(features[:, :min(features.shape[1], -(-end // 100) * 100)])


def select_providers(
    providers_mode: Literal["fake", "local"] = "local",
    settings=None,
) -> dict:
    """Select and initialize providers based on mode."""

    if providers_mode == "fake":
        return {
            "asr": FakeASRProvider(),
            "llm": FakeStreamingLLM(),
            "live_llm": FakeStreamingLLM(),
            # The database column is 768 wide; a fake that was 384 wide made every ingestion in fake mode fail.
            "embedding": FakeEmbeddingProvider(dim=768),
            "llm_provider": FakeStreamingLLM(),
            "embedding_provider": FakeEmbeddingProvider(dim=768),
        }
    else:
        # local mode - use models from settings
        if settings is None:
            from app.local.config import Config
            settings = Config.from_env()

        # Create streaming LLM instances
        llm_streaming = OllamaStreamingLLM(model=settings.llm_model)
        live_llm_streaming = OllamaStreamingLLM(model=settings.live_model)

        return {
            "asr": LocalASRProvider(model_name=settings.asr_model),
            # main model: enrichment, summaries, Ask. live model: live assist and voice.
            # Wrap streaming LLMs with adapter to support .complete() method
            "llm": OllamaStreamingAdapter(llm_streaming),
            "live_llm": OllamaStreamingAdapter(live_llm_streaming),
            "embedding": OllamaEmbeddingProvider(model=settings.embed_model),
            "llm_provider": OllamaStreamingAdapter(llm_streaming),
            "embedding_provider": OllamaEmbeddingProvider(model=settings.embed_model),
        }
