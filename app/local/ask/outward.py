"""What of a message may go to the web by itself (VOX-GOL-010, privacy rule 11). Every way that searches the web asks here first.

    question_in(text)          the part that is a question which needs a source, and nothing that they say about themselves; "" when there is none
    aloud(text, ...)           the same for words that were spoken: a recognizer sets few marks, or wrong ones. What cannot be told apart does not go (turns/goes_out.py)
    made(request, query)       the search words that a model made in a background run: none that the request does not allow
    near(text)                 the question for a place near them, for the map and the web
    place(words)               a place or a subject that was cut out of a sentence, without a remark that runs on behind it
    words_for(text, ...)       what goes out as the question. A search that they asked for themselves goes with its own sentence; any other only with question_in
    needs(part)                why a question needs a source, as a code for the log, or ""

A remark needs no mark before it: "Find the nearest clinic I think I am pregnant" goes as "Find the nearest clinic" (to_its_end). Where it cannot be told where the question ends,
nothing goes, and who asked for a search is told so (UNCLEAR): an order to search is never dropped in silence.

A remark about themselves, a feeling, a greeting and a statement never go out, also when a question stands beside them: "My knee hurts. When does the
pharmacy open?" goes as "When does the pharmacy open?", and "When is a garden finished? I dislike mine" does not go at all. In doubt nothing goes. Who is
asked for a search ("look up ...", "find me flights to Lisbon", a pressed "yes") has a yes.

The model that makes the search words is given this and nothing else, so it cannot put into them what was left out. Rules alone, and no word goes to a log.
"""
from __future__ import annotations

import re

from app.local.ask import aims, nearby, seeks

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


UNCLEAR = "I didn't look that up, because I couldn't tell your question from the rest. Say just the question, and I'll search for it."
UNCLEAR_WRITTEN = "I didn't search for that, because I couldn't tell your question from the rest. Write just the question, and I'll look it up."

_VERB = r"(?:is|are|was|were|isn't|has|have|had|won't|can't|cannot|hurts?|feels?|felt|aches?|broke|died|left|stopped|keeps?|cries|cried|hates?|wants?|needs?|says?|said)"
# "Flights I can afford", "a recipe I could make tonight": of the thing that is looked for, and no remark. "I can hardly walk" is one.
_I_CAN_DO = re.compile(r"\b(?:i|we) (?:can|could) (?:afford|make|cook|bake|use|take|try|read|watch|eat|buy|reach|visit|learn|rent|book|play|wear|join|order|drink|bring|build|grow|do|(?:get|walk|go|drive|listen) to|stay (?:at|in))\b(?! (?:no|not|nothing|hardly|barely|any ?more)\b)", _I)
_ME = r"(?:i|i'm|i've|i'd|i'll|im|we|we're|we've|we'd|we'll|mine|ours)"
_REMARK = re.compile(rf"(?<=[\w?!'])[\s,.;:-]+(?=(?:(?:and|but|because|since|so|as|cause|cos|while|though) )?(?:(?P<me>{_ME})\b(?: (?P<next>\w+))?|(?:my|our) (?:[\w-]+ ){{1,2}}{_VERB}\b|(?P<so>(?:so|very|too|really|just|totally|feeling) (?:\w+ )?{_FEELS.pattern})))", _I)
# What a clause may hang on: then it belongs to the question. "Am I", "that I saw", "when the museum is open", "in the city has".
_HANGS_ON = frozenset("am is are was were do does did have has had can could should would will may might must shall that which who whom whose what when where why how whether if than whatever whenever"
                      " of in on at to for from with by about into near over under between among during without after before until till like as and or not think know believe feel say said mean guess hope sure".split())
# "A book I read", "the flight I booked": of the thing, or a remark. It cannot be told.
_OF_THE_THING = frozenset("read booked saw seen watched heard liked loved ordered bought mentioned visited want need like love wear use own had ate met found lost told showed sent wrote made played used asked talked".split())
_CLAUSE = re.compile(rf"(?<=[\w'] )(?P<who>(?:the|a|an|this|these|everything|everybody|everyone|someone|somebody|nobody|it|he|she|they|there|mom|mum|dad|grandma|grandpa)(?:'s)?) (?:(?!(?:that|which|who|whose|to|and|or)\b)[\w-]+ ){{0,2}}{_VERB}\b", _I)
_ORDER_VERB = re.compile(r"\b(?:search|google|research|look|find|check|investigate|read up|build|compare)\b", _I)
_POLITE = re.compile(r"^(?:\W|\b(?:can|could|would|will|you|please|just|quickly|yes|yeah|no|nope|ok|okay|then|and|also|now|let's|i|want|need|to|i'd|like|have|vox|hey|instead|rather|actually|not|that)\b)*$", _I)


