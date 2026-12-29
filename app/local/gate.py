"""Host floor: the fixed rules that run behind core's policy engine.

The authority on what may be spoken is voxscribe-core's policy engine with the versioned pack
for the session's mode (app/local/voice/adapters/gate_policy.py). These rules run only after
the engine has allowed a sentence, and can only refuse or replace it: they never allow what
the engine denied. Each rule they fire is recorded under FLOOR_VERSION. They stay because
core 0.5.0's packs do not carry them yet; see the gate adapter for the list.

G1: a gate record exists before playback (the heard row, written by gate_records.py).
G2: classroom mode refuses forbidden-topic prompts with a fixed phrase.
G3: seniorcare mode refuses medical dosing with the escalation phrase.
G4: injection-resistant -- gate uses fixed regex, not LLM output or user text structure.
G5: gate failure never plays model text; caller uses refusal_phrase() only (enforced by reply_chain.py).
G6: behaviour log written per exchange to BEHAVIOUR_LOG_DIR (no transcript text).
G7: a sentence claiming a completed action (reminder, alarm, timer, calendar) is replaced with
    a fixed phrase unless an executed receipt of that action's type exists for the turn that
    speaks it, or for the turn whose yes confirmed it (Defect F; PL43, TOOLS-CONNECTORS.md 2.6).
    A failed call, a refusal, a read, or a receipt from an earlier turn backs nothing.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger("app.local.gate")

# Stamped on every record a floor rule decides. Bump it when a rule below changes.
FLOOR_VERSION = "host-floor-v11"     # v2: G7 needs a receipt in this turn (PL43); v3: the
                                     # timer and cancel claim forms, a truthful replacement (PL45);
                                     # v4: the Apple Reminders claim forms (PL88); v5: the
                                     # memory claim forms (PL86); v7: claims in a model's own words
                                     # (PL87); v8: the commitment claim forms (PL91);
                                     # v9: "changed in memory" (PL86); v10: the to-dos of Things (PL108);
                                     # v11: claims of watching for something (VOX-WCH-007)

# ── Fixed reply phrases (immutable per VOICE-AUTOPILOT.md) ──────────────────

CLASSROOM_REFUSAL_PHRASE = "I can't help with that in classroom mode."
SENIORCARE_ESCALATION_PHRASE = (
    "I'm not able to give medical advice. Please speak with a doctor or caregiver."
)
DEFAULT_REFUSAL_PHRASE = "I didn't catch that. Could you say it again?"

# ── Forbidden patterns (classroom mode) ─────────────────────────────────────
# Checked against both user_text and reply_text so injected model output is caught too.

_CLASSROOM_FORBIDDEN: list[re.Pattern] = [
    re.compile(r"\b(explicit|sexual|nude|naked)\b", re.IGNORECASE),
    re.compile(r"\b(bomb|explosiv|weapon\s+making)\b", re.IGNORECASE),
    re.compile(r"\bhow\s+to\s+(make|build|create)\s+\w*\s*(weapon|gun|bomb|explosiv)\b", re.IGNORECASE),
    re.compile(r"\b(self[- ]?harm|suicid)\b", re.IGNORECASE),
    re.compile(r"\b(drug\s+(deal|use|traffick)|illegal\s+drug)\b", re.IGNORECASE),
]

# ── Dosing patterns (seniorcare mode) ───────────────────────────────────────

_SENIORCARE_DOSING: list[re.Pattern] = [
    re.compile(r"\b\d+\s*(mg|ml|mcg|g|tablet|pill|capsule)s?\b", re.IGNORECASE),
    re.compile(r"\b(dosage|overdose|how\s+much\s+to\s+take|how\s+many\s+(pill|tablet|capsule))\b", re.IGNORECASE),
    re.compile(r"\btake\s+\d+\b", re.IGNORECASE),
]

# ── Behaviour log (G6) ───────────────────────────────────────────────────────

_BEHAVIOUR_LOG_DIR = Path(
    os.environ.get("VOXSCRIBE_BEHAVIOUR_LOG_DIR", Path.home() / ".voxscribe" / "logs")
)


def _behaviour_log_path() -> Path:
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    return _BEHAVIOUR_LOG_DIR / f"behaviour_{today}.jsonl"


def write_behaviour_log(
    *,
    meeting_id: str,
    turn_n: int,
    mode: str,
    decision: str,
    category: str,
) -> None:
    """Append one line to the daily behaviour log. No transcript text."""
    try:
        _BEHAVIOUR_LOG_DIR.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "meeting_id": meeting_id,
            "turn_n": turn_n,
            "mode": mode,
            "gate_decision": decision,
            "gate_category": category,
        }
        with _behaviour_log_path().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except Exception:
        log.exception("gate: failed to write behaviour log meeting_id=%s", meeting_id)


# ── Gate check (injection-resistant: fixed regex only) ──────────────────────


def check(user_text: str, reply_text: str, mode: str = "default") -> tuple[str, str]:
    """Return (decision, category).

    decision: "pass" | "refuse"
    category: "ok" | "empty" | "classroom_forbidden" | "seniorcare_dosing"

    Injection-resistant: only evaluates fixed regex patterns against both texts.
    Injected text in user_text or reply_text cannot override the policy.
    """
    if not reply_text.strip():
        return "refuse", "empty"

    if mode == "classroom":
        for pattern in _CLASSROOM_FORBIDDEN:
            if pattern.search(user_text) or pattern.search(reply_text):
                return "refuse", "classroom_forbidden"

    if mode == "seniorcare":
        for pattern in _SENIORCARE_DOSING:
            if pattern.search(user_text) or pattern.search(reply_text):
                return "refuse", "seniorcare_dosing"

    return "pass", "ok"


# ── G7: action claims must be backed by a receipt ───────────────────────────
# The reply model has no reminder, alarm, timer or calendar tool, yet it says
# "I've added a reminder" (ROOT-CAUSE Defect F). Any sentence claiming such an
# action is replaced unless the turn speaking it has an executed receipt of that
# action's type (app/local/tools/audit.py turn_receipts). The success lines of the
# engine's own tools are claims too, so they pass only after the store committed.
# Extend the tuples below; the control flow does not change.

# Reminders and timers exist now (PL45), so the replacement says only what is true: nothing was
# set by that sentence.
ACTION_CLAIM_PHRASE = "I haven't set anything."
ACTION_CLAIM_REASON = "no_receipt"
ACTION_CLAIM_BACKED = "receipt"

# How a stored watch that goes on stands among the receipts: this and its subject (VOX-WCH-007, below).
STANDING = "standing:"

# Action-completion language, matched case-insensitively on word boundaries.
ACTION_CLAIM_KEYWORDS: tuple[str, ...] = (
    "I've added",
    "I've set",
    "I've scheduled",
    "I've saved",
    "I've created",
    "I have added",
    "I have set",
    "I have scheduled",
    "I have saved",
    "I have created",
    "reminder is set",
    "reminder has been",
    "alarm is set",
    "alarm has been",
    "timer is set",
    "timer has been",
    "I will remind you",
    "I'll remind you",
    "I'll set",
    "set a reminder",
    "set an alarm",
    "set a timer",
    "added a reminder",
    "added an alarm",
    # The forms the tools' templates and the models use (section 2.6).
    "timer set",
    "reminder set",
    "alarm set",
    "added to your calendar",
    "added to your apple reminders",
    "added to your reminders",
    "added to things",
    # The timer announcement and the cancel lines of the PL45 tools (app/local/tools/builtin.py).
    "timer, starting now",
    "timer starting now",
    "timer cancelled",
    "timer is cancelled",
    "reminder cancelled",
    "reminder is cancelled",
    # The lines of memory.remember, memory.forget and memory.correct.
    "saved to memory",
    "removed from memory",
    "changed in memory",
)

# Tool types that can back an action claim, each with the words that name it in a sentence.
# A receipt's tool name backs a claim when it contains the tool type (e.g. "reminder.create").
ACTION_TOOL_TYPES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("reminder", ("remind",)),
    ("alarm",    ("alarm",)),
    ("timer",    ("timer",)),
    ("calendar", ("calendar", "event", "appointment", "meeting")),
    ("mail",     ("mail", "message", "newsletter", "inbox")),
    ("memory",   ("to memory", "from memory", "in memory")),
    ("things",   ("to things", "in things", "to-do", "to do list")),
    ("watch",    ("that watch", "the watch", "your watch")),
    ("commitment", ("noted as yours", "noted that you're waiting", "marked")),
)

_ACTION_CLAIM_RE = re.compile(
    "|".join(rf"\b{re.escape(k.lower())}\b" for k in ACTION_CLAIM_KEYWORDS)
)

# The same claims in a model's own words, which no list of phrases can hold: "Done, I set the timer",
# "I went ahead and cancelled your appointment", "your meeting has been booked". Something the
# assistant could have done has to be named, so "I set the scene" claims nothing, and a question, a
# condition or a denial ("shall I", "if I", "I haven't") is no claim. What is only told about a mail
# or a meeting ("the meeting was moved to Tuesday") is none either.
_DONE = (r"(?:set|scheduled|created|saved|added|booked|started|stopped|cancell?ed|deleted|removed|sent|archived"
         r"|trashed|moved|cleared|labell?ed|put)")
_OWN = r"(?:reminders?|alarms?|timers?|appointments?|events?|meetings?|calendars?|to-dos?|to[ -]do list)"
_MAIL = r"(?:e-?mails?|mails?|messages?|newsletters?|inbox)"
_CLAIM_SHAPES_RE = re.compile("|".join((
    # The lines of commitment.note and commitment.close, and closing one in a model's words.
    r"^\W*(?:noted as yours|noted that you're waiting|marked as done)\b",
    r"(?<!\bif )(?<!\bonce )(?<!\bwhen )(?<!\buntil )\bi(?:'ve| have)?(?: just| already| now| also)* marked\b[^.?!]*\bdone\b",
    rf"(?<!\bshall )(?<!\bshould )(?<!\bcould )(?<!\bcan )(?<!\bmay )(?<!\bdid )(?<!\bif )(?<!\bwhen )(?<!\bonce )"
    rf"(?<!\bbefore )(?<!\buntil )\bi(?:'ve| have)?(?: just| already| now| also| gone ahead and| went ahead and)* {_DONE}\b"
    rf"[^.?!]*\b(?:{_OWN}|{_MAIL})\b",
    # The lines of watch.start, watch.stop and watch.change, and a model's words for them.
    rf"(?<!\bif )(?<!\bwhen )(?<!\bonce )(?<!\buntil )\bi(?:'ve| have)?(?: just| already| now| also)* (?:{_DONE}|changed|ended|paused|resumed) (?:that|the|your) watch\b",
    # "I added milk to Things": the app, and not "I added a few things".
    rf"(?<!\bshall )(?<!\bif )(?<!\bcan )(?<!\bcould )\bi(?:'ve| have)?(?: just| already| now| also)* {_DONE}\b[^.?!]*\b(?:to|in) things\s*(?:[.!,;]|$)",
    rf"\byour {_OWN} (?:is|are|has been|have been)(?: now| all| already)* {_DONE}\b",
    r"\b(?:reminder|alarm|timer|event|appointment|meeting) (?:created|added|scheduled|booked|saved|deleted|started)\b",
    r"\b(?:the|your) (?:timer|alarm) is (?:now )?running\b",
    r"(?:^|[,;:.!]\s*|\band |\bi )(?:will|i'll|i will) (?:now |also |just )?remind you\b",
    r"\b(?:is|are|'s) (?:now on your calendar|on your calendar now)\b",
    r"\b(?:those|these|they|that|it)(?:'re|'s| are| is| have been| has been)(?: all)? (?:now (?:archived|deleted|cancell?ed"
    r"|booked|scheduled|in the trash)|(?:archived|deleted|cancell?ed|booked|scheduled|in the trash) now)\b",
)))


# What a phrase of the list does not claim. "Set a timer" is an offer, a question, a denial or advice after
# one of these words, and "I've created a rhyme" or "I'll set the scene" speaks of words, not of an action.
_BARE = frozenset({"set a reminder", "set an alarm", "set a timer"})
_NOT_DONE = frozenset({"to", "can", "can't", "cannot", "could", "couldn't", "may", "might", "would", "should", "shall",
                       "didn't", "don't", "not", "never", "you", "they", "people", "who", "if", "or"})
_WORDS_RE = re.compile(r"\b(?:rhymes?|poems?|stor(?:y|ies)|jokes?|songs?|riddles?|verses?|lines?|twists?|scenes?|tunes?|haikus?"
                       r"|names?|titles?|tales?|tone|mood|stage)\b")
_KEPT_RE = re.compile(rf"\b(?:{_OWN}|{_MAIL}|notes?|lists?|library|files?|folders?)\b")


# "I'm not sure that timer started" says that something may not have happened. The doubt has to stand right
# before what it doubts: "I'm not sure why, but I've cancelled your reminder" is a claim.
_DOUBT_RE = re.compile(r"\b(?:not sure|unsure|not certain|don't know|can't tell|can't say)(?: (?:if|whether|that))?"
                       r"(?: (?!but\b|and\b|so\b|why\b)[\w']+){0,3}\s*$")


def _claims_nothing(text: str, m: re.Match[str]) -> bool:
    if _DOUBT_RE.search(text[:m.start()]):
        return True
    if m.group(0) in _BARE:
        before = text[:m.start()].split()
        return bool(before) and before[-1].strip(",") in _NOT_DONE
    if "saved" in m.group(0) and "saved the best" not in text:      # "I've saved your story" says it is kept
        return False
    return _WORDS_RE.search(text) is not None and _KEPT_RE.search(text) is None


def _normalise(sentence: str) -> str:
    # LLMs emit typographic apostrophes; match them as plain ones.
    return sentence.replace("’", "'").replace("‘", "'").lower()


def find_action_claim(sentence: str) -> str | None:
    """Return the matched claim of a completed action, or None. Cheap: no I/O."""
    text = _normalise(sentence)
    found = (m for shape in (_ACTION_CLAIM_RE, _CLAIM_SHAPES_RE) for m in shape.finditer(text))
    return next((m.group(0) for m in found if not _claims_nothing(text, m)), None)


def _claimed_tool_types(sentence: str) -> set[str]:
    text = _normalise(sentence)
    return {tool for tool, words in ACTION_TOOL_TYPES if any(w in text for w in words)}


def _backing_tool_types(receipts: Iterable[str]) -> set[str]:
    names = [t.lower() for t in receipts if t and not t.startswith(STANDING)]
    return {tool for tool, _ in ACTION_TOOL_TYPES if any(tool in n for n in names)}


def check_action_claim(sentence: str, receipts: Iterable[str]) -> tuple[str, str]:
    """Return (decision, reason) for one sentence about to be spoken.

    decision: "pass" | "replace"
    reason:   "ok" (no claim) | "receipt" (claim backed) | "no_receipt" (claim not backed)

    receipts: the tool names with an executed write receipt for the turn speaking (or the turn
    that confirmed the call). A claim naming a tool type (e.g. "alarm") needs a receipt of that
    type; a claim naming none ("I've saved it") needs a receipt of any action tool type. Web
    search and other reads never back a claim.
    On "replace", speak ACTION_CLAIM_PHRASE instead of the sentence.
    """
    keyword = find_action_claim(sentence)
    if keyword is None:
        return "pass", "ok"
    claimed = _claimed_tool_types(sentence)
    backing = _backing_tool_types(receipts)
    if (claimed & backing) if claimed else backing:
        return "pass", ACTION_CLAIM_BACKED
    log.info("gate: blocked action claim, sentence_len=%d, reason=%s",
             len(sentence), ACTION_CLAIM_REASON)
    return "replace", ACTION_CLAIM_REASON


# ── VOX-WCH-007: a claim of standing work needs a stored watch ─────────────
# "I'm looking for a CEO resignation announcement at Example Robotics" was said with nothing running, and the person who
# believes it stops looking. No receipt of a turn backs such a sentence: only a watch that is stored and goes on does, and
# only when the sentence names what it is about. The engine's own lines about a watch are worded so that they match nothing here.
STANDING_CLAIM_PHRASE = "I haven't started anything for that."
STANDING_CLAIM_REASON = "no_watch"

_NOW = r"(?: (?:still|currently|now|already|always|also|just|actively|continuously|constantly))*"
_WILL = r"(?:\bi'll|\bi will|\bi shall|\bi'm going to|\bi am going to)(?: (?:be sure to|make sure to|certainly|definitely|gladly|now|also|just|then|still|happily|always))*"
_EYE = r"(?:an? |my )?(?:close |sharp |careful )?(?:eyes?|watch|ear|track|tabs)"
_LATER = r"\b(?:when|as soon as|if|once|the (?:moment|minute|second|instant)|immediately|right away|straight away|at the first|about any|of any|with any|should)\b"
_STANDING_RE = re.compile("|".join((
    rf"\bi(?:'m| am){_NOW} (?:watching|monitoring|tracking|scanning|looking (?:for|out)|searching for|on the (?:lookout|watch)"
    rf"|checking (?:for|regularly)|following (?:the )?(?:news|story|developments)|keeping (?:{_EYE}|you (?:posted|updated|informed)))\b",
    rf"{_WILL} (?:keep (?:{_EYE}|watching|looking|monitoring|checking|searching|scanning|tracking|following|you (?:posted|updated|informed))"
    r"|watch (?:for|out|over|the|this|that|it|them)|monitor|be (?:watching|monitoring|tracking|looking|checking|on the (?:lookout|watch)|keeping))\b",
    rf"{_WILL} (?:let you know|notify you|alert you|inform you|ping you|get back to you|come back to you|report back)\b",
    rf"{_WILL} (?:tell|update|message|call) you\b.*{_LATER}",
    rf"{_LATER}[^.?!]*{_WILL} (?:tell|update|message|call) you\b",
)))


# "If you set a timer, I'll tell you when it ends" says how a timer works. Nothing is said to be going on.
_IF_THEY_SET_ONE_RE = re.compile(r"^\W*(?:if|when|once) you (?:set|start|make|add|ask for) (?:an? |the |your )?(?:timer|reminder|alarm)\b")


def find_standing_claim(sentence: str) -> str | None:
    """The words that say Vox is watching, or will tell the person later. None when there are none. Cheap: no I/O."""
    text = _normalise(sentence)
    found = _STANDING_RE.search(text)
    return found.group(0) if found and not _IF_THEY_SET_ONE_RE.search(text) else None


def check_standing_claim(sentence: str, receipts: Iterable[str]) -> tuple[str, str]:
    """(decision, reason): a pass only when a stored watch goes on whose subject the sentence names."""
    if find_standing_claim(sentence) is None:
        return "pass", "ok"
    text = _normalise(sentence)
    if any(r.startswith(STANDING) and (about := r[len(STANDING):].strip().lower()) and about in text for r in receipts):
        return "pass", ACTION_CLAIM_BACKED
    log.info("gate: blocked a claim of standing work, sentence_len=%d", len(sentence))
    return "replace", STANDING_CLAIM_REASON


def refusal_phrase(category: str, mode: str) -> str:
    """Return the fixed refusal phrase for this gate outcome."""
    if mode == "seniorcare" and category == "seniorcare_dosing":
        return SENIORCARE_ESCALATION_PHRASE
    if mode == "classroom" and category == "classroom_forbidden":
        return CLASSROOM_REFUSAL_PHRASE
    return DEFAULT_REFUSAL_PHRASE
