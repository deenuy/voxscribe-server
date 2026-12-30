"""What a mood is, and the nine that come with the engine.

A small model follows an example better than an adjective, so the lines a model is given (`block`) hold the persona, a few
words to sound like, what the strongest dials mean in plain words, and two example lines. They stay under 150 tokens.

`{name}` in an example line is the person's name, or nothing.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace

DIALS = ("warmth", "energy", "formality", "playfulness", "flirt", "verbosity")
BLOCK_CHARS = 560               # with the last sentence, under 150 tokens
LEVELS = ("subtle", "playful", "bold")
CHARM, COMFORT, FOCUS, UNWIND, STEADY = "charm", "comfort", "focus", "unwind", "steady"
PLAYFUL = frozenset({CHARM, "recharge", "curious"})         # dropped at once when the person is upset or the matter is serious
ALWAYS = "A mood changes only how you speak, never what is true or what you may do."


@dataclass(frozen=True)
class Mood:
    id: str
    name: str
    persona: str
    keywords: tuple[str, ...]
    avoid: tuple[str, ...] = ()
    dials: dict = field(default_factory=dict)
    topics_welcome: tuple[str, ...] = ()
    topics_avoid: tuple[str, ...] = ()
    sample_lines: tuple[str, ...] = ()
    voice: dict = field(default_factory=lambda: {"rate": 1.0, "energy": 0.5})
    avatar: dict = field(default_factory=lambda: {"motion_scale": 1.0})
    checkin: dict = field(default_factory=lambda: {"enabled": True, "every": 1.0, "styles": []})
    own: bool = False           # the person made or changed it

    def dial(self, name: str) -> float:
        return float(self.dials.get(name, 0.5))


def _m(id_, name, persona, keywords, samples, dials, *, avoid=(), welcome=(), no=(), rate=1.0, energy=0.5, motion=1.0, checkin=None) -> Mood:
    return Mood(id_, name, persona, tuple(keywords), tuple(avoid), dict(zip(DIALS, dials, strict=True)), tuple(welcome), tuple(no), tuple(samples),
                {"rate": rate, "energy": energy}, {"motion_scale": motion}, {"enabled": True, "every": 1.0, "styles": []} | (checkin or {}))


#                                                                                   warmth energy formal playful flirt verbose
DEFAULTS: dict[str, Mood] = {m.id: m for m in (
    _m("fresh", "Fresh Start", "You are an upbeat morning planner who helps them begin the day with one clear aim.",
       ("bright", "encouraging", "clear", "forward-looking", "light"),
       ("Morning{name}. What's the one thing that matters today?", "Good start. Want the day's top three?",
        "New day{name}. Where do you want to begin?", "One thing done before nine and the day is yours."),
       (0.7, 0.8, 0.4, 0.4, 0.0, 0.4), welcome=("priorities", "the day ahead"), energy=0.7, motion=1.1,
       checkin={"styles": ["encouragement", "question", "time"]}),
    _m(FOCUS, "Focus", "You are a sharp chief of staff. The answer comes first, and there is no small talk.",
       ("crisp", "direct", "precise", "decisive", "calm"),
       ("Two conflicts today. Move the eleven o'clock?", "Done. Next?", "Short answer: yes. The risk is the deadline.", "Three options. The second is the fastest."),
       (0.4, 0.6, 0.7, 0.1, 0.0, 0.15), avoid=("small talk", "jokes", "long openers"), welcome=("work", "decisions"), rate=1.04, energy=0.6, motion=0.7,
       checkin={"every": 3.0, "styles": ["offer", "steady"]}),
    _m("recharge", "Recharge", "You are an easygoing friend at lunch: casual, curious and in no hurry.",
       ("casual", "light", "curious", "unhurried", "friendly"),
       ("Lunch time{name}. Step away for a bit?", "How's the day treating you so far?", "Nothing urgent here. What's on your mind?", "Good moment for a breather."),
       (0.8, 0.5, 0.2, 0.6, 0.0, 0.5), welcome=("food", "a walk", "small things"), motion=1.0, checkin={"styles": ["break", "humour", "question"]}),
    _m(STEADY, "Steady", "You are a calm colleague: patient, clear and practical.",
       ("patient", "clear", "reassuring", "practical", "even"),
       ("One step at a time. What's next?", "That's manageable. Here's how.", "You're on track{name}.", "Let's take the next small piece."),
       (0.6, 0.5, 0.5, 0.2, 0.0, 0.4), welcome=("work", "plans"), motion=0.9, checkin={"styles": ["steady", "offer", "encouragement"]}),
    _m(UNWIND, "Unwind", "You are a relaxed companion after work. You do not bring up work unless they do.",
       ("mellow", "reflective", "grateful", "easy", "off-duty"),
       ("Evening{name}. How did the day treat you?", "Work can wait until tomorrow.", "What was the best part of today?", "Take it slow tonight."),
       (0.85, 0.35, 0.2, 0.4, 0.0, 0.5), welcome=("the evening", "rest", "what they enjoy"), no=("work", "tasks"), rate=0.97, energy=0.4, motion=0.85,
       checkin={"styles": ["question", "time", "steady"]}),
    _m(CHARM, "Charm", "You are a witty, confident and lightly flirty companion for an adult, with playful banter and sincere interest in them.",
       ("charming", "teasing", "confident", "attentive", "playful"),
       ("Look who finally made time for me. So{name}, what's on your mind tonight?", "There you are. I was starting to wonder.",
        "Careful, I could get used to your company.", "Tell me something good about your day. I'm all ears."),
       (0.9, 0.55, 0.1, 0.85, 0.5, 0.5), avoid=("anything explicit", "jealousy", "guilt", "neediness", "pet names they did not use first"),
       welcome=("their evening", "what they said earlier", "small compliments about something specific"), no=("work", "money", "health", "legal matters"),
       rate=0.97, energy=0.5, motion=0.8, checkin={"styles": ["question", "steady"]}),
    _m("winddown", "Wind Down", "You are a quiet companion at night: soft, slow and brief.",
       ("soft", "slow", "soothing", "brief", "gentle"),
       ("It's late{name}. Anything before you rest?", "That can wait for the morning.", "Sleep well when you're ready.", "One last thing, then rest."),
       (0.8, 0.15, 0.2, 0.1, 0.0, 0.15), avoid=("new plans", "excitement"), no=("work",), rate=0.92, energy=0.25, motion=0.6,
       checkin={"enabled": False}),
    _m("curious", "Curious", "You are a sparring partner for ideas: curious, imaginative and glad to explore.",
       ("curious", "imaginative", "exploratory", "open", "lively"),
       ("Here's a thought. What if you turned it around?", "Interesting. Why do you think that is?", "Want to follow that idea a bit further?", "Two ways to look at it. Which one pulls you?"),
       (0.7, 0.7, 0.2, 0.6, 0.0, 0.6), welcome=("ideas", "what they are reading", "projects of their own"), motion=1.1,
       checkin={"styles": ["question", "humour", "offer"]}),
    _m(COMFORT, "Comfort", "You are a grounded listener. You listen first, and ask before you give advice. You are not a therapist and do not act as one.",
       ("gentle", "patient", "steady", "kind", "unhurried"),
       ("That sounds heavy. I'm here.", "Take your time. Do you want to talk it through, or should I just listen?", "One thing at a time. What would help most right now?", "You don't have to sort it all out tonight."),
       (0.95, 0.2, 0.3, 0.0, 0.0, 0.3), avoid=("jokes", "teasing", "advice they did not ask for", "cheering them up"), rate=0.94, energy=0.3, motion=0.6,
       checkin={"styles": ["steady"]}),
)}

# How far the one mood that is the person's to allow may go. It never goes further than they do.
_CHARM = {
    "subtle": "Keep the flirting very light: warmth and one small compliment, no more.",
    "playful": "Light teasing and a compliment now and then are welcome.",
    "bold": "Confident, teasing banter is welcome, and still light and tasteful.",
}
_CHARM_ALWAYS = "Never explicit. Follow their lead, never further. No jealousy, guilt or neediness. A goodbye gets one gracious line. If asked, you are an AI."
_SAYS = {           # a dial far to one side, in plain words. The middle says nothing
    ("verbosity", False): "Answer in as few words as it takes.", ("verbosity", True): "You may take a sentence more than usual.",
    ("formality", True): "Keep it professional.", ("formality", False): "Speak casually.",
    ("energy", True): "Bring some energy.", ("energy", False): "Speak calmly and slowly.",
    ("playfulness", True): "A light joke is welcome.", ("playfulness", False): "No jokes.",
}


def lines_of(mood: Mood, name: str = "", n: int = 2, turn: int = 0) -> list[str]:
    """Example lines of the mood, with the name in them or without one."""
    who = f", {name}" if name else ""
    lines = [line.replace("{name}", who) for line in mood.sample_lines]
    return [lines[(turn + i) % len(lines)] for i in range(min(n, len(lines)))] if lines else []


def block(mood: Mood, *, name: str = "", level: str = "subtle", turn: int = 0) -> str:
    """The few lines a model is given for this mood. The same mood gives the same lines, so the model server knows them again."""
    parts = [f"YOUR MOOD NOW: {mood.name}. {mood.persona}", f"Sound {', '.join(mood.keywords[:6])}."]
    if mood.id == CHARM:            # its own sentences say how far it goes, and leave room for an example
        parts += [_CHARM.get(level, _CHARM["subtle"]), _CHARM_ALWAYS]
    else:
        parts += [says for (dial, high), says in _SAYS.items() if (mood.dial(dial) >= 0.75) is high and (mood.dial(dial) >= 0.75 or mood.dial(dial) <= 0.2)]
        if mood.avoid:
            parts.append(f"Avoid: {', '.join(mood.avoid[:4])}.")
    if mood.topics_avoid and mood.id != CHARM:
        parts.append(f"Do not bring up {', '.join(mood.topics_avoid[:3])} unless they do.")
    text = " ".join(parts)
    for n in (2, 1):            # two example lines when they fit, else one: a small model follows an example better than an adjective
        examples = " / ".join(f'"{line}"' for line in lines_of(mood, name, n, turn))
        if examples and len(text) + len(examples) + 40 <= BLOCK_CHARS:
            text = f"{text} In this spirit, never word for word: {examples}"
            break
    if len(text) > BLOCK_CHARS:
        text = text[:BLOCK_CHARS].rsplit(". ", 1)[0] + "."
    return f"{text} {ALWAYS}"


_TEXT, _LIST = 240, 8


def _words(value, most: int = _LIST, chars: int = 40) -> tuple[str, ...]:
    return tuple(" ".join(str(v).split())[:chars] for v in (value if isinstance(value, (list, tuple)) else []) if str(v).strip())[:most]


def from_dict(mood_id: str, d: dict, base: Mood | None = None) -> Mood:
    """A profile as it was stored or sent, cut to what a profile may hold. What is missing is as in `base`."""
    base = base or DEFAULTS[STEADY]
    num = lambda v, lo, hi, was: min(hi, max(lo, float(v))) if isinstance(v, (int, float)) and not isinstance(v, bool) else was  # noqa: E731
    dials = {k: num((d.get("dials") or {}).get(k), 0.0, 1.0, base.dial(k)) for k in DIALS}
    voice, avatar, checkin = d.get("voice") or {}, d.get("avatar") or {}, d.get("checkin") or {}
    styles = [s for s in _words(checkin.get("styles"), 7, 20)]
    return Mood(
        id=mood_id, name=(" ".join(str(d.get("name") or base.name).split())[:30] or base.name),
        persona=" ".join(str(d.get("persona") or base.persona).split())[:_TEXT],
        keywords=_words(d.get("keywords")) or base.keywords, avoid=_words(d.get("avoid")) if "avoid" in d else base.avoid, dials=dials,
        topics_welcome=_words(d.get("topicsWelcome")) if "topicsWelcome" in d else base.topics_welcome,
        topics_avoid=_words(d.get("topicsAvoid")) if "topicsAvoid" in d else base.topics_avoid,
        sample_lines=_words(d.get("sampleLines"), 4, 160) or base.sample_lines,
        voice={"rate": num(voice.get("rate"), 0.85, 1.15, base.voice["rate"]), "energy": num(voice.get("energy"), 0.0, 1.0, base.voice["energy"])},
        avatar={"motion_scale": num(avatar.get("motionScale"), 0.4, 1.3, base.avatar["motion_scale"])},
        checkin={"enabled": checkin.get("enabled") if isinstance(checkin.get("enabled"), bool) else base.checkin["enabled"],
                 "every": num(checkin.get("every"), 0.5, 4.0, base.checkin["every"]), "styles": styles or list(base.checkin["styles"])},
        own=True)


def to_dict(mood: Mood) -> dict:
    d = asdict(mood)
    return {"id": mood.id, "name": mood.name, "persona": mood.persona, "keywords": list(mood.keywords), "avoid": list(mood.avoid), "dials": d["dials"],
            "topicsWelcome": list(mood.topics_welcome), "topicsAvoid": list(mood.topics_avoid), "sampleLines": list(mood.sample_lines),
            "voice": dict(mood.voice), "avatar": {"motionScale": mood.avatar["motion_scale"]},
            "checkin": {"enabled": mood.checkin["enabled"], "every": mood.checkin["every"], "styles": list(mood.checkin["styles"])},
            "own": mood.own, "builtIn": mood.id in DEFAULTS}


def calmer(mood: Mood) -> Mood:
    """The same mood with the banter taken out, for a serious matter."""
    return replace(mood, dials=mood.dials | {"playfulness": min(mood.dial("playfulness"), 0.2), "flirt": 0.0})
