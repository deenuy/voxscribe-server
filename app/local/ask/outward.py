"""What of a message may go to the web by itself (VOX-GOL-010, privacy rule 11). Every way that searches the web asks here first.

    question_in(text)          the part that is a question which needs a source, and nothing that they say about themselves; "" when there is none
    words_for(text, ...)       what goes out as the question. A search that they asked for themselves goes with its own sentence; any other only with question_in
    needs(part)                why a question needs a source, as a code for the log, or ""

A remark about themselves, a feeling, a greeting and a statement never go out, also when a question stands beside them: "My knee hurts. When does the
pharmacy open?" goes as "When does the pharmacy open?", and "When is a garden finished? I dislike mine" does not go at all. In doubt nothing goes. Who is
asked for a search ("look up ...", "find me flights to Lisbon", a pressed "yes") has a yes.

The model that makes the search words is given this and nothing else, so it cannot put into them what was left out. Rules alone, and no word goes to a log.
"""
from __future__ import annotations

import re

from app.local.ask import aims, seeks

_I = re.IGNORECASE
SHORT = 16                      # words
_PARTS = re.compile(r"(?<=[.!?;])\s+|\n+|(?:,|\s+-)\s+(?=(?:and |but |so )?(?:who|whom|whose|what|which|when|where|why|how|is|are|was|were|does|do|did|can|could|has|have)\b)", _I)
# About themselves. "How do I descale a kettle?" asks as anybody would.
_AS_ANYBODY = re.compile(r"\b(?:(?:how|where|which \w+) (?:do|can|could|should|would|must)|(?:what|when) (?:can|should|must)) (?:i|we)\b|\b(?:tell|show|give|find|build|make|explain to) (?:me|us)\b|\bnear (?:me|us)\b", _I)
_THEMSELVES = re.compile(r"\b(?:i|i'm|i've|i'd|i'll|im|me|my|mine|myself|we|we're|we've|we'll|us|our|ours|ourselves)\b", _I)
_FEELS = re.compile(r"\b(?:feel(?:s|ing)?|felt|sad|lonely|alone|tired|exhausted|stress\w*|anxi\w+|depress\w+|worr(?:y|ied)|afraid|scared|ashamed|guilty|jealous|hurts?|cry(?:ing)?|cried|asleep|sleep(?:less|ing)?|insomnia|burn(?:ed|t)? ?out|overwhelm\w*|behind|miss(?:es|ing)? (?:him|her|them)|heartbr\w+"
                    r"|divorc\w+|break(?:ing)? up|broke up|pregnan\w+|sick|ill|in pain|fever|drunk)\b", _I)
# An order to search, at the head of a sentence or with the place named. "I am searching for the right colour" is none.
_ORDERS = re.compile(r"^(?:(?:can|could|would|will) you (?:please |just |quickly )?|please |just |i want you to |i'd like you to |let's |yes,? )*(?:search|google|research|look (?:it |this |that |them )?up|look (?:for|into)|find(?: me| out)?|investigate|read up on)\b"
                     r"|^(?!(?:i|we|my|our|he|she|they)\b).*\b(?:(?:search|check|look|find) .{0,40}(?:on the (?:web|internet)|online)|google (?:it|that|this|for))\b", _I)
