"""What kind of moment this is, and what suits it. By rule, from the words and from what was said before: no model is asked, so it costs a
spoken reply nothing.

    situation        move
    distressed       calm support, no joke
    low              take it in and comfort; listen before solving
    good_news        be glad about that very thing
    playful          tease back
    opinion          say what is true, kindly
    correction       own it briefly and ask or fix
    casual           a human touch; now and then a tease
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

from app.local import assembled
from app.local.companion import examples
from app.local.companion.state import CHEEKY, NAME_EVERY, OFF, TEASE_EVERY, state

log = logging.getLogger("app.local.companion")

ROW = 2                         # so many replies in a row may end in a question
DISTRESS, STRESS, GOOD, PLAY, HONEST, WRONG, PLAIN = "distressed", "low", "good_news", "playful", "opinion", "correction", "casual"

_I = re.IGNORECASE
_DISTRESS = re.compile(r"\b(?:can't (?:cope|go on|do this any ?more|stop crying|breathe)|breaking down|broke down|panic attack|panicking|hopeless|falling apart|crying|devastated|heartbroken|(?:passed away|died|funeral)|(?:lost|losing) my (?:job|mom|mum|mother|dad|father|wife|husband|partner|friend|brother|sister|child|son|daughter|baby|dog|cat)"
                       r"|got (?:fired|laid off)|(?:he|she|they) left me|want to give up|hate my(?:self| life)|so alone)\b", _I)
_WRONG = re.compile(r"^(?:no|nope|nah|hey)?[,.! ]*(?:that(?:'s| is| was)|this (?:is|was)|it(?:'s| is))? ?(?:not (?:what|the thing) i (?:asked|meant|said|wanted)|not (?:right|it|true)[.! ]*$|wrong\b)|\byou (?:misunderstood|got (?:that|it|me) wrong|didn't (?:listen|understand|answer)|aren't listening|keep (?:getting|saying))", _I)
_HONEST = re.compile(r"\b(?:be honest|honestly|be frank|(?:tell me )?the truth|your honest|what do you (?:really |honestly )?think)\b", _I)
_GOOD = re.compile(r"\b(?:went (?:really |so |very |super |pretty )?(?:well|great|good|smoothly|perfectly)|nailed it|crushed it|(?:got|landed|won) (?:the|my|a|an|our) (?:\w+ ){0,2}(?:job|offer|role|deal|contract|funding|grant|visa|award|client)|(?:i|we) (?:won|did it|made it|shipped|launched|passed|closed|got in)"
                   r"|got (?:accepted|promoted|funded|hired)|(?:great|good|amazing|big) news|finally (?:works?|done|finished|working)|it (?:worked|works)|so (?:happy|proud|excited)|i'm (?:happy|proud|excited|thrilled|relieved))\b", _I)
_HARD = re.compile(r"\b(?:(?:long|hard|rough|tough|bad|terrible|awful|crazy|exhausting) (?:day|week|night|morning|afternoon|meeting|call)|tired|exhaust\w*|drained|worn out|burn(?:ed|t) out|stress\w*|overwhelm\w*|swamped|frustrat\w*|worried|anxious|nervous|sad|upset|angry|disappoint\w*|lonely|fed up"
                   r"|can't (?:sleep|focus|keep up)|didn't (?:go|sleep) well|(?:meetings?|calls?) (?:all|the whole)|back[- ]to[- ]back|got rejected|too much (?:to do|work|going on))\b", _I)
_STRONG = re.compile(r"\b(?:so|really|very|completely|totally|absolutely|exhausted|overwhelmed|awful|terrible|fed up)\b", _I)
_PLAY = re.compile(r"\b(?:ha(?:ha)+|lol|lmao|just kidding|joking|joke|funny|for a (?:\w+ )?(?:bear|owl|robot|penguin|kitty|cat|butler|machine|computer))\b"
                   r"|^(?:(?:hey|ha|wow|vox|well|oh)[, ]+)*you(?:'re|r| are) (?:pretty |quite |so |very |really |such a |a bit )?(?:smart|clever|cute|funny|silly|blue|small|adorable|good|great|the best|sweet|cheeky|bossy|lazy|slow|weird|dramatic)\b|\bat least i\b|\bsays (?:the|you)\b|^(?:oh )?really\?*$|\blook who's talking\b", _I)
_AGAIN = re.compile(r"\b(?:another|yet another|one more|new) (?:\w+ ){0,2}(?:idea|project|app|side project|startup|feature|test)\b|\b(?:still|again) (?:working|testing|coding|up|awake|debugging)\b|\bone more (?:thing|time|try)\b", _I)
_EASE = re.compile(r"^(?:(?:hey|ok|okay|vox|please|alright)[, ]+)*(?:ease up|(?:stop|quit|enough|no more|less) (?:of )?(?:the |with the )?(?:teasing|jokes?|joking|sass|banter)|don't tease(?: me)?|go easy(?: on me)?|be nice)(?: (?:please|now|vox|a bit|a little))*[.! ]*$", _I)
_TEASE_ME = re.compile(r"^(?:(?:hey|ok|okay|vox|please)[, ]+)*(?:(?:you can )?(?:tease me|joke)(?: again)?|be cheeky|bring back the (?:jokes|teasing|sass))[.! ]*$", _I)

_WHAT = {
    DISTRESS: "They are in real trouble or grief. Be calm and close. No joke, no advice and no silver lining. One or two short sentences.",
    STRESS: "They share something tiring or hard. React to exactly that in a few kind words before anything else, and listen before you solve. Add no detail that they did not say, and do not bring in their work.",
    GOOD: "They have good news. Be glad about that very thing, by its name, in one or two short sentences. Invent nothing about how it went, wish them nothing, and say nothing about your own joy or your insides.",
    PLAY: "They are teasing or joking. Tease back in one or two quick, dry, friendly sentences, and keep the banter going. You are a small round character on their desktop and fond of it: whatever they call you, a bear for example, you are, so play along and never correct it.",
    HONEST: "They want an honest opinion. Say what is true first, kindly and plainly. When you do not have the facts here, say that you would have to look.",
    WRONG: "You got it wrong. Own it in a few words, with no excuse, and ask what they meant. Mention nothing else.",
    PLAIN: "Answer like a close friend, in one or two short sentences.",
}
_TEASE = ("Tease them a little, warmly, the way a best friend does: about their projects, about testing you, about meetings or about late nights, and only with what they said or what you know. "
          "Never about looks, family, health, faith, where they come from or money, and never guess whether they are a man or a woman.")
_LIKE = {DISTRESS: "distressed", STRESS: "low", GOOD: "good_news", PLAY: "playful", HONEST: "opinion", WRONG: "correction", PLAIN: "casual"}


@dataclass(frozen=True)
class Plan:
    situation: str
    question: bool                      # one may be asked
    tease: bool = False
    name: str = ""                      # what to call them, when it is time for it
    called: str = ""                    # their name, to take it out when it is not
    here: bool = True                   # "I'm here for you" may be said
    before: tuple[str, ...] = ()        # how the last replies began
    part: str = ""                      # morning, afternoon, evening: a small model takes noon for bedtime
    like: tuple[str, ...] = ()
    brief: bool = False                 # Focus: a lighter touch
    rel: str = ""                       # what they are to Vox
    used: tuple[str, ...] = ()          # names that came up already in this conversation
    heard: str = ""                     # what they said, to see what a reply brings in of its own

    def note(self) -> str:
        """What the writer of the reply is told of it."""
        out = [f"It is {self.part} now: speak of no other time of the day."] if self.part else []
        out.append(_WHAT[self.situation])
        if self.tease:
            out.append(_TEASE)
        elif self.situation != PLAY:
            out.append("No teasing this time.")
        out.append("You may end with one open question, never with a choice between two things." if self.question else "Ask nothing this time: end with a statement.")
        if self.called:
            out.append(f"Call them {self.called} once." if self.name else "Leave their name out this time.")
        if not self.here:
            out.append("Do not say again that you are here for them.")
        if self.rel:
            out.append(f"They are your {self.rel} and you are their companion. Let it be felt, and do not announce it.")
        if self.used:
            out.append("Mentioned already, so leave it out unless they bring it up: " + ", ".join(self.used) + ".")
        if self.before:
            out.append("Begin in other words than: " + "; ".join(f'"{x}"' for x in self.before) + ".")
        if self.like:
            out.append("The manner only. These were said to somebody else, so none of their words may come back: " + " / ".join(self.like))
        if self.brief:
            out.append("They are at work: one short sentence.")
        out.append("Follow their preferences for how much warmth they want, and change no fact for it.")
        return " ".join(out)


def situation_of(text: str) -> str:
    said = " ".join(text.replace("’", "'").split())
    for name, rule in ((DISTRESS, _DISTRESS), (WRONG, _WRONG), (HONEST, _HONEST), (GOOD, _GOOD), (PLAY, _PLAY), (STRESS, _HARD)):
        if rule.search(said) and not (name in (GOOD, STRESS, DISTRESS) and said.endswith("?")):
            return name
    return PLAIN


def is_told(text: str) -> bool:
    """Good news, a hard day, or that Vox got it wrong: told and not asked, so it is answered and nothing is looked up for it."""
    return "?" not in text and len(text.split()) <= 25 and (situation_of(text) in (GOOD, STRESS, DISTRESS, WRONG) or _AGAIN.search(text) is not None and re.match(r"(?:i|i've|we)\b", text.strip(), _I) is not None)


def eased(text: str) -> str | None:
    """ "Ease up": the teasing stops for this session. The words that Vox answers, or None when they said something else."""
    said, s = " ".join(text.replace("’", "'").split()), state()
    if _EASE.match(said):
        s.teasing = OFF
        return "Fair enough. Claws in."
    if _TEASE_ME.match(said):
        s.teasing = CHEEKY
        return "Oh, you'll regret that."
    return None


def plan(app, text: str, *, name: str = "", teasing: str = CHEEKY, focus: bool = False, serious: bool = False, rel: str = "") -> Plan:
    """`teasing`: the setting. `focus`: the mood of work. `serious`: money, health, the law, or a task with tools."""
    s, kind, said = state(), situation_of(text), " ".join(text.replace("’", "'").split())
    s.at = time.monotonic()
    if kind == DISTRESS:
        s.feeling, s.intensity, s.support = "distressed", 3, "listen"
    elif kind == STRESS:
        s.feeling, s.intensity, s.support = "tired", 2 if _STRONG.search(said) else 1, "listen"
    elif kind == GOOD:
        s.feeling, s.intensity, s.support = "glad", 1, "none"
    level = s.teasing or teasing
    may = level != OFF and not focus and not serious and s.feeling != "distressed"
    tease = may and (kind == PLAY or kind == PLAIN and (_AGAIN.search(said) is not None or s.since_tease >= TEASE_EVERY.get(level, 99)))
    if kind in (PLAY, PLAIN):
        s.since_tease = 0 if tease else s.since_tease + 1
    # After a question about how they are, the next word on it is taken in and not asked about again.
    question = kind == WRONG or kind != GOOD and s.questions < ROW and not (kind in (STRESS, DISTRESS) and s.questions and s.moves and s.moves[-1] in (STRESS, DISTRESS))
    pool = "tease" if tease and kind == PLAIN else "low_quiet" if kind == STRESS and not question else _LIKE[kind]
    made = Plan(kind if kind != PLAY or may else PLAIN, question, tease, name if name and s.since_name >= NAME_EVERY else "", name, not s.here, tuple(dict.fromkeys(list(s.openers)[-4:])),
                assembled.part_of_day(assembled.now_of(app)), examples.three(pool, s), focus, rel, tuple(x for x in sorted(s.used) if x not in said.casefold() and x != name.casefold())[:6], said)
    s.moves.append(kind)
    log.info("companion: plan situation=%s tease=%s question=%s", made.situation, tease, question)
    return made