def _before(said: str, at: int) -> list[str]:
    return re.findall(r"[\w']+", said[:at].lower())


def to_its_end(part: str) -> str:
    """A question or an order without the remark that runs on behind it. "" when it cannot be told where it ends, or when nothing of it is left."""
    said = part.replace("\u2019", "'")
    hidden = said
    for known in (_THAT_I_CAN, _I_CAN_DO, _AS_ANYBODY):
        hidden = known.sub(lambda m: re.sub(r"\w", "x", m[0]), hidden)
    end, order = len(said), _orders(said)
    for m in _REMARK.finditer(hidden):
        words = _before(hidden, m.start())
        if not words or m["so"] and not order:
            continue                        # "Why is everyone so tired?" asks for just that
        if words[-1] in _HANGS_ON and (words[-1] not in ("and", "or") or (m["me"] or "").lower() in ("mine", "ours")) or words[-1].endswith("n't"):
            continue
        if m["me"] and (m["next"] or "").lower() in _OF_THE_THING and not re.match(r"\s*[,.;:-]*\s*(?:and|but|because|since|so|as|cause|cos|while|though)\b", hidden[m.start():], _I):
            return ""
        end = m.start()
        break
    head = said[:end]
    for m in _CLAUSE.finditer(hidden[:end]):
        words = _before(hidden, m.start())
        if words and words[-1] not in _HANGS_ON and not words[-1].endswith("n't") and not {"how", "what", "which", "whose"} & set(words[-3:]):
            return ""
    if verb := _ORDER_VERB.search(head):
        before = head[:verb.start()]
        if not _POLITE.match(before) and not _asks(before.strip(" ,")) and _orders(head) and (personal(before) or _CLOSE.search(before) or _A_CLAUSE.search(before) or len(before.split()) > 1):
            return ""                       # "The baby cries search for a doctor online"
        if _orders(head) and not re.search(r"[^\W\d_]{3}", re.sub(r"\b(?:me|us|for|up|out|into|a|an|the|some|any|it|that|this|them|on|in|web|internet|online|please)\b", " ", head[verb.end():], flags=_I)) and end < len(said):
            return ""
    return head.strip(" ,;:-") if end < len(said) else part


def near(text: str, *, spoken: bool = False) -> str:
    """The sentence that asks for a place near them, without what stands or runs on beside it. "" when nothing of it may go: the map and the web are both asked with these words."""
    found = [p for p in _parts(text) if nearby.asks(p) is not None and not (spoken and beside(p) and not _orders(p))]
    return " ".join(q for p in found if (q := to_its_end(p)) and nearby.asks(q) is not None and (_orders(q) or not personal(_THAT_I_CAN.sub(" ", q))))


def question_in(text: str) -> str:
    asked = [p for p in _parts(text) if _asks(p)]
    return "" if any(personal(p) or to_its_end(p) != p for p in asked) else " ".join(p for p in asked if needs(p))       # one question on their own things, and the other one is likely of them too


def alone(text: str) -> bool:
    """Whether what goes out is one short question, which is its own search words."""
    return not asked_for(text) and (out := question_in(text)).count("?") <= 1 and 2 < len(out.split()) <= SHORT


def asked_for(text: str) -> str:
    """The sentence in which they ask for a search themselves, without what they say about themselves beside it, or ""."""
    return " ".join(q for p in _parts(text) if (_ORDERS.search(p) or aims.researches(p) and not personal(to_its_end(p) or p))
                    and (q := to_its_end(re.split(r"\s*(?:,\s*(?:i|because|since|as)\b|\b(?:because|since) (?:i|we|my|our)\b|\bso (?:that )?(?:i|we) (?:can|could)\b)", p, maxsplit=1, flags=_I)[0])))


def unclear(text: str) -> bool:
    """Whether they asked for a search, and it cannot be told what for. Then they are told: it is not left out in silence, and not answered from memory."""
    return not asked_for(text) and any(_orders(p) and not to_its_end(p) for p in _parts(text))


def worked_out(text: str) -> bool:
    """Whether something is to be worked out that names a thing of theirs: "compare my rent with others". It does not go out by itself: what they keep comes first, and the card asks."""
    return any(aims.researches(p) and not _ABOUT_THEM.match(p) for p in _parts(text))


