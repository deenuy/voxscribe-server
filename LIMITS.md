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

## Caramel voice: some numbers and times are not said as given

**Check blocked:** VOX-SPK-009 item 5 (a voice in use changes or drops no number, date, time or
  dose word on the fidelity battery)
**Bar:** no clause of the battery comes back with a number, date, time or dose word changed,
  dropped or added
**Current:** measured 2026-12-25 with `python -m app.local.voice.fidelity`, 120 clauses, numbers
  written out as words before synthesis. Caramel-2: 5 clauses critical, each in both hearings of
  the recognizer (a digit dropped from a phone number, "nineteen minutes" heard as "ninety
  minutes", "nineteen ninety-nine" without its "nineteen", "three forty-five" heard as "three four
  to five", "ten fifteen" with the "ten" said twice). Kokoro on the same clauses: 1 clause flagged,
  where the recognizer wrote "3.2" as Roman numerals in the first hearing and as "3.2" in the
  second. Given the text as written, without the step, 86 Caramel clauses and 39 Kokoro clauses
  were critical.
**Reason:** writing numbers out removes most misreadings for both voices; what is left for Caramel
  comes from the voice model. The check cannot tell a voice's error from the recognizer's, and no
  person has listened to the flagged clips yet.
**Resolution path:** a person listens to the flagged clips. Until this bar is met the Caramel voice
  is not to be used where a wrong number matters (medication, money, appointments), and a new
  weights revision is run through the check before it is used.
**Round added:** spoken fidelity (Unreleased)

## Caramel voice: words are added that are not in the text

**Check blocked:** VOX-SPK-009 item 7 (in senior care and classroom, the audio adds no word or
  sound that is not in the approved text)
**Bar:** no clause comes back with an added word
**Current:** measured 2026-12-25 on the same 120 clauses: 17 Caramel clauses came back with one or
  more added words, most of them at the start of the clause ("Uh, sure." for "Sure."). Kokoro: 1.
**Reason:** the voice model produces openers and hesitations of its own; nothing in its input
  controls them.
**Resolution path:** none in this engine. It is one of the conditions on which senior care and
  classroom may use this voice.
**Round added:** spoken fidelity (Unreleased)

## Fidelity check: forms the spoken-form step does not cover

**Check blocked:** VOX-SPK-009 item 1 (numbers, currency, percentages, dates, times and phone
  numbers written out as words)
**Bar:** every such form is written out as a person would say it
**Current:** covered forms are listed with voxscribe-core's `spoken_form`. Not covered, and read
  part by part instead: a date with a two digit year, an international phone number, a decimal
  comma, a time with seconds, a power ("10²" is given as "ten two"). Abbreviations without a number
  ("Dr.", "Thurs.") are left as written. Every digit is still written out as a word; none reaches
  a voice.
**Reason:** these forms are ambiguous or rare in replies; guessing would risk changing a value.
**Resolution path:** add a form when it is seen in real replies, with its test rows.
**Round added:** spoken fidelity (Unreleased)

## Caramel voice: a clause Caramel cannot produce is not said

**Check blocked:** VOX-SPK-008 item 3 (the assistant is never silent because a voice is)
**Bar:** a clause the selected voice fails on is still spoken
**Current:** with the Caramel voice, a reply clause that fails, stalls before its first audio or
  runs past its time limit is tried once more on Caramel. If that also fails the clause is not
  said; its text is still shown. A fixed line Caramel cannot render in time is not said either.
  Kokoro speaks only when Caramel cannot load at all.
**Reason:** owner decision of 2026-12-26: once Caramel is the voice, no other voice is heard in
  the conversation. Handing a failed clause to Kokoro was the second voice people heard.
**Resolution path:** keep the voice in memory so the failure is rare (done), then decide whether
  an unsaid clause should be marked by a sound or on screen.
**Round added:** CA07 one voice (Unreleased)

## Caramel voice: the flow step count is not a setting

**Check blocked:** VOX-SPK-002 item 11 (flow step count kept as a setting)
**Bar:** the step count is a setting, at the value upstream streams with
**Current:** the step count is the one upstream's streaming call uses, fixed inside that call.
**Reason:** the upstream code is kept unchanged and its streaming call takes no step count.
**Resolution path:** expose the step count when core's Caramel package offers it on the streaming
  path.
**Round added:** Caramel-2 voice provider (Unreleased)

## Background runs: what they do not do yet

**Bar:** VOX-AGT in voxscribe-core `docs/PRD/`
**Current:**
  - A change that waits is announced in the open conversation of this machine without its words; the person asks
    for them ("what's waiting for me?") and then answers. It is not read out unasked, because the host does not
    say whether a line it said on its own was heard to its end (VOX-AGT-006 item 2).
  - In a turn, a confirmed reminder is bound to the turn that said yes and not to a digest of its arguments
    (VOX-TLS-004 item 10). A run's calls are bound to the digest.
  - A result that is ready while a conversation is open but silent is said after the next turn, not before it
    (VOX-AGT-010 item 2): the host says a waiting line only when a turn ends.
  - A spoken result that names a change ("Reminder set.") is said as "What you asked for is done. The details are
    in the app.", because the host's own gate check has no receipt of a run.
  - One change per run, and no revision by the reviewer (VOX-AGT-007 item 3). No schedules (VOX-AGT-012).
  - A finished run takes no follow-up: "and the one before that?" is a new request with no memory of the last. Only
    a correction to a change that was read out carries the first request with it.
  - A role that lacks a detail cannot ask the person for it. It answers with what it has, or says it could not finish.
  - Text a run read cannot add a tool or cause a change, but a model that may choose tools could still let it
    influence the words of a further read with a tool the request already permits. The evaluation gate
    measures that (VOX-OBS-007); until it has a pass, no model chooses a tool.
  - The token limit has a default (60000), so it is never missing and no engine stops for the lack of it
    (VOX-AGT-004 item 1).

## What a voice client elsewhere played is not known to the engine

**Bar:** after an interruption the conversation holds only the clauses that were heard (VOX-RPL-006,
  requirement 2)
**Current:** for a client that speaks away from this machine (`POST /v1/voice/turns`), the conversation
  and the stored reply hold every sentence that was sent to it before it stopped the reply. A sentence
  it received and did not play is kept as if it had been heard.
**Reason:** the request carries the words heard, a session and a turn, and nothing about playback. The
  end of a reply in the room, which the read-back window and the idle limit need, is estimated from the
  reply's length.
**Resolution path:** the client reports how many sentences it played with its next turn.
**Item:** PL82

## Shared memory: a background run writes nothing into it

**Check blocked:** none. VOX-AGT-013 lets a run remember; it does not ask that one does
**Current:** `write_from_run()` (app/local/memory_store/service.py) is built and tested, and no run calls it.
  Agents read what the person asked to have remembered. Nothing is learned from what they do, so the
  nightly consolidation finds no episodes to draw facts from.
**Reason:** no role says which part of its work is worth keeping, and keeping all of it would fill the
  Memory screen: most runs read the library, which is never stored, or mail and calendars, which are
  untrusted until the person confirms each item.
**Resolution path:** a role proposes one thing to keep at the end of a run, with an evaluation that shows
  the proposals are worth the person's time.
**Round added:** shared memory (Unreleased)

## Promises in free speech: some are missed, and a few are noted wrongly

**Check blocked:** VOX-AGT-015 item 12 (no commitment the person did not make; 90 percent of the others recorded)
**Bar:** 0 false, at least 90 percent recorded, on sentences the rules were not corrected on
**Current:** the last set of 30 invented sentences, scored once: 14 of 15 recorded, 1 of 15 false. Over the five
  sets, each scored before the rules were corrected on it: 64 of 74 recorded (86 percent), 10 of 78 false.
**Number:** `uv run python -m evals.chief_of_staff.run --misses`
**Reason:** the phrases are matched by rule. The sentences that must not match were written to be hard, so the share
  of false ones is likely higher than in ordinary talk; that has not been measured. What was noted is said back at
  once and can be dropped in the app.
**Resolution path:** correct the rules on real sentences the person agrees to give.

## The brief has not read a real mailbox

**Check blocked:** VOX-AGT-017 (triage of mail)
**Current:** the rules are tested on invented mail. No mail connector exists yet, so the brief says that mail is not
  connected.
**Resolution path:** the Gmail connector fills the place kept for it in `app/local/chief_of_staff/sources.py`.