_ABOUT_THEM = re.compile(r"^(?:i|i'm|i've|i'd|we|we're|my|our)\b", _I)
_OPENS = re.compile(r"^(?:and |but |so |or |then |also )?(?:(?:in|on|at|from|for) (?=what|which))?(?:who|whom|whose|what|which|when|where|why|how|is|are|was|were|does|do|did|can|could|has|have|will)(?:'s|'re)?\b", _I)
# "In <a series>, what does the captain teach?": the name belongs to the question.
_IN_A_WORK = re.compile(r"(?<![\w,])((?-i:In) (?-i:[A-Z])[\w' ]{1,40}), ((?:who|what|which|when|where|how|why) [^?.!]{3,120})\?", _I)
_FILLER = re.compile(r"^(?:(?:hey|hi|hello|ok|okay|so|well|oh|ah|haha|ha|lol|hmm|now|then|and|but|also|please|vox|wait|sorry|by the way|i(?:'d| would) (?:like|love) to know|i wonder|quick question|one more thing|good (?:morning|afternoon|evening|night))[\s,:!.]+)+", _I)
# Of now, or exact.
_NOW = re.compile(r"^(?:on |at )?(?:what|which) (?:day|date|weekday|time)\b|\brecipes? for\b|\bminimum wage\b|\b(?:news|headlines|weather|forecast|scores?|standings|stock|share price|exchange rate|prices?|how much (?:is|are|does|do)|what (?:does|do|did|will|would) .{2,40} costs?|polls|latest|newest|showtimes?|timetable|opening hours|release date|in (?:theatres?|theaters?|cinemas?)|out (?:yet|now)"
                  r"|(?:open|closed|available|streaming|showing|playing) (?:now|today|tonight|tomorrow|on|at|in)|new (?:movies|films|series|releases?|episodes?)(?: .{0,30})?(?:this|next) (?:week|month|weekend))\b", _I)
_EXPLAINS = re.compile(r"^(?:can you |could you |please )*(?:explain|describe|define|compare|translate|convert|calculate|summari[sz]e|outline) (?!it\b|that\b|this\b|me\b|you\b|your\b)\S", _I)
_WHAT_IS = re.compile(r"^what(?:'s| is| are| was| were| does| do) (?:an? |the )?[\w' .-]{2,70}?(?: (?:mean|do|stand for))?\W*$", _I)
_ABSTRACT = re.compile(r"\b(?:love|life|happiness|success|friendship|marriage|trust|luck|peace|beauty|courage|freedom|truth|wisdom|respect|loyalty|forgiveness|art|failure|ambition|loneliness|silence|joy|hope|fear|death|god|faith|karma|soul|home|enough|normal|money|time|honou?r|kindness|patience|jealousy"
                       r"|the point|meaning|secret|sense|matter|wrong|up|new|next|better|best|worse|worst|more|good|bad|funny|romantic|that|this|it|he|she|they|you|your)\b", _I)
_CHECKED = re.compile(r"^(?:is|are) there (?:an?|any)\b|^(?:is|are|was|were|does|did|has|have) (?:the )?(?-i:[A-Z])[\w'-]+\b|^(?:can|do|does) .{2,40}\b(?:eat|contain|sell|accept|allow|ship to|need an? (?:visa|licen[cs]e|permit))\b|^which (?!(?:people|ones|friends|sides|ways)\b)[a-z]+s (?!(?:do|did|would|should|can|have|are|were) (?:you|we|i)\b)[a-z]+ \w+|^when (?:do|does|will) .{2,40}\bgo (?:back|forward)\b|^(?:is|are) .{2,60}\b(?:legal|illegal|allowed|poisonous|toxic|safe to|open on|closed on|on netflix|vegan|vegetarian|gluten)\b", _I)
_JUDGES = re.compile(r"\b(?:should|ought|better|best|worse|worst|worth|overrated|underrated|right or wrong|fair|unfair|deserve\w*|to blame|at fault|responsible (?:when|if)|enough|too (?:much|many|old|late|young))\b|\b\w+,? or (?:only |just |rather |of |for |the |an? )*\w+", _I)
_THINGS = re.compile(r"\b(?:phones?|laptops?|computers?|cars?|tvs?|cameras?|headphones|hotels?|restaurants?|cafes?|flights?|airlines?|visas?|insurance|banks?|mortgages?|doctors?|dentists?|schools?|universit\w+|apps?|software|databases?|frameworks?|librar(?:y|ies)|courses?|gyms?|plumbers?|vacuums?|printers?|routers?|places? (?:to|for)|under \$?\d+)\b", _I)