def plain_question(text: str) -> str:
    """For a question of which a rule knows that the web answers it: without what they say about themselves."""
    return " ".join(p for p in _parts(text) if not personal(p) and to_its_end(p) == p)


# "Tell me how paper was invented", "recommend me one series": a question in the form of a wish. "Tell me that again" is none.
_WISHES = re.compile(r"^(?:(?:please|ok|okay|wait|no|yes|now|then|and)\W+)*(?:tell|show|give|read|recommend|suggest|name|teach|write|bring|describe|explain)\b(?! (?:me )?(?:that|this|it|so|again)\b)", _I)
# "Harbour museum opening hours": search words, and no sentence that tells something.
_ONLY_WORDS = re.compile(rf"^(?!(?:.* )?(?:{_VERB}|i|it|he|she|they|you|that's|this|that|does|did|do|will|would|no|yes|thanks|lol|haha|ha)\b)[^.!?]{{3,80}}$", _I)


def words_for(text: str, *, pressed: bool = False, goes_on: bool = False) -> str:
    """What goes out as the question, or "": then nothing goes. `pressed`: the option "look on the web", or a yes to it. `goes_on`: the last answer came from the web,
    so a short question that points back ("and in Porto?") may follow it."""
    if out := asked_for(text) or question_in(text):
        return out
    parts = [p for p in _parts(text) if _asks(p)]
    if pressed:                             # a yes to the question, and not to what was said beside it
        asked = [q for p in parts if (q := to_its_end(p))]
        return " ".join(q for q in asked if not personal(q)) or " ".join(asked) or " ".join(q for p in _parts(text) if (_orders(p) or _WISHES.match(p) or seeks.request(p)) and (q := to_its_end(p))) or (
            text.strip() if _ONLY_WORDS.match(text.strip()) and not personal(text) and not _CLOSE.search(text) else "")
    return " ".join(p for p in parts if not personal(p) and not _JUDGES.search(p) and len(p.split()) <= 8) if goes_on else ""


# ── words that were spoken ───────────────────────────────────────────────────

class Out(str):
    """Words that these rules let go. A way out that is given any other asks for them first (turns/background.py)."""


_LEAD = re.compile(r"^(?:(?:(?:do|can|could|would|will) you (?:please )?(?:know|tell me|remember|say)|(?:please )?tell me|i(?:'m| am) curious|any idea|do we know|have you heard)[\s,:]+)+", _I)
_SHOW = re.compile(r"^(?:(?:tell|show|give|read|get) (?:me |us )?(?:about |the |some |any )*|any |no )(?=(?:latest|newest|current|news|updates?|headlines|scores?|results?|weather|forecast|prices?|standings|polls)\b)", _I)
_NO = re.compile(r"^(?:no|nope|not that|wait|rather)\W+", _I)         # "No, search for office chairs"
# "Actually, make it office chairs": a search that runs is changed.
_CHANGES = re.compile(r"^(?:make (?:it|that)|try|use|only|just|rather|for|in|with|not)\b", _I)
# "Something that I can cook", "a recipe I could make": no word about themselves.
_THAT_I_CAN = re.compile(r"\b(?:that|which|something|anything|somewhere|anywhere|places?|one) (?:i|we) (?:can|could|should)\b(?!')", _I)
_TELLS = re.compile(r"\b(?:i|i'm|i've|i'd|i'll|im|we|we're|we've|we'll|myself|ourselves)\b", _I)
# Who belongs to them, said without "my".
_CLOSE = re.compile(r"\b(?:mom|mum|mommy|mummy|mama|dad|daddy|papa|grand(?:ma|pa)|the (?:baby|kids?|wife|husband)|the (?:children|boss|neighbou?rs?|landlord|doctor) (?:is|are|was|were|has|have|had|says?|said|keeps?|wants?|hates?|thinks?))\b", _I)
# A second clause that begins without a mark: "... the pharmacy open it is cold here".
_AND_THEN = re.compile(r"(?<=\w )(?:it|he|she|they|there|this|that)(?:'s| is| was| are| were| has| had| feels?| hurts?| keeps?) (?!(?:true|open|closed|called|legal|safe|possible)\b)", _I)
_LONGEST = 24                   # words without a mark between them: more than one thing was said
_CUT = re.compile(r"[\s,.;]+(?=(?:(?:and|but|because|since|so|as|cause) )?(?:i|i'm|i've|i'd|i'll|im|we|we're|we've|we'll|my|our|me)\b)", _I)
_A_CLAUSE = re.compile(r"\b(?:is|are|was|were|isn't|has|have|had|can't|cannot|won't|will|feels?|felt|hurts?|died|cries|keeps?|because|what|when|why|who)\b", _I)


