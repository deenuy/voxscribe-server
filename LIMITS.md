# LIMITS.md

Recorded limits per VOICE-AUTOPILOT.md section 4: bars that cannot be met
in the current build, with the measured number and the reason.

## TTS engine: Kokoro MLX incompatible with Python 3.13

**Check blocked:** V1 TTS quality (naturalness of voice)
**Bar:** natural multi-voice TTS matching Kokoro MLX quality
**Current:** macOS `say` (Samantha voice) stub in tts_engine.py
**Number:** say latency ~300-400 ms per sentence on MacBook M3; Kokoro would be ~380 ms
**Reason:** Kokoro MLX requires Python 3.10-3.12 (blis build failure on 3.13).
  Server runs Python 3.13.2. Piper fallback is GPL-3.0 (commercial risk).
**Options:**
  (a) Pin server to Python 3.12 -- requires pyproject.toml change + uv recreate
  (b) Kokoro in a separate uv venv, called via subprocess
  (c) Accept Piper GPL-3.0 for P1 only
**Decision:** NEEDS OWNER. Use `say` stub in P1 rounds.
**Round added:** R6

## Streaming TTS: first clause not yet streaming

**Check blocked:** V1-P01 (first audio before LLM finishes generating)
**Bar:** first audio starts before LLM generation completes
**Current:** full reply collected before TTS synthesis begins (see reply_chain.py LIMITS comment)
**Number:** end-to-end latency ~1.2-2.0 s depending on reply length (macOS say includes synthesis time)
**Reason:** macOS `say` synthesizes the whole text at once; streaming requires sentence-boundary
  detection and pipelining synthesis with generation.
**Resolution path:** implement sentence-boundary splitter in reply_chain.py; synthesize first
  sentence while LLM streams the rest. Blocked on Kokoro/Piper decision.
**Round added:** R6

## Playback reference not wired to AudioEngine

**Check blocked:** V3 (echo cancellation for barge-in)
**Bar:** AudioEngine playback_ref ring populated with TTS audio
**Current:** tts_engine.py uses AudioEngine.play() which does populate the ref ring,
  but the wake loop uses its own sd.InputStream (not AudioEngine's capture). So the
  echo guard cannot correlate playback reference with capture frames.
**Resolution path:** migrate wake loop capture to AudioEngine.subscribe() in R7 barge-in round.
**Round added:** R6

## Caramel voice: the speed setting has no effect

**Check blocked:** VOX-SPK-007 item 4 (voice and speed from the stored settings)
**Bar:** the stored speaking speed applies to every voice
**Current:** with `VOXSCRIBE_VOICE_PROVIDER=caramel` the stored speed is ignored; the Caramel-2
  streaming call has one pace. The person is not yet told that the setting does nothing.
**Reason:** the upstream streaming call takes no speed. Kokoro still honours the setting.
**Resolution path:** report the voice's single pace in the voice list and settings, so the speed
  control is not offered for it.
**Round added:** Caramel-2 voice provider (Unreleased)

## Caramel voice: lines and fixed phrases are still spoken by Kokoro

**Check blocked:** one voice per session
**Bar:** every line in a session is in the selected voice
**Current:** with Caramel selected, replies are spoken by Caramel, but thinking lines, farewells,
  cues and other fixed phrases are still rendered by Kokoro, so two voices can be heard in one
  session.
**Reason:** those lines come from a phrase cache rendered with Kokoro; it is not yet keyed by
  provider.
**Resolution path:** render the fixed lines in the selected voice, into a cache keyed by provider.
**Round added:** Caramel-2 voice provider (Unreleased)

## Caramel voice: figures are not written out as words before synthesis

**Check blocked:** correct reading of numbers, prices and dates
**Bar:** every figure is read as the words it stands for
**Current:** text reaches the Caramel voice with figures, prices and dates as written. How the
  model reads them has not been checked, so this voice is not to be used where a wrong number
  matters (medication, money, appointments).
**Reason:** no text normalisation step runs before synthesis yet.
**Resolution path:** write figures, prices and dates out as words before the clause is handed to
  the voice, and check the readings against a reference list.
**Round added:** Caramel-2 voice provider (Unreleased)

## Caramel voice: the flow step count is not a setting

**Check blocked:** VOX-SPK-002 item 11 (flow step count kept as a setting)
**Bar:** the step count is a setting, at the value upstream streams with
**Current:** the step count is the one upstream's streaming call uses, fixed inside that call.
**Reason:** the upstream code is kept unchanged and its streaming call takes no step count.
**Resolution path:** expose the step count when core's Caramel package offers it on the streaming
  path.
**Round added:** Caramel-2 voice provider (Unreleased)