_WEATHER = re.compile(r"^(?:will|is|does|did) it (?:going to |gonna )?(?:be )?(?:rain|snow|hail|storm|sunny|windy|warm|cold|hot|freez|thunder)\w*\b", _I)
_HOW = re.compile(r"^how (?:do|does|did) (?!(?:we|i|you)\b)\w+", _I)
_WHY = re.compile(r"^why (?:is|are|does|do|did|was|were) (?:the|an?) (?!(?:\w+ )?(?:boss|man|men|woman|women|people|world|life|ending|finale|film|movie|series|show|hero|villain|story|team|day|night|chat|bear)\b)\w+", _I)
# "What does it cost?" alone: what it points to was said elsewhere, and is not told to a search.
_POINTS = re.compile(r"\b(?:it|he|she|they|him|her|them|this|that|these|those|one|ones)\b", _I)
# A question of life and taste, which no source answers: people and what they do and feel in general, a choice between two, what somebody should do, a tip for the evening.
_PEOPLE = r"(?:people|we|humans?|men|women|parents|fathers|mothers|kids|children|friends|bosses|managers|couples|everybody|everyone|nobody|somebody|somebody|a (?:person|man|woman|friend|parent|boss|leader|couple|child))"
_OF_LIFE = re.compile(rf"^(?:and |but |so )?(?:why|when|how) (?:is|are|does|do|don't|can't|can|should|would) (?:old |young |new |good |bad |busy |great )?{_PEOPLE}\b|^(?:can|could|does|do|is|are|should|must|will|would) (?:{_PEOPLE}|love|money|ambition|happiness|success|honesty|luck|life|a (?:good|bad|busy|quiet|long|happy) \w+|an? (?:[\w-]+ )?(?:relationship|marriage|friendship|family))\b"
                      r"|^(?:would|could|should|might) (?:he|she|they|it|a|an|the|you) \b|^what makes? (?:an?|the|people|us|somebody)\b|^what is more \w+|^(?:what|which) (?:one )?(?:should|would|could|do) (?:i|we|you) (?:start|watch|binge|do|try|cook|eat|drink|play|listen|pick|choose|say|talk|take)\b"
                      r"|^(?:name|recommend|suggest|pick|choose|give me|tell me) (?:me )?(?:one|an?|some|another|something) (?:[\w'-]+ ){0,3}?(?:series|shows?|films?|movies?|comed(?:y|ies)|songs?|topics?|words?|habits?|ideas?|dish|dessert|jokes?|quotes?|poems?|stor(?:y|ies)|hobby|games?|reasons?|examples?|thoughts?|tips?|questions?|rules?|lines?|drinks?|snacks?)\b"
                      r"|^(?:when|what) is enough\b|^what now\W*$|\b(?:where|how|when) would (?:i|we|you) (?:be|feel|live)\b|^how (?:many|much|long|old|far) .{2,60}\b(?:need|should|enough)\b|^what(?:'s| is) (?:the (?:meaning|point|secret|purpose) of )?(?:love|life|happiness|success|friendship|home|freedom|courage|wisdom|trust|beauty|work|normal)\W*$|^who (?:says|feels|deserves|loves|cooks|pays|decides|suffers|apologi[sz]es|should|would)\b", _I)


def view(text: str) -> bool:
    """Whether it asks for a view or speaks of themselves, with nothing beside it that needs a source: it is answered in conversation."""
    if question_in(text) or asked_for(text):
        return False
    whole = [_FILLER.sub("", x.strip()) for x in re.split(r"(?<=[.!?;])\s+|\n+", text.replace("\u2019", "'")) if x.strip()]
    asked = [x for x in whole if x and (_OF_LIFE.search(x) or any(_asks(p) for p in _parts(x)))]
    told = any(x not in asked and (_ABOUT_THEM.match(x) or _FEELS.search(x)) for x in whole)      # "Anybody there? I baked a pie."
    return bool(asked) and all(told and len(x.split()) <= 3 or any(_FEELS.search(p) or _OF_LIFE.search(p) for p in (x, *_parts(x))) or _JUDGES.search(x) and not _THINGS.search(x) for x in asked)


