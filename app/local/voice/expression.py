"""How the assistant sounds: the spoken register, and every list of words it may say on its own.

Every list of spoken strings this register uses lives in this module, by name: the reactions a
reply may open with, the thinking lines, the farewells, and the pronunciation table. Strike a
name from a list here and it is gone everywhere, the audition included
(`python -m app.local.voice.audition`). Logs name list entries (`reaction=oh`,
`thinking=let_me_see`, `farewell=talk_soon`), never the words a person or the model said.

The setting (VOXSCRIBE_VOICE_EXPRESSIVENESS):
  plain    today's replies: the engine's prompt, the reply model's words as it wrote them
  natural  a spoken register: the prompt asks for speech, and the rules below hold on what the
           reply model wrote, deterministically, before the gate
The default comes from the product mode the gate runs under: natural for personal and
IdeaScribe, plain for senior care and classroom (warmth that invites attachment is a question
for a clinician and an education specialist, not for this module).

The rules (models propose, the deterministic controller disposes). They apply to the reply
model's own sentences only, never to a refusal, a safety line, a read-back, a confirmation or
any other scripted line:
  - at most one reaction per reply, only at its start, only from REACTIONS (the interjections
    our voice pronounces, measured on its phonemizer), and not the one the previous reply in the
    session opened with; any other interjection is removed
  - an acknowledgement opener ("Sure,", "Of course,") the previous reply also opened with is
    removed, so two replies running never open the same way
  - stock assistant sentences (STOCK_LEADING) are removed when they lead the reply, and closing
    offers (STOCK_OFFERS) wherever they stand; a reply made of nothing else keeps its last one
  - hesitation fillers between commas (", um,") are removed
  - stage directions in brackets ("(singing)", "[Chorus]") are removed: they are read, not sung
  - a sentence describing the assistant as a program built for a purpose ("I'm a computer
    program designed to ...") goes the way of the closing offers; "I'm an AI." stays
  - a reply stops before the sentence that would take it past SPOKEN_WORD_BUDGET words (or
    TOPIC_WORD_BUDGET, when a film, love, faith, politics or an idea is talked over); the
    first sentence is always kept, however long
Replies arrive sentence by sentence; the rules work on that stream and hold nothing but a stock
sentence they are about to remove.

The text the voice is given (`voice_text`) is made after the gate, immediately before
synthesis: what the gate passed, the captions and the stored transcript keep the original
spelling. It has two steps. The spoken-form step (voxscribe-core) writes numbers, prices, dates,
times and phone numbers out as words, for every voice and every product, because a voice given
digits does not always say them. The pronunciation table then rewrites the spellings one voice
misreads; each entry names the voices it was measured on and is applied to no other.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

from voxscribe.tts.spoken_form import spoken_form

PLAIN = "plain"
NATURAL = "natural"
EXPRESSIVENESS = (PLAIN, NATURAL)
NATURAL_MODES = frozenset({"personal", "ideascribe"})


def default_expressiveness(mode: str | None) -> str:
    """natural for personal and IdeaScribe; plain for everything else (senior care, classroom,
    and a mode this module does not know)."""
    return NATURAL if (mode or "") in NATURAL_MODES else PLAIN


def resolve_expressiveness(setting: str | None, mode: str | None) -> str:
    """The operator's setting when it names one, else the product mode's default."""
    value = (setting or "").strip().lower()
    return value if value in EXPRESSIVENESS else default_expressiveness(mode)


# ── The lists: name -> words ────────────────────────────────────────────────

# Reactions a reply may open with, as the audition says them alone. From the interjections the
# voice pronounces as a person expects (measured 2026-11-19 on Kokoro's phonemizer: Hmm, Ah,
# Aha, Oh, Ooh, Huh, Ha, Haha, Whoa, Wow, Oops, Phew). Yeah, Yep, Uh-huh, Um and Uh read well too
# but are not reactions: the first three are answers and are never touched, the last two are
# hesitations and are removed.
REACTIONS: dict[str, str] = {
    "oh": "Oh.",
    "ah": "Ah.",
    "aha": "Aha!",
    "hmm": "Hmm.",
    "ooh": "Ooh.",
    "huh": "Huh.",
    "ha": "Ha!",
    "haha": "Haha!",
    "whoa": "Whoa!",
    "wow": "Wow!",
    "oops": "Oops.",
    "phew": "Phew.",
}

# Said once when a reply is late (PL67): none when the reply starts in time.
THINKING: dict[str, str] = {
    "let_me_see": "Let me see.",
    "one_moment": "One moment.",
    "just_a_second": "Just a second.",
    "okay_so": "Okay, so...",
}

# Said once when the person closes the conversation (PL61), in natural.
FAREWELLS: dict[str, str] = {
    "anytime": "Anytime.",
    "talk_soon": "Talk soon.",
    "bye_for_now": "Bye for now.",
    "take_care": "Take care.",
    "see_you": "See you later.",
}

# The one farewell in plain.
PLAIN_FAREWELL: dict[str, str] = {"goodbye": "Goodbye."}


def farewells(expressiveness: str) -> dict[str, str]:
    return FAREWELLS if expressiveness == NATURAL else PLAIN_FAREWELL


def pick(options: dict[str, str], last: str | None) -> str | None:
    """A name from `options` that is not `last` (unless it is the only one): the one after it in
    list order, so the lines vary and never repeat twice running. None when the list is empty."""
    names = list(options)
    if not names:
        return None
    if last in names:
        return names[(names.index(last) + 1) % len(names)]
    return names[0]


# ── Pronunciation: after the gate, before synthesis ─────────────────────────

# The voice providers, by the names app/local/voice/voice_provider.py gives them.
KOKORO = "kokoro"
CARAMEL = "caramel"


@dataclass(frozen=True)
class Pronunciation:
    """A spelling a voice misreads, and one it reads acceptably. An entry applies only to the
    voices in `providers`, the ones it was measured on and helps.

    Kokoro was measured on its phonemizer (en-us), 2026-11-19: `before` and `after` are its
    phonemes. Caramel-2 has no phonemizer to read, so it was measured by the round trip
    (python -m app.local.voice.fidelity: synthesize, then decode with the engine's recognizer),
    2026-12-25: `caramel` is what came back for the misread spelling and for the replacement. A
    round trip cannot tell a voice's error from the recognizer's, so a person's ear has the last
    word on those.

    The interjection entries belong to the spoken register: they are applied in natural and not
    in plain. An entry with `fidelity` protects a number, a date or a measure and is applied in
    every register."""

    name: str
    pattern: re.Pattern
    replacement: str | Callable[[re.Match], str]
    before: str = ""       # Kokoro's phonemes for the misread spelling
    after: str = ""        # and for the replacement
    providers: frozenset[str] = frozenset({KOKORO})
    fidelity: bool = False
    caramel: str = ""      # Caramel-2 by round trip: misread spelling, then the replacement


_BOTH = frozenset({KOKORO, CARAMEL})


def _us_measure(match: re.Match) -> str:
    """metres to meters, LITRE to LITER: the ending respelled, the case kept."""
    word = f"{match.group(1)}er{match.group(2)}"
    return word.upper() if match.group(0).isupper() else word


PRONUNCIATIONS: tuple[Pronunciation, ...] = (
    # Mm-hmm, Mhm, Mmhmm, Mhmm, Mm-hm, Mmm-hmm, Mm hmm: an "um hum", the agreeing hum.
    # Kokoro only: Caramel says neither spelling as a hum ("Mm-hmm." came back as "Um...",
    # "Um-hum." as "Um, right, man."), so the rewrite does not help it.
    Pronunciation("mm_hmm", re.compile(r"\b[Mm]+(?:[- ]?[Hh]+[Mm]+)\b"), "Um-hum",
                  before="ˌɛmˈɛmhəm (em em hum); ˌɛmˌeɪtʃˈɛm (em aitch em)",
                  after="ˈʌmhˈʌm"),
    # Mm, Mmm: the neighbour Hmm. Capitalised only, so the unit "mm" is never touched. Never
    # the first half of an agreeing hum ("Mm-hmm"): that is the entry above, for its voices.
    Pronunciation("mm", re.compile(r"\bMm+\b(?![- ]?[Hh]+[Mm]+)"), "Hmm",
                  before="ˌɛmˈɛm (em em)", after="həm", providers=_BOTH,
                  caramel='"Mm, that sounds good." came back "M, that ..."; with Hmm, "Um, that ..."'),
    # Hm and Hmmm...: spelled out as letters when the m is not doubled exactly.
    # Never the second half of an agreeing hum ("Mm-hm"), as for the entry above.
    Pronunciation("hm", re.compile(r"(?<![Mm]-)(?<![Mm] )\b([Hh])m(?:m{2,})?\b"), r"\1mm",
                  before="ˌeɪtʃˈɛm (aitch em)", after="həm", providers=_BOTH,
                  caramel='"Hm, let me think." came back "You don\'t let me think.", "Hmmm, ..." '
                          'as "Heebam, ..."; with Hmm, "Um, let me think."'),
    # Aww: "aw-uh".
    Pronunciation("aww", re.compile(r"\b([Aa])w{2,}\b"), r"\1w",
                  before="ˈɔːwə (aw-uh)", after="ˈɔː", providers=_BOTH,
                  caramel='"Aww, that is sweet." came back "Oh, ah, ah, that ..." and ran 4.0 s; '
                          'with Aw, "Ah, that ..." in 1.8 s'),
    # Wowww: "wow-wuh". Kokoro only: Caramel says the word either way, drawn out longer.
    Pronunciation("wowww", re.compile(r"\b([Ww])ow{2,}\b"), r"\1ow",
                  before="wˈaʊʊwə", after="wˈaʊ"),
    # Metres, litres and their multiples in the British spelling: Caramel reads the ending as
    # another word. A measure, so it applies in every register. Kokoro reads both spellings.
    Pronunciation("tre_measures",
                  re.compile(r"\b((?:kilo|centi|milli)?(?:met|lit))re(s?)\b", re.IGNORECASE),
                  _us_measure, providers=frozenset({CARAMEL}), fidelity=True,
                  caramel='"metres" came back "beats", "centimetres" "tencenteres", '
                          '"millilitres" "militaries"; meters, centimeters, milliliters, liters '
                          'and kilometers came back as written'),
)


def pronounce(text: str, provider: str = KOKORO, *, register: bool = True) -> str:
    """`text` with the entries of PRONUNCIATIONS measured on `provider` rewritten. With
    `register` off (the plain style) only the entries that protect a number, a date or a measure
    apply.
    Never shown or stored."""
    for entry in PRONUNCIATIONS:
        if provider in entry.providers and (register or entry.fidelity):
            text = entry.pattern.sub(entry.replacement, text)
    return text


def voice_text(text: str, provider: str, *, natural: bool) -> str:
    """The text `provider`'s voice is given for `text`: numbers and symbols written out as
    words (every voice, every product), then that voice's pronunciation entries. Never shown or
    stored. `natural` is whether the session speaks in the spoken register."""
    return pronounce(spoken_form(text), provider, register=natural)


# ── Reading the reply model's sentences ─────────────────────────────────────

# Interjection words as the model writes them, with stretched spellings, to their canonical
# name. Allowed names are REACTIONS; the rest are recognised only to be removed.
_INTERJECTIONS: tuple[tuple[str, re.Pattern], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE)) for name, pattern in (
        ("haha", r"h+a+(?:h+a+)+h*"),
        ("aha", r"a+h+a+"),
        ("ooh", r"o{2,}h+"),
        ("oh", r"oh+"),
        ("ah", r"a+h+"),
        ("hmm", r"h+m+"),
        ("huh", r"h+u+h+"),
        ("ha", r"ha+h*"),
        ("whoa", r"w+h+o+a+"),
        ("wow", r"w+o+w+"),
        ("oops", r"o+p+s+"),
        ("phew", r"p+h+e+w+"),
        ("mm_hmm", r"m+(?:-?h+m+)"),
        ("uh_huh", r"u+h+-h+u+h+"),
        ("mm", r"m{2,}"),
        ("um", r"u+m+"),
        ("uh", r"u+h+"),
        ("er", r"e+r+m*"),
        ("aw", r"a+w+"),
        ("ugh", r"u+g+h+"),
        ("yay", r"y+a+y+"),
        ("gosh", r"gosh"),
    ))
# Uh-huh is an answer when it stands alone; it is removed only as a second interjection.
_WORD = re.compile(r"\s*([A-Za-z]+(?:-[A-Za-z]+)?)([,.!?…]*)(?=\s|$)")

ACK_OPENERS = ("of course", "all right", "sure", "okay", "ok", "alright", "absolutely",
               "certainly", "great", "well", "so")
_ACK = re.compile(r"^\s*(" + "|".join(re.escape(a) for a in ACK_OPENERS) + r")\s*,\s*(\S.*)$",
                  re.IGNORECASE | re.DOTALL)

# Whole sentences that lead a reply and carry nothing: removed when they stand before the answer.
STOCK_LEADING: dict[str, re.Pattern] = {name: re.compile(p, re.IGNORECASE) for name, p in {
    "thanks_for_asking": r"(?:thank you|thanks)(?: so much)? for asking",
    "here_to_help": r"(?:i'm|i am) (?:always )?here to help(?: you)?(?: with (?:that|anything))?",
    "happy_to_help": r"(?:i'd|i would|i'll|i will) be (?:happy|glad|delighted) to help(?: (?:you )?with that)?",
    "great_question": r"(?:(?:that's|that is|what) )?(?:a )?(?:great|good|wonderful|excellent|fantastic) question",
    "as_an_ai": r"as an ai(?: (?:language model|assistant))?(?:, (?:i'm|i am) here to help(?: you)?)?",
    "how_can_i_help": r"how (?:can|may) i (?:help|assist) you(?: today)?",
}.items()}
# Closing offers: removed wherever they stand, since they never carry the answer.
STOCK_OFFERS: dict[str, re.Pattern] = {name: re.compile(p, re.IGNORECASE) for name, p in {
    "anything_else": r"(?:is there )?anything else (?:i can (?:help|assist) you with|you(?:'d| would) like to (?:know|discuss|talk about))",
    "let_me_know": r"(?:just )?let me know if (?:you have any (?:other |more )?questions|(?:there's|there is) anything else(?: i can (?:do|help with))?|you need anything(?: else)?)",
    "feel_free": r"feel free to ask(?: me)?(?: (?:anything|any other questions))?",
    "how_can_i_help": STOCK_LEADING["how_can_i_help"].pattern,
    # Measured 2026-11-19 on llama3.2: asked whether it is a person, the model answered "Nope,
    # I'm an AI." and then this, in most samples. The first sentence is the honest answer.
    "program_purpose": r"(?:i'm|i am) (?:just |actually |only |really )?(?:a |an )?(?:computer "
                       r"program|program|language model|ai(?: model| program| assistant)?|machine)"
                       r"\b[^.!?]*\b(?:designed|trained|built|programmed|made) to\b.*",
    "ready_to_help": r"(?:i'm |i am )?(?:always )?ready to (?:chat|help|assist)(?: and (?:help|chat))?"
                     r"(?: you)?(?: out)?(?: with anything(?: (?:that's )?on your mind)?| today)?",
}.items()}
# Reply length in natural speech: a reply stops before the sentence that would pass this.
SPOKEN_WORD_BUDGET = 35
TOPIC_WORD_BUDGET = 50          # of a view on something: a reason or an example does not fit into 35
# A stage direction the model writes for itself: "(singing)", "[Chorus]", "*clears throat*".
_STAGE_DIRECTION = re.compile(r"\s*(?:\([^()]{1,40}\)|\[[^\[\]]{1,40}\]"
                              r"|\*(?:\w+ )?(?:clear|laugh|chuckl|giggl|sigh|smil|grin|paus|wink|whisper|nod|sing|hum|cough|gasp|yawn|shrug|wav|stretch|blink|bow|snicker|smirk|lean|tilt|look|purr|growl|scratch|roll|rais|tap|point)[^*]{0,38}\*)\s*", re.IGNORECASE)
# Anything else between stars is a title or a stressed word, and is said: "I'd watch *Arrival* again" was heard as "I'd watch , again".
_STRESSED = re.compile(r"(\*{1,3}|(?<!\w)_)(?=\S)([^*_]{1,80}?)(?<=\S)\1(?!\w)")
# A clause of thanks at either end of a sentence: "I'm well, thanks for asking."
_THANKS_CLAUSE_END = re.compile(r",\s*(?:thank you|thanks)(?: so much)? for asking\s*([.!?]*)\s*$",
                                re.IGNORECASE)
_THANKS_CLAUSE_START = re.compile(r"^\s*(?:thank you|thanks)(?: so much)? for asking\s*,\s*(\S)",
                                  re.IGNORECASE)
# A closing clause offering help: "Yes, I can hear you, and I'm ready to assist you with ..."
_HELP_CLAUSE_END = re.compile(r",\s*and (?:i'm|i am) (?:here|ready|happy|glad|always here) to "
                              r"(?:help|assist)\b[^.!?]*([.!?]*)\s*$", re.IGNORECASE)
# The same description as a closing clause: "Nope, I'm an AI, just a computer program designed to
# chat and help." keeps "Nope, I'm an AI."
_PROGRAM_CLAUSE_END = re.compile(r",\s*(?:(?:i'm|i am) )?(?:just |only |really )?(?:a |an )?"
                                 r"(?:computer program|program|language model|machine)\b[^.!?]*"
                                 r"\b(?:designed|trained|built|programmed|made) to\b[^.!?]*"
                                 r"([.!?]*)\s*$", re.IGNORECASE)
_HESITATION_CLAUSE = re.compile(r",\s*(?:u+m+|u+h+|e+r+m*)\s*,", re.IGNORECASE)


def _canonical(word: str) -> str | None:
    for name, pattern in _INTERJECTIONS:
        if pattern.fullmatch(word):
            return name
    return None


def _bare(sentence: str) -> str:
    return re.sub(r"[\s.!?…,]+$", "", sentence.strip()).replace("’", "'")


def _is(patterns: dict[str, re.Pattern], sentence: str) -> str | None:
    bare = _bare(sentence)
    for name, pattern in patterns.items():
        if pattern.fullmatch(bare):
            return name
    return None


def _capitalise(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


@dataclass
class Opening:
    """The leading interjections of a sentence and what follows them."""

    names: list[str]
    punctuation: str
    rest: str


def split_interjections(sentence: str) -> Opening:
    names: list[str] = []
    punct = ""
    pos = 0
    while True:
        m = _WORD.match(sentence, pos)
        if not m:
            break
        name = _canonical(m.group(1))
        if name is None:
            break
        if name == "uh_huh" and not names and not sentence[m.end():].strip():
            break                       # "Uh-huh." alone is an answer
        names.append(name)
        punct = punct or m.group(2)
        pos = m.end()
        if m.group(2) and m.group(2)[-1] in ".!?…":
            break                       # the interjection is a sentence of its own
    return Opening(names, punct, sentence[pos:].strip())


def _tidy(text: str) -> str:
    text = _STRESSED.sub(r"\2", _STAGE_DIRECTION.sub(" ", text)).strip()
    text = _HESITATION_CLAUSE.sub(",", text)
    text = _THANKS_CLAUSE_START.sub(lambda m: m.group(1).upper(), text)
    for clause in (_THANKS_CLAUSE_END, _HELP_CLAUSE_END, _PROGRAM_CLAUSE_END):
        m = clause.search(text.replace("’", "'"))
        if m and text[:m.start()].strip():
            text = text[:m.start()].rstrip() + (m.group(1) or ".")
    return text


@dataclass
class ReplyShape:
    """What the rules did to one reply: the opener it ended with, for the next reply's rule, and
    the names of what was removed or kept, for the log."""

    opener: str | None = None
    reaction: str | None = None
    removed: list[str] | None = None
    budget: int = SPOKEN_WORD_BUDGET        # TOPIC_WORD_BUDGET when they talk something over

    def note(self, name: str) -> None:
        if self.removed is None:
            self.removed = []
        self.removed.append(name)


async def shape_reply(sentences: AsyncIterator[str], *, previous_opener: str | None,
                      shape: ReplyShape, reaction_allowed: bool = True) -> AsyncIterator[str]:
    """The reply model's sentences with the natural rules applied (module docstring).

    `previous_opener` is how the previous reply in the session opened; `shape` is filled in as
    the reply goes. With `reaction_allowed` False no sentence keeps an interjection (the
    thinker's summary, delivered after a scripted line)."""
    emitted = 0
    spoken_words = 0                 # words in the sentences yielded so far
    held: str | None = None          # a stock sentence, kept only if nothing else comes
    slot_open = reaction_allowed     # the reply's one reaction, at its start
    async for raw in sentences:
        sentence = _tidy(raw)
        if not sentence:
            shape.note("stage_direction")
            continue                     # a sentence that was only a stage direction
        if emitted and spoken_words + len(sentence.split()) > shape.budget:
            shape.note("length")
            break
        opening = split_interjections(sentence)
        rest = opening.rest
        stock = (_is(STOCK_LEADING, rest) if emitted == 0 else None) or _is(STOCK_OFFERS, rest)
        if stock and rest:
            shape.note(f"stock={stock}")
            if emitted == 0:
                held = sentence
            continue
        kept: str | None = None
        if opening.names:
            first = opening.names[0]
            if slot_open and first in REACTIONS and first != previous_opener:
                kept = first
            for name in opening.names:
                if name != kept:
                    shape.note(f"interjection={name}")
        slot_open = False
        if kept is not None:
            spoken = REACTIONS[kept].rstrip(".!?")
            if rest:
                mark = opening.punctuation[:1] if opening.punctuation[:1] in ",.!?" else ","
                sentence = f"{spoken}{mark} {_capitalise(rest) if mark != ',' else rest}"
            else:
                mark = opening.punctuation[:1] if opening.punctuation[:1] in ".!?" else "."
                sentence = f"{spoken}{mark}"
            shape.reaction = kept
        elif opening.names:
            if not rest:
                continue                 # a sentence that was only interjections
            sentence = _capitalise(rest)
        if emitted == 0:
            ack = _ACK.match(sentence) if kept is None else None
            if ack is not None:
                opener = ack.group(1).lower()
                if opener == previous_opener:
                    shape.note(f"opener={opener.replace(' ', '_')}")
                    sentence = _capitalise(ack.group(2))
                    opener = None
                shape.opener = opener
            else:
                shape.opener = kept
        emitted += 1
        spoken_words += len(sentence.split())
        held = None
        yield sentence
    if emitted == 0 and held is not None:
        yield held                       # the reply must say something


def keeps_opening(clause: str) -> bool:
    """Whether a sentence that begins with this clause keeps it as it stands: no interjection, no acknowledgement, no
    stock phrase and no stage direction that the rules above would take out or change."""
    return (_tidy(clause) == clause and not split_interjections(clause).names and _ACK.match(f"{clause} x") is None
            and _is(STOCK_LEADING, clause) is None and _is(STOCK_OFFERS, clause) is None)


# ── Turns that need no thinking line ────────────────────────────────────────

BRIEF_ANSWERS = frozenset({"yes", "yeah", "yep", "yup", "sure", "okay", "ok", "correct",
                           "right", "no", "nope", "nah", "exactly", "fine"})
CORRECTION_OPENERS = ("actually", "i meant", "i said", "no i said", "no i meant", "not that",
                      "i mean")
BRIEF_ANSWER_WORDS = 3


def is_brief_answer(text: str) -> bool:
    """A turn that is only a yes, a no or a correction: no thinking line follows it."""
    norm = re.sub(r"[^\w\s']", " ", (text or "").lower()).split()
    if not norm:
        return True
    joined = " ".join(norm)
    if any(joined == c or joined.startswith(c + " ") for c in CORRECTION_OPENERS):
        return True
    return len(norm) <= BRIEF_ANSWER_WORDS and norm[0] in BRIEF_ANSWERS
