"""What the person heard of a reply that a client elsewhere spoke, and how long they waited for it (VOX-RPL-006 item 2,
VOX-TRN-007, VOX-OBS-009).

The engine writes an answer in a moment and the client speaks it for many seconds. An interruption in between is only known
where the sound is. So the client says afterwards how many clauses were played to their end, as a count and with no words:
both sides cut a sentence into the same clauses (voice/clause_splitter.py).

    Report           what the client says of one reply: a count, whether it was cut, and durations
    played()         the first clauses of a reply, as text
    steps()          the report as steps of the turn's trace
    tell()           those steps, and the same times for the record of the conversation

Only durations are taken and never a time of day: the clocks of two machines differ. Where a step stands on the time line is
worked out from the engine's own clock.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from voxscribe.session.ports import TurnRecord

from app.local.observability import spans
from app.local.observability.tracer import tracer
from app.local.record import recorder
from app.local.voice.clause_splitter import split_into_clauses


@dataclass(frozen=True)
class Report:
    clauses: int                        # played to their end
    cut: bool = False                   # the person spoke over it, or ended the conversation
    pause_ms: int | None = None         # silence after the last word, until the turn was taken to be over
    written_ms: int | None = None       # from the end of the turn until its words were written down
    sound_ms: int | None = None         # from the end of the turn until the reply's first sound was given to the speaker
    network_ms: int | None = None       # the words to the engine and its first sentence back, without the engine's own time
    voice_ms: int | None = None         # from the first sentence here until its first sound
    stop_ms: int | None = None          # from the first sound of an interruption until the reply was told to stop
    sound: str | None = None            # where the sound came from: microphone, replay or synthetic
    hint: Mapping[str, int] | None = None       # what the audio model said of the pauses: counts, and `saved_ms`
    unfounded: bool = False             # the cut that was reported before was no person: a noise, or the reply itself

    @property
    def waited_ms(self) -> int | None:
        """What the person waited: from their last word to the first sound."""
        return None if self.pause_ms is None or self.sound_ms is None else self.pause_ms + self.sound_ms


@dataclass
class Spoken:
    """A reply that was sent to a client, kept until the client says what became of it."""

    session: Any                        # client_sessions.ClientSession
    record: TurnRecord
    sentences: Sequence[str]            # the reply's own, without what came due before and was told after it
    entry: dict | None                  # its place in the conversation, when it has one
    at: datetime = field(default_factory=lambda: datetime.now(UTC))     # when its words reached the engine


def played(sentences: Iterable[str], count: int) -> str:
    clauses = [clause for sentence in sentences for clause in split_into_clauses(sentence)]
    return " ".join(clauses[:max(0, count)])


def total(sentences: Iterable[str]) -> int:
    return sum(len(split_into_clauses(sentence)) for sentence in sentences)


def tell(app, report: Report, spoken: Spoken, turn_id: str) -> None:
    """The report goes into the turn's trace and into the record of the conversation. In the person's scope."""
    for step in steps(report, spoken):
        more = step.pop("attributes", {})
        tracer(app).emit(trace=spans.trace_id(turn_id), attributes={"turn": turn_id, "session": spoken.session.id, "sound": report.sound, **more}, **step)
    recorder(app).heard(turn_id, report)


def steps(report: Report, spoken: Spoken) -> Iterator[dict[str, Any]]:
    """Each as the arguments of Tracer.emit(), with the time the engine's clock gives it."""
    turn_over = spoken.at - timedelta(milliseconds=report.written_ms or 0)
    if report.pause_ms is not None:
        yield {"kind": "pause", "duration_ms": report.pause_ms, "started_at": turn_over - timedelta(milliseconds=report.pause_ms)}
    if report.written_ms is not None:
        yield {"kind": "written", "duration_ms": report.written_ms, "started_at": turn_over}
    if report.sound_ms is not None:
        yield {"kind": "first_audio", "duration_ms": report.sound_ms, "started_at": turn_over}
    if report.waited_ms is not None:
        yield {"kind": "wait", "duration_ms": report.waited_ms, "started_at": turn_over - timedelta(milliseconds=report.pause_ms or 0)}
    if report.network_ms is not None:
        yield {"kind": "network", "duration_ms": report.network_ms, "started_at": spoken.at}
    if report.voice_ms is not None:             # it ends with the first sound
        yield {"kind": "voice", "duration_ms": report.voice_ms, "started_at": turn_over + timedelta(milliseconds=max(0, (report.sound_ms or 0) - report.voice_ms))}
    if report.stop_ms is not None:              # when it was is not told
        yield {"kind": "stop", "duration_ms": report.stop_ms, "started_at": turn_over}
    if report.hint is not None:
        counts = dict(report.hint)
        yield {"kind": "turn_hint", "duration_ms": counts.pop("saved_ms", 0), "started_at": turn_over, "attributes": counts}
    if report.cut:
        of = total(spoken.sentences)
        yield {"kind": "interruption", "attributes": {"found": min(report.clauses, of), "clauses": of}}