def _parts(text: str) -> list[str]:
    said = " ".join(text.replace("\u2019", "'").split(" "))
    said = _IN_A_WORK.sub(lambda m: f"{m[2]} {m[1][0].lower()}{m[1][1:]}?", said)
    return [p for raw in _PARTS.split(said) if (p := _FILLER.sub("", raw.strip()).strip())]


def personal(part: str) -> bool:
    """Whether it says something about themselves, or how somebody feels."""
    return _THEMSELVES.search(_AS_ANYBODY.sub(" ", part)) is not None or _FEELS.search(part) is not None


def needs(part: str) -> str:
    """Why this question needs a source: a fact, something of now, how a thing is done or works, what a thing is. Not a view, and in doubt nothing."""
    if _WEATHER.match(part):
        return "now"
    if _POINTS.search(part) and len(part.split()) <= 6 and re.search(r"(?<=\s)[A-Z]\w+", part) is None:
        return ""
    if seeks.fact(part):
        return "fact"
    if _NOW.search(part):
        return "now"
    if _JUDGES.search(part):
        return "choice" if _THINGS.search(part) else ""        # "which laptop is best for ...": a market knows it, and no friend
    if seeks.how(part) or _HOW.match(part) and not _OF_LIFE.search(part) and not _ABSTRACT.search(part):
        return "how"
    if _EXPLAINS.match(part):
        return "explain"
    if _WHY.match(part):
        return "why"
    if _CHECKED.search(part):
        return "check"
    return "what" if _WHAT_IS.match(part) and not _ABSTRACT.search(part) else ""


def _asks(part: str) -> bool:
    return part.rstrip(" !.").endswith("?") or _OPENS.match(part) is not None or _EXPLAINS.match(part) is not None


def exact(text: str) -> bool:
    """Whether it asks for a fact or for something of now: a reply from memory would be a guess, also in the middle of a talk."""
    asked = [p for p in _parts(text) if _asks(p)]
    return any(needs(p) in ("fact", "now") for p in asked) and not any(personal(p) for p in asked)


def question_in(text: str) -> str:
    asked = [p for p in _parts(text) if _asks(p)]
    return "" if any(personal(p) for p in asked) else " ".join(p for p in asked if needs(p))       # one question on their own things, and the other one is likely of them too


def alone(text: str) -> bool:
    """Whether what goes out is one short question, which is its own search words."""
    return not asked_for(text) and (out := question_in(text)).count("?") <= 1 and 2 < len(out.split()) <= SHORT


def asked_for(text: str) -> str:
    """The sentence in which they ask for a search themselves, without what they say about themselves beside it, or ""."""
    return " ".join(re.split(r"\s*(?:,\s*(?:i|because|since|as)\b|\b(?:because|since) (?:i|we|my|our)\b|\bso (?:that )?(?:i|we) (?:can|could)\b)", p, maxsplit=1, flags=_I)[0] for p in _parts(text) if _ORDERS.search(p) or aims.researches(p) and not personal(p))


def worked_out(text: str) -> bool:
    """Whether something is to be worked out that names a thing of theirs: "compare my rent with others". It does not go out by itself: what they keep comes first, and the card asks."""
    return any(aims.researches(p) and not _ABOUT_THEM.match(p) for p in _parts(text))


def plain_question(text: str) -> str:
    """For a question of which a rule knows that the web answers it: without what they say about themselves."""
    return " ".join(p for p in _parts(text) if not personal(p))


def words_for(text: str, *, pressed: bool = False, goes_on: bool = False) -> str:
    """What goes out as the question, or "": then nothing goes. `pressed`: the option "look on the web", or a yes to it. `goes_on`: the last answer came from the web,
    so a short question that points back ("and in Porto?") may follow it."""
    if out := asked_for(text) or question_in(text):
        return out
    parts = [p for p in _parts(text) if _asks(p)]
    if pressed:
        return " ".join(p for p in parts if not personal(p)) or " ".join(parts) or text.strip()
    return " ".join(p for p in parts if not personal(p) and not _JUDGES.search(p) and len(p.split()) <= 8) if goes_on else ""