def beside(part: str) -> bool:
    """Whether a sentence that was spoken holds something besides the question: about themselves, about somebody close, or a second clause."""
    said = _THAT_I_CAN.sub(" ", _AS_ANYBODY.sub(" ", part))
    return _THEMSELVES.search(said) is not None or _FEELS.search(said) is not None or _CLOSE.search(said) is not None or _AND_THEN.search(said) is not None or len(part.split()) > _LONGEST


def _orders(part: str) -> bool:
    bare = _NO.sub("", part)
    return _ORDERS.search(bare) is not None or aims.researches(bare)


def _spoken(text: str) -> list[tuple[str, bool]]:
    """(a part, whether it asks or orders from its first word). "My tooth hurts when does the pharmacy open" begins with neither: it cannot be told apart."""
    found = []
    for part in _parts(text):
        if not (bare := _LEAD.sub("", f"{part.rstrip(' ?!.')} ").strip()):
            continue                                # "Do you remember?" alone asks for nothing
        bare += part[len(part.rstrip(" ?!.")):]
        found.append((bare, bool(_OPENS.match(bare) or _EXPLAINS.match(bare) or _SHOW.match(part) or _orders(bare))))
    return found


def aloud(text: str, *, yes: bool = False, known: bool = False, goes_on: bool = False) -> Out:
    """What goes out of words that were spoken, or "". `yes`: they were asked whether to look this up, and said yes. `known`: a rule knows that the web answers it.
    `goes_on`: a short question that goes on with an answer from the web ("and in Porto?")."""
    parts = _spoken(text)
    if any(part.rstrip(" !.").endswith("?") and beside(part) for part, _ in parts):         # one question on their own things, and the other one is likely of them too
        return Out()
    out = []
    for part, asks in parts:
        if asks and _orders(part):                  # "find my flight": a search that they ask for is a yes, also with "my", and ends where a remark begins
            if len(part.split()) <= _LONGEST and (said := to_its_end(part)):
                out.append(said)
            continue
        if not asks or _TELLS.search(_THAT_I_CAN.sub(" ", _AS_ANYBODY.sub(" ", part))):
            continue
        if beside(part):
            continue
        if (known or needs(part) or _NOW.search(part) or yes and not (_POINTS.search(part) and len(part.split()) <= 6)):      # "is that normal?": what "that" is stays here
            out.append(part)
        elif goes_on and len(part.split()) <= 8:
            out.append(part)
    if not out and goes_on and not beside(text) and len(text.split()) <= 8 and re.match(r"^(?:and|what about|how about)\b", text.strip(), _I):
        out = [text.strip()]
    return Out(" ".join(out))


_SMALL = frozenset("the and for with from that this what when where which who how are was were does did can about into near best new latest current today".split())


def made(request: str, query: str) -> str:
    """The search words that a model made for a background run, when each of them stands in what the request lets go. Else the question itself, or ""."""
    may = aloud(request, yes=True) if beside(request) else request
    asked = {w[:5] for w in re.findall(r"[a-z0-9]{3,}", may.lower())}
    return query if may and all(w[:5] in asked or w in _SMALL or w.isdigit() for w in re.findall(r"[a-z0-9]{3,}", query.lower())) else may


def orders(text: str) -> bool:
    """Whether somebody asks for a search, whatever else is said."""
    return any(_orders(part) for part, _ in _spoken(text))


def changes(text: str) -> Out:
    """The words that change a search which runs: a question or an order as ever, or "make it office chairs" when nothing else is in it."""
    return aloud(text) or Out(text.strip() if _CHANGES.match(text.strip()) and not beside(text) else "")


def place(words: str) -> str:
    """ "Lisbon I feel so tired" is Lisbon. "" when it cannot be told where the place ends: "Lisbon the baby is sick"."""
    said = words.replace("\u2019", "'").strip()
    own = m[0] if (m := re.match(r"(?:my|our) ", said, _I)) else ""             # "my office": a place that they saved
    head = _CUT.split(said[len(own):], maxsplit=1)[0].strip(" ,.;")
    return "" if not head or beside(head) or _A_CLAUSE.search(head) else own + head
