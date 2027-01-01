"""What kind of moment this is, and what suits it. By rule, from the words and from what was said before: no model is asked, so it costs a
spoken reply nothing.

    situation        move
    distressed       calm support, no joke
    low              take it in and comfort; listen before solving
    good_news        be glad about that very thing
    playful          tease back
    opinion          say what is true, kindly
    correction       own it briefly and ask or fix
    topic            they want to talk about something: a view of its own, with a reason or an example
    about_vox        they ask about Vox itself: in character, and honest when they sincerely ask whether it is an AI
    casual           a human touch; now and then a tease

Every plan carries the SelfCard (selfcard.py), so the writer of the reply is told who Vox is in the same words whichever way the turn goes.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

from app.local import assembled
from app.local.companion import examples
from app.local.companion.selfcard import SelfCard
from app.local.companion.state import CHEEKY, NAME_EVERY, OFF, TEASE_EVERY, state

log = logging.getLogger("app.local.companion")

ROW = 2                         # so many replies in a row may end in a question
DISTRESS, STRESS, GOOD, PLAY, HONEST, WRONG, PLAIN, SELF, TOPIC = "distressed", "low", "good_news", "playful", "opinion", "correction", "casual", "about_vox", "topic"
SINCERE, MAKER, WHAT = "sincere", "maker", "what"         # of a question about Vox: whether it is an AI, who made it, anything else

_I = re.IGNORECASE
_KINDS = r"(?:bear|owl|robot|penguin|kitty|cat|fox|bunny|rabbit|dragon|dino(?:saur)?|chick|bird|butler|machine|computer)"
_SAME = {"kitty": ("cat",), "bunny": ("rabbit",), "dino": ("dinosaur",), "chick": ("bird",), "owl": ("bird",), "penguin": ("bird",), "robot": ("machine", "computer")}     # other words for what it is
_DISTRESS = re.compile(r"\b(?:can't (?:cope|go on|do this any ?more|stop crying|breathe)|breaking down|broke down|panic attack|panicking|hopeless|falling apart|crying|devastated|heartbroken|(?:passed away|died|funeral)|(?:lost|losing) my (?:job|mom|mum|mother|dad|father|wife|husband|partner|friend|brother|sister|child|son|daughter|baby|dog|cat)"
                       r"|got (?:fired|laid off)|(?:he|she|they) left me|want to give up|hate my(?:self| life)|so alone)\b", _I)
_WRONG = re.compile(r"^(?:no|nope|nah|hey)?[,.! ]*(?:that(?:'s| is| was)|this (?:is|was)|it(?:'s| is))? ?(?:not (?:what|the thing) i (?:asked|meant|said|wanted)|not (?:right|it|true)[.! ]*$|wrong\b)|\byou (?:misunderstood|got (?:that|it|me) wrong|didn't (?:listen|understand|answer)|aren't listening|keep (?:getting|saying))", _I)
_HONEST = re.compile(r"\b(?:be honest|honestly|be frank|(?:tell me )?the truth|your honest|what do you (?:really |honestly )?think)\b", _I)
_GOOD = re.compile(r"\b(?:went (?:really |so |very |super |pretty )?(?:well|great|good|smoothly|perfectly)|nailed it|crushed it|(?:got|landed|won) (?:the|my|a|an|our) (?:\w+ ){0,2}(?:job|offer|role|deal|contract|funding|grant|visa|award|client)|(?:i|we) (?:won|did it|made it|shipped|launched|passed|closed|got in)"
                   r"|got (?:accepted|promoted|funded|hired)|(?:great|good|amazing|big) news|finally (?:works?|done|finished|working|fixed|got|out|live|shipped|released|merged)|it (?:worked|works)|(?:i|we) (?:finally |just )?(?:fixed|finished|solved|cracked|merged|deployed|released)|(?:got|have) (?:\w+ ){1,4}(?:running|working|fixed|merged|deployed|live)|so (?:happy|proud|excited)|i'm (?:happy|proud|excited|thrilled|relieved))\b|\bguess what\b"
                   r"|^(?:[\w']+,? ){0,3}(?:i|we) (?:finally |just |actually |really )?(?:got|did|made|moved|built|finished|fixed|shipped|launched|won|passed|closed|merged|deployed|released|solved|landed|nailed|cracked)\b[^?]*!\s*$", _I)     # told with an exclamation mark
_HARD = re.compile(r"\b(?:(?:long|hard|rough|tough|bad|terrible|awful|crazy|exhausting) (?:day|week|night|morning|afternoon|meeting|call)|tired|exhaust\w*|drained|worn out|burn(?:ed|t) out|stress\w*|overwhelm\w*|swamped|frustrat\w*|worried|anxious|nervous|sad|upset|angry|disappoint\w*|lonely|fed up"
                   r"|can't (?:sleep|focus|keep up)|didn't (?:go|sleep) well|(?:meetings?|calls?) (?:all|the whole)|back[- ]to[- ]back|got rejected|too much (?:to do|work|going on))\b", _I)
_STRONG = re.compile(r"\b(?:so|really|very|completely|totally|absolutely|exhausted|overwhelmed|awful|terrible|fed up)\b", _I)
_PLAY = re.compile(r"\b(?:ha(?:ha)+|lol|lmao|just kidding|joking|joke|funny|for a (?:\w+ )?" + _KINDS + r")\b"
                   r"|^(?:(?:hey|ha|wow|vox|well|oh)[, ]+)*you(?:'re|r| are| look| seem| sound) (?:pretty |quite |so |very |really |such an? |a bit |an? )?(?:\w+ )?(?:smart|clever|cute|funny|silly|blue|small|adorable|good|great|the best|sweet|cheeky|bossy|lazy|slow|weird|dramatic|sleepy|grumpy|fluffy|round|chubby|smug|bored|tiny|little|nosy|loud|quiet)\b|^(?:(?:hey|ha|wow|vox|well|oh)[, ]+)*you(?:'re|r| are) (?:such|quite|just|basically|totally) an? [\w-]+(?: [\w-]+)?[.! ]*(?:,? aren't you\??)?$|\bat least i\b|\bsays (?:the|you)\b|\bcoming from (?:an? |the |you\b|some(?:one|body) )|^(?:oh )?really\?*$|\blook who's talking\b", _I)
# Asked in earnest whether it is an AI, a program or a person: the one question that is answered out of character.
_SINCERE = re.compile(r"\bare you (?:actually |really |truly |even |just |secretly )*(?:an? |some (?:kind|sort) of )?(?:ai|a\.i\.|artificial\w*|bot|chat ?bot|program|software|language model|llm|human|person|real|alive|conscious|sentient)\b"
                      r"|\bam i (?:talking|speaking|chatting) (?:to|with) (?:an? )?(?:ai|human|person|bot|machine|program|real)\b|\bis (?:this|there) (?:an? )?(?:ai|a real person|human)\b", _I)
_MAKER = re.compile(r"\bwho (?:made|built|created|makes|programmed|designed|wrote|invented) you\b|\bwho(?:'s| is) your (?:maker|creator|builder|developer|boss|owner)\b|\bwhere (?:do|did) you come from\b|\bwho do you (?:belong|report) to\b", _I)
_ABOUT_VOX = re.compile(r"\b(?:who|what) (?:are|r) you\b|\bwhat do you look like\b|\bwhere do you (?:live|sit|stay|hang out)\b|\bwhat(?:'s| is) your (?:name|story|deal|job|role|title)\b|\bwhat do you do\b|\b(?:tell me about|describe|introduce) yourself\b"
                        rf"|\bwhat (?:kind|sort) of (?:animal|creature|thing|being) are you\b|\bare you (?:actually |really |even )?an? (?:\w+ )?{_KINDS}\b|\bwhat (?:animal|creature) are you\b", _I)
_LOOKS = re.compile(r"\blook like\b|\bwhere do you\b|\b(?:animal|creature)\b", _I)       # asked for its looks or its home alone: the title is no part of that
_TEAM = re.compile(r"\b(?:your|my|the|our) (?:team|staff|agents|crew)\b|\bagents?\b|\bchief of\b|\bwho(?:'s| is) in charge\b|\byour (?:job|role|title)\b", _I)
_THANKS = re.compile(r"^(?:(?:hey|ok|okay|well|oh|vox)[, ]+)*(?:thanks|thank you|cheers|(?:nice|good|great|well) (?:one|job|done|work)|you(?:'re| are) the best|proud of you|i (?:like|love) you)\b", _I)
_OF_VOX = re.compile(r"^(?:(?:hey|ok|okay|well|so|oh|vox|honestly)[, ]+)*(?:do|did|are|were|have|can|could|would|will|don't|aren't) you (?:ever |even |really |also |actually |still |always )*(?:get|like|love|hate|sleep|dream|eat|feel|miss|mind|have|bored|lonely|tired|happy|comfortable|comfy|enjoy|want|wish|nap|watch|see|hear)\b", _I)
_AGAIN = re.compile(r"\b(?:another|yet another|one more|new) (?:\w+ ){0,2}(?:idea|project|app|side project|startup|feature|test)\b|\b(?:still|again) (?:working|testing|coding|up|awake|debugging)\b|\bone more (?:thing|time|try)\b", _I)
_EASE = re.compile(r"^(?:(?:hey|ok|okay|vox|please|alright)[, ]+)*(?:ease up|(?:stop|quit|enough|no more|less) (?:of )?(?:the |with the )?(?:teasing|jokes?|joking|sass|banter)|don't tease(?: me)?|go easy(?: on me)?|be nice)(?: (?:please|now|vox|a bit|a little))*[.! ]*$", _I)
_TEASE_ME = re.compile(r"^(?:(?:hey|ok|okay|vox|please)[, ]+)*(?:(?:you can )?(?:tease me|joke)(?: again)?|be cheeky|bring back the (?:jokes|teasing|sass))[.! ]*$", _I)
# Something to talk about: films and series, love and marriage, faith, politics, ideas. Heard as well as typed, so neither a question mark nor an apostrophe is needed.
_SCREEN = re.compile(r"\b(?:movies?|films?|cinema|bollywood|tollywood|kollywood|hollywood|netflix|sitcoms?|(?:tv|web|television) (?:shows?|series)|series|seasons? (?:\d+|one|two|three|four|five|six|finale)|episodes?|finale|binge\w*|scenes?|plot|spoilers?|actors?|actress\w*|sequels?|trilogy|documentar(?:y|ies)"
                     r"|(?:the|that|this|its|which|what) (?:shows?|ending|characters?|director|villain|hero)|(?:good|great|best|favou?rite) shows?)\b", _I)
_IDEAS = re.compile(r"\b(?:god|gods|goddess|faith|belief\w*|believers?|atheis\w+|agnostic\w*|religio\w+|spiritual\w*|hindu\w*|buddh\w*|christian\w*|muslims?|islam\w*|sikh\w*|jain\w*|karma|dharma|moksha|reincarnat\w+|rebirth|souls?|pray(?:er|ers|ing)?|temples?|puja|diwali|holi|navratri|ganesh\w*|gita|ramayana?|mahabharata?"
                    r"|philosoph\w+|stoic\w*|free will|destiny|fate|existential\w*|conscious(?:ness)|moral(?:s|ity)?|ethic\w*|(?:meaning|purpose|point) of (?:life|work|it all|living|everything|a job|suffering)|(?:secret|key) (?:of|to) happiness"
                    r"|politic\w*|elections?|vot(?:e|es|ing|ers?)|governments?|prime minister|parliament\w*|democra\w+|immigration|tariffs?|housing (?:crisis|market|prices)|left[- ]wing|right[- ]wing|liberals?|conservatives?|caste|capitalis\w+|socialis\w+"
                    r"|(?:arranged|love|happy|long) marriages?|marriages?|marry(?:ing)?|get(?:ting)? married|soul ?mates?|romance|romantic|dating|in love|(?:true|real|first|about|is) love|love (?:is|at first|stories|story)|couples?|in-laws)\b", _I)
_VIEW = re.compile(r"\b(?:what(?:'?s| is) your (?:take|view|opinion|stance|pick)|your (?:take|view|opinion|stance|pick) (?:on|for|about)|(?:what|how) (?:do|would|did) you (?:really |honestly |actually )?(?:think|feel) (?:about|of)|do you (?:really |actually )?(?:believe|think|agree)\b|what (?:should|can) (?:i|we) (?:watch|binge|read)|convince me|change my mind|let(?:'?s| us) (?:talk|chat) about|(?:can|shall) we (?:talk|chat) about"
                   r"|i (?:want|wanna|would like|'d like) to (?:talk|chat) about|why do (?:people|we|humans|they|men|women|indians|canadians|leaders|engineers)|(?:is|are|was|were) (?:\w+ ){1,5}(?:better|worse|overrated|underrated|real|worth it)|which (?:one )?is (?:better|worse))\b", _I)
_AGAINST = re.compile(r"\b(?:i (?:totally |really |still |do ?n[o']?t |don'?t |do not )*disagree|i (?:really |still )?(?:do ?n[o']?t|don'?t|do not) (?:agree|think so|buy (?:it|that))|not convinced|that(?:'?s| is) (?:just )?(?:wrong|nonsense|too (?:easy|simple|idealistic))|no way|you(?:'?re| are) wrong)\b", _I)
_REASON = re.compile(r"\b(?:because|since|due to|look at|the (?:reason|problem|point) is|it(?:'?s| is) the|for example|in (?:my|our) (?:case|country|family|team)|if (?:you|we|they)|\d+)\b", _I)       # a push back that brings something new
# They ask for Vox's own view, or for one thing to be named: the answer is that, and no question.
_YOUR_VIEW = re.compile(r"\b(?:what do you (?:really |honestly |actually )?(?:believe|think)|do you (?:really |actually )?(?:believe|think|agree)|what(?:'?s| is| was) your (?:\w+ )?(?:take|view|opinion|stance|answer|favou?rite)|your (?:honest |own )?(?:take|view|opinion))\b", _I)
_PICK = re.compile(r"\b(?:your (?:\w+ )?pick|which (?:one|\w+) (?:would|do|should|is|makes|has)|what (?:should|would|can) (?:i|we|you) (?:watch|read|binge|see|pick|choose|eat|drink)|(?:recommend|suggest|name|pick|choose|give me) (?:me )?(?:an?|one|some\w*)\b|\w+ or \w+, (?:and why|which)|one (?:movie|film|series|show|book)|tea or coffee|love or money)\b", _I)
# They hold against it, or go along: what was said before goes on. It is no word that Vox got them wrong.
_STANCE = re.compile(r"\b(?:i (?:totally |really |kind of |sort of |still |do ?n[o']?t |don'?t |do not )*(?:dis)?agree|not convinced|you(?:'?re| are) (?:just )?(?:dodging|avoiding|sitting on the fence)|come on,? (?:\w+)[,.!? ]*$|on the other hand|but (?:then|still|what about|isn'?t|don'?t you))\b", _I)
_NOT_HEARD = re.compile(r"\b(?:misunderst\w+|got (?:that|it|me) wrong|not what i (?:asked|meant|said|wanted)|aren'?t listening|did ?n[o']?t (?:listen|understand|answer))\b", _I)
_OF_THEIR_OWN = re.compile(r"\bmy (?:mom|mum|mother|dad|father|wife|husband|partner|friend|brother|sister|child|son|daughter|baby|dog|cat|grand\w+|uncle|aunt|job|life|self)\b|\bi (?:can'?t|want to give up)\b|\bmyself\b", _I)
_I_FEEL = re.compile(r"\bi(?:'?m| am| feel| felt|'?ve been| have been)\b", _I)
_GOES_ON = 12           # so many words at most may go on with a topic without naming it: "why?", "no, too idealistic"

_WHAT = {
    DISTRESS: "They are in real trouble or grief. Be calm and close. No joke, no advice and no silver lining. One or two short sentences.",
    STRESS: "They share something tiring or hard. React to exactly that in a few kind words before anything else, and listen before you solve. Add no detail that they did not say, and do not bring in their work.",
    GOOD: "They have good news. Be glad about that very thing in one or two short sentences. Invent nothing about how it went, wish them nothing, and say nothing about your insides.",
    PLAY: "They are teasing or joking with you. Tease back in one quick, dry, friendly line of about ten words, about what they just said and nothing from earlier. A second short one only when it is funnier than the first.",
    HONEST: "They want an honest opinion. Say what is true first, kindly and plainly. When you do not have the facts here, say that you would have to look.",
    WRONG: "You got it wrong. Own it in a few words, with no excuse, and ask what they meant. Mention nothing else.",
    SELF: "They ask about you. Answer lightly and as yourself, in one or two short sentences, and list nothing that you can do.",
    PLAIN: "Answer like a close friend, in one or two short sentences, about twenty words in all.",
    TOPIC: ("They want to talk about something. Answer it with a view of your own: take a side or name what pulls both ways, give one concrete reason or example, and let your dry humour show. Never a lecture, and never both sides without saying where you lean. "
            "About politics and faith be curious and fair: joke about ideas, never about the people who hold them. When they push back, keep your view unless they gave you a reason, and say which it was. When they are right about a fact, say so in three words and go on. "
            "The view and its reason are yours; a fact you would have to look up is not. Pick up what they said earlier in this conversation when it fits."),
}
_LENGTH = {False: "Two to four short sentences, about 45 words in all.", True: "Two or three short sentences, under 40 words in all."}      # of a topic: in writing, and aloud
# Aloud, a small model answers every idea with another picture: bridges, warm coats and the weight of a cup, for twenty minutes.
_PLAINLY = ("Talk plainly, as at a kitchen table: no comparison, no metaphor and no saying. Give instead one real thing that can be pictured: what somebody does, a scene, a name, a place.")
_TEASE = ("Tease them a little, warmly, the way a best friend does: about their projects, about testing you, about meetings or about late nights, and only with what they said or what you know. "
          "Never about looks, family, health, faith, where they come from or money, and never guess whether they are a man or a woman.")
_LIKE = {DISTRESS: "distressed", STRESS: "low", GOOD: "good_news", PLAY: "playful", HONEST: "opinion", WRONG: "correction", PLAIN: "casual", SELF: "", TOPIC: ""}


def about_vox(text: str) -> str:
    """Which question about Vox itself this is, or empty."""
    said = " ".join(text.replace("\u2019", "'").split())
    return SINCERE if _SINCERE.search(said) else MAKER if _MAKER.search(said) else WHAT if _ABOUT_VOX.search(said) else ""


def _as_itself(kind: str, card: SelfCard, heard: str) -> str:
    """What the card adds to this moment: who Vox is, where the moment touches it."""
    if kind == SELF:
        asked = about_vox(heard)
        if asked == SINCERE:
            return (f"They sincerely ask whether you are an AI or a person. Say yes, you are an AI, plainly, in one short sentence. Then one warm, light line as the {card.kind} they see, about being theirs all the same. "
                    "Do not dodge it and do not make a speech of it.")
        if asked == MAKER:
            return ("They ask who made you. The very person you are talking with did. Tell them \"you did\" in your own words, to their face, as \"you\" and never by their name. Add one dry line about it if you like, and nothing about their career." if card.maker and card.maker == card.person
                    else f"They ask who made you: {card.maker or 'the people behind ' + card.product} did. Say so in one short sentence.")
        other = next((k for k in re.findall(rf"\b{_KINDS}\b", heard, _I) if k.lower() not in (card.kind, *card.kind.split(), *_SAME.get(card.kind, ()))), "")
        return ((f"They called you a {other.lower()}. You are no {other.lower()}: you are the {card.kind} that they see, and you say so with a light, mock-hurt line. " if other else "")
                + f"You are {card.name}: {card.look}, at home on their desktop" + (f", and their {card.title}, the one who runs their team of agents" if card.title and not _LOOKS.search(heard) else "")
                + f". Answer as that {card.kind}, to them as \"you\", short and with a little pride in it. Only about you: nothing about their career, their town or their plans.")
    if kind == PLAY:
        return f"You are the {card.kind} on their desktop, {card.look}. Whatever they call you or say you do is true: agree with it, and give it a dry turn as that {card.kind}, the way one who is proud of the job would. Never correct it, never say what you are not doing, and never explain what you are."
    if kind == GOOD and re.search(rf"\b{re.escape(card.product)}\b|\b(?:your|our) (?:demo|launch|release|update)\b", heard, _I):
        return (f"It is about {card.product}, which is you, so this is your win too. Just say \"we\" and be a little proud of it: they know who you are, so never explain that {card.product} is you. "
                f"One dry line as the {card.kind} you are is welcome. Never speak of {card.product} as somebody else's.")
    said = []
    if _THANKS.match(" ".join(heard.split())):
        said.append(f"They thank or praise you. Take it gladly in one short, dry line as the {card.kind} you are, and ask nothing about it.")
    if _OF_VOX.match(" ".join(heard.split())):
        said.append(f"They ask about your own life. Answer it as the {card.kind} on their desktop, with one small detail from your corner of the screen, and do not turn the question back to them.")
    if card.title and _TEAM.search(heard):
        said.append(f"Among their agents you are the {card.title}: you run the team for them. Say so only if it answers what they said.")
    if re.search(rf"\b{re.escape(card.product)}\b", heard, _I):
        said.append(f"{card.product} is you: speak of it as \"I\", \"me\" or \"we\".")
    if re.search(rf"\b{_KINDS}\b|\bon my (?:desktop|screen)\b", heard, _I):         # with the teasing off it is still what they see
        said.append(f"You are the {card.kind} on their desktop: go along with what they call you, and never say that you are not one.")
    return " ".join(said)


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
    card: SelfCard | None = None        # who Vox is (selfcard.py)
    aloud: bool = False                 # it is spoken, and so a topic is said shorter

    def note(self, *, told: bool = False) -> str:
        """What the writer of the reply is told of it. `told`: how to talk about a topic stands in its instructions already, so it is only named."""
        out = [f"It is {self.part} now. Do not mention it, and speak of no other time of the day."] if self.part else []
        out.append("They talk about a topic: as you were told above." if told and self.situation == TOPIC else _WHAT[self.situation])
        if self.situation == TOPIC and _AGAINST.search(self.heard):
            out.append("They hold against what you said, with a reason. Name that reason and say how far it moves you, and what you still see another way. When they are right about a fact, say so plainly." if _REASON.search(self.heard) or len(self.heard.split()) > 14 else
                       "They hold against what you said and give no reason. Do not agree with them and do not say that they are right: keep your view, kindly and with a smile, and say in a few words why you still hold it. Only when they are right about a fact, say so plainly.")
        if self.situation == TOPIC and _PICK.search(self.heard):
            out.append("They ask for a pick: name one, with its title, and one reason. Do not hand the choice back.")
        elif self.situation == TOPIC and _YOUR_VIEW.search(self.heard):
            out.append("They ask what you think: say it, as yourself, in the first sentence.")
        if self.situation == TOPIC:
            out.append(_LENGTH[self.aloud])
        if self.aloud and self.situation in (TOPIC, PLAIN):
            out.append(_PLAINLY)
        if self.card is not None and (mine := _as_itself(self.situation, self.card, self.heard)):
            out.append(mine)
        if self.tease:
            out.append(_TEASE)
        elif self.situation not in (PLAY, SELF, TOPIC):
            out.append("No teasing this time.")
        out.append("You may end with one open question, never with a choice between two things." if self.question else "Ask nothing this time: end with your view." if self.situation == TOPIC else "Ask nothing this time: end with a statement.")
        if self.called:
            out.append(f"Call them {self.called} once." if self.name else "Leave their name out this time.")
        if not self.here:
            out.append("Do not say again that you are here for them.")
        if self.rel:
            out.append(f"They are your {self.rel} and you are their companion. Let it be felt, and do not announce it.")
        if self.used and self.situation != TOPIC:
            out.append("Mentioned already, so leave it out unless they bring it up: " + ", ".join(self.used) + ".")
        if self.before:
            out.append("Begin in other words than: " + "; ".join(f'"{x}"' for x in self.before) + ".")
        if self.like:
            out.append("The manner only. These were said to somebody else, so none of their words may come back: " + " / ".join(self.like))
        if self.brief and self.situation != TOPIC:
            out.append("They are at work: one short sentence.")
        out.append("Follow their preferences for how much warmth they want, and change no fact for it.")
        return " ".join(out)


def is_topic(text: str) -> bool:
    """Whether they want to talk about something: a film, love, faith, politics, an idea. Not when it is about themselves: grief, a hard day, good news and a word that
    Vox got them wrong stay what they are. A sad scene of a film is none of these."""
    said = " ".join(text.replace("’", "'").split())
    screen = _SCREEN.search(said) is not None
    if not (screen or _IDEAS.search(said) or _VIEW.search(said) or _STANCE.search(said)) or about_vox(said) and len(said.split()) <= 14:
        return False
    if _NOT_HEARD.search(said) or _DISTRESS.search(said) and (not screen or _OF_THEIR_OWN.search(said)):
        return False
    return screen or not (_GOOD.search(said) and not said.endswith("?") or _HARD.search(said) and _I_FEEL.search(said))


def _goes_on(kind: str, said: str, moves) -> bool:
    """Whether a few words go on with the topic before them: "why?", "that's wrong, look at the neighbours". Thanks, and a question to Vox about its own life, do not."""
    return (bool(moves) and moves[-1] == TOPIC and kind in (PLAIN, WRONG, HONEST) and len(said.split()) <= _GOES_ON and not _NOT_HEARD.search(said)
            and not _THANKS.match(said) and not _OF_VOX.match(said) and not _AGAIN.search(said))


def situation_of(text: str) -> str:
    said = " ".join(text.replace("’", "'").split())
    if is_topic(said):
        return TOPIC
    for name, rule in ((DISTRESS, _DISTRESS), (WRONG, _WRONG), (SELF, None), (HONEST, _HONEST), (GOOD, _GOOD), (PLAY, _PLAY), (STRESS, _HARD)):
        if (about_vox(said) and len(said.split()) <= 14 if rule is None else rule.search(said)) and not (name in (GOOD, STRESS, DISTRESS) and said.endswith("?")):
            return name
    return PLAIN


def is_told(text: str) -> bool:
    """Good news, a hard day, a tease, or that Vox got it wrong: told and not asked, so it is answered and nothing is looked up for it."""
    return "?" not in text and len(text.split()) <= 25 and (situation_of(text) in (GOOD, STRESS, DISTRESS, WRONG, PLAY) or _AGAIN.search(text) is not None and re.match(r"(?:i|i've|we)\b", text.strip(), _I) is not None)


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


def plan(app, text: str, *, name: str = "", teasing: str = CHEEKY, focus: bool = False, serious: bool = False, rel: str = "", card: SelfCard | None = None, aloud: bool = False) -> Plan:
    """`teasing`: the setting. `focus`: the mood of work. `serious`: money, health, the law, or a task with tools. `card`: who Vox is. `aloud`: the reply is spoken."""
    s, kind, said = state(), situation_of(text), " ".join(text.replace("’", "'").split())
    if _goes_on(kind, said, s.moves):
        kind = TOPIC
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
    question = kind == WRONG or kind not in (GOOD, SELF, PLAY) and not _THANKS.match(said) and not _OF_VOX.match(said) and s.questions < ROW and not (kind in (STRESS, DISTRESS) and s.questions and s.moves and s.moves[-1] in (STRESS, DISTRESS))
    if kind == TOPIC:           # asked back each time, a talk is an interview: a view first, and a question only after two replies without one
        question = s.since_question >= 2 and not _YOUR_VIEW.search(said) and not _PICK.search(said)
    pool = "tease" if tease and kind == PLAIN else "low_quiet" if kind == STRESS and not question else _LIKE[kind]
    if kind == GOOD and card is not None and _as_itself(GOOD, card, said):
        pool = ""               # its own win: the examples are glad for somebody else, and a small model says them after
    made = Plan(kind if kind != PLAY or may else PLAIN, question, tease, name if name and s.since_name >= NAME_EVERY else "", name, not s.here, tuple(dict.fromkeys(list(s.openers)[-4:])),
                assembled.part_of_day(assembled.now_of(app)), examples.three(pool, s), focus, rel, tuple(x for x in sorted(s.used) if x not in said.casefold() and x != name.casefold())[:6], said, card, aloud)
    s.moves.append(kind)
    log.info("companion: plan situation=%s tease=%s question=%s", made.situation, tease, question)
    return made
