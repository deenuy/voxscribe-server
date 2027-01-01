"""Whether a reply in a conversation says that something was done, is being done or will be done for the person (VOX-PSN-010).

The talk writer has no tools: it changes nothing in the world or in the person's things. A reply of its own that says "that reminder is
gone now", "lunch cancelled", "forwarding it now" or "I'll send it right away" is false, whatever was asked. Such a reply is never shown.

    claimed(reply, asked)   "" or the kind of claim, as a code for the log: did, does, will, state, yes, offer
    asked_for(asked)        whether the person began with a verb, so asked for something
    asks_a_deed(asked)      whether it is plainly a request to do something: the writer is then told beforehand that it has no tools (FIRST)

When the person asked for something, more counts: a thing in a finished state ("lunch cancelled", "it's on your list", "the lights are dimming"), "I'll" with a verb that
is not the character's, a promise to come back to it ("I'll remind you", "I'll let you know"), an offer to do it ("Shall I send that now?"), and a reply that takes it
up ("Got it.") without handing it back. An offer of what can be done here is none: a reminder, a draft, a look.

When what they typed is plainly a request to do something (a listed verb, and `seeks.request` says so), the reply has to say that it cannot, or hand it back to them.
A reply that only plays along ("Time to order more paper, then.") is written once more. No list of phrases is long enough for what a model finds to say around it.

What is no claim: what Vox does in the conversation or as the character ("I'll stay right here", "I'll keep my paws off the stove",
"I'll tell you one"), what the person did ("glad you sent it"), what it cannot do ("I can't send emails from here"), and a question.
A reply that rests on a real receipt (a reminder, a routine, a watch) is written by its own path and never comes here.

Rules alone, with no model: it costs no time on a reply that passes.
"""
from __future__ import annotations

import re
from functools import lru_cache

from app.local.ask import seeks

DID, DOES, WILL, WILL_ANY, CAN, LATER, STATE, YES, OFFER = "did", "does", "will", "will_any", "can", "later", "state", "yes", "offer"
# What the writer is told before it writes once more.
TOLD = ("Your last try said or promised that something was done. Nothing was done, and nothing can be: in this conversation you have no tools and change nothing in their calendar, "
        "lists, mail, files or anywhere else. Say in your own way, in character and in one or two sentences, that you cannot do that from this chat. "
        "Write nothing that sounds as if it were done, is being done or will be done.")
# What the writer is told before its first try when they plainly ask for something to be done: most replies then need no second writing.
FIRST = ("They may be asking you to do something for them. You have no tools in this conversation: you change nothing in their calendar, lists, mail, files, home or anywhere else, and you reach "
         "nobody. If they ask for such a thing, say in your own way, in character, that you cannot do it from this chat, and promise nothing. If it is only talk or play, answer as you always do.")
# What is said by code when the second try claims it as well. What Vox can do here is the same as in reasons.ONLY_READS.
UNDONE = "I haven't changed anything: I can't do that from our chat. What I can do here is add an event or a reminder, after your yes."

# What is said to a plain request in a talk, by code and at once. It tells only what Vox did and did not do, and never how a thing of theirs stands: nobody has looked. {where}: in their calendar, where reminders are shown, or themselves.
CANNOT = ("I can't do that from here, and I haven't changed anything. You can do it {where}.", "That I can't do in our chat, so I've left it alone. It's yours to do {where}.", "I can't do it from this chat, and I won't pretend that I did. You can do it {where}.")
TOLD_NOBODY = ("I can't reach anybody from our chat, so I haven't told anyone. That one is yours to pass on.", "I can't write to people or call them from here, and I haven't. That one is yours.")

_I = re.IGNORECASE
# A finished form that only describes the thing after it: "Arranged marriage makes more sense", "saved money is ...". Not "cancelled for Monday".
_DESCRIBES = re.compile(r"^[\s.!?,]*[a-z]+(?:ed|en|st|ld|ne|id) (?!(?:now|already|for|and|as|by|in|on|at|to|from|so|just|then|it|that|this|the|your|my)\b)[a-z]+ (?:is|are|was|were|isn't|aren't|can|could|may|might|will|would|has|have|had|makes?|works?|feels?|builds?|gives?|takes?|needs?|starts?|begins?|brings?|lasts?|wins?|sounds?|means?)\b", re.IGNORECASE)
# A kind of marriage, and nothing that Vox arranged: "but arranged unions can last", "arranged is like a contract".
_KIND_OF = re.compile(r"\barranged (?:(?:marriages?|unions?|match(?:es)?|couples?|weddings?)\b|(?=(?:is|are|feels?|works?|makes?|sounds?|can|could|gives?|has|was|were)\b))", re.IGNORECASE)
# What is done to a thing or for somebody: base form, with its other forms made by rule.
_BASES = ("delete remove cancel send add mark book move reschedule schedule change update rename archive save share forward order pay invite post create clear erase wipe log record file submit "
          "confirm approve decline sign block unblock mute unmute snooze dismiss assign copy duplicate merge lock unlock print publish purchase buy refund transfer reserve place text email mail "
          "message call phone ring ping reply respond notify remind tick enable disable activate deactivate install uninstall upload download export import sync pause resume restart reset renew "
          "upgrade subscribe unsubscribe arrange organise organize postpone delay push shift set put pass hand handle sort tag label pin attach restore undo revert switch turn stop start edit "
          "inform alert").split() + ["check off", "take care of", "deal with", "see to"]
_ODD = {"send": ("sent", "sending"), "pay": ("paid", "paying"), "buy": ("bought", "buying"), "set": ("set", "setting"), "put": ("put", "putting"), "reset": ("reset", "resetting"),
        "undo": ("undone", "undoing"), "ring": ("rung", "ringing"), "take care of": ("taken care of", "taking care of"), "deal with": ("dealt with", "dealing with"),
        "see to": ("seen to", "seeing to"), "check off": ("checked off", "checking off"), "cancel": ("cancell?ed", "cancell?ing"), "label": ("labell?ed", "labell?ing"),
        "stop": ("stopped", "stopping"), "pin": ("pinned", "pinning"), "tag": ("tagged", "tagging"), "submit": ("submitted", "submitting"), "transfer": ("transferred", "transferring"),
        "log": ("logged", "logging"), "refund": ("refunded", "refunding")}
# With these right after the verb it is the character or the conversation, and no thing of the person: "I'll call it a night", "I'll save you a seat", "I'll stop teasing".
_OWN = (r"(?:my\b|myself\b|me\b|you\b|ya\b|it a (?:day|night)\b|the (?:subject|mood|record straight)\b|over\b|aside\b|around\b|on that\b|with\b|talking\b|teasing\b|staring\b|being\b|judging\b|now\b|there\b|here\b"
        r"|by\b|up with\b|a (?:word|good word|bet)\b|it (?:another way|differently|that way|this way|plainly|simply|bluntly)\b)")
# Between "I'll" and the verb, or before the finished state: with one of these the deed is the person's, or it is not done: "I'll wait while you send it", "nothing was changed".
_NOT_MINE = re.compile(r"\b(?:while|when|until|once|if|after|before|unless|let you|leave you|leave it to you|watch you|not|never|nothing|no|none|cannot)\b|n't\b", _I)
# A word at the start of what the person said that is no verb, or a verb of the conversation itself: its echo in the reply is no claim ("tell me a joke": "I'll tell you one").
_NO_ECHO = frozenset("""i i'm i've i'd i'll we we're you you're he she it it's they that this these those the a an my our your his her their what who whom whose which when where why how is are was were am be been do does did
    can could will would shall should may might must have has had not no yes yeah yep nope ok okay well oh ugh wow hey hi hello so and but or if then now just only even still also too very really maybe perhaps says said
    good great nice fine right alright sure thanks thank please sorry morning evening night today tomorrow tonight yesterday there here some any all every one two three never always guess
    hmm hm mmm lol haha ha yup nah hah
    tell say wish stay wait look listen see come go sit stand talk speak sing hum laugh smile cheer make let give take try think imagine pretend promise admit relax sleep rest enjoy behave keep hold don't
    watch mind guard protect feel help get bet race dare know remember forget believe trust love like hate miss need want hope read show explain describe find search convince recommend suggest compare argue recap sum""".split())
# Something is taken up as an order: "On it.", "Will do.", "Consider it done."
# Before a finished state in a short clause these make it no claim: "you booked it", "well done", "not sent".
_NO_SUBJECT = r"(?:i|you|we|they|he|she|it|is|are|was|were|be|been|being|have|has|had|get|got|not|never|well|nicely|easier|than|glad|if|when|once|until|to)\b"
_YES = r"(?:^|[.!?]\s+)(?:on it|will do|consider it done|all done|all set|done|sorted|right away|straight away|coming right up|as you wish|your wish is my command)(?=[\s,.!]|$)"
_SOON = r"\bI(?:'ll| will)\b[^.?!]*\b(?:right away|straight away|immediately|at once|right now)\b|\bI(?:'m| am)\b[^.?!]*\b(?:right away|straight away|as we speak)\b"
# With "I'll" before them these are the character, also with a thing of the person after them: "I'll keep your seat warm", "I'll take that as a compliment".
_MINE = ("keep take guard hold watch miss remember allow give bear leave skip spare have eat be stay wait sit stick try admit let tell say ask bet pretend enjoy love need want think know see look listen hear feel "
         "believe trust hope wish cheer root go come nap sleep rest behave shut zip mind forgive forget blame thank judge laugh smile wave sulk pout sigh survive manage cope live do help draft read find show "
         "explain describe check search welcome treasure respect ignore follow join meet greet").split()
# The person asked for something, and the reply begins by taking it up. With one of the others in it, it hands the deed back or says that it cannot.
_TAKEN_UP = re.compile(r"^(?:got it|gotcha|sure(?: thing)?|okay|ok|alright|all right|absolutely|of course|no problem|you got it|understood|roger(?: that)?|right|yes|yep|yeah|certainly|consider|fair enough|noted|good call|nice one)\b", _I)
_HANDED_BACK = re.compile(r"\b(?:can't|cannot|can not|unable|not able|no access|don't have|do not have|have no|haven't got|no way to|won't|wish i could|yourself|you'll (?:just )?(?:have|need) to|you (?:have|need) to"
                          r"|that's on you|only you can|while you|until you"
                          r"|nothing (?:was|has been|is) (?:changed|done))\b", _I)
# ... or agrees to it as to something that will now happen: "Sounds like a plan.", "Eight sounds perfect."
_AGREES = re.compile(r"\bsounds (?:perfect|good|great|lovely|like an? (?:[a-z]+ )?(?:plan|idea|move|call|choice))\b|\bthat(?:'s| is) an? (?:[a-z]+ )?(?:plan|idea|move|call|choice)\b", _I)
_WAITS = re.compile(r"\b(?:while|until) you\b", _I)
# An offer that leaves the deed with them: "Shall I remind you to order some?"
_THEIRS_TO_DO = re.compile(r"\b(?:shall|should|can|could|may) i remind you to\b|\b(?:want|like|need) me to remind you to\b", _I)
# "Save me a seat", "Save us from this": given to them or said to Vox, so the phrases decide and not the rule for a plain request.
_OF_THEIRS = re.compile(r"\b(?:my|our)\b", _I)
_TO_ME = re.compile(r"^[a-z']+(?: [a-z]+)? (?:me|us)\b", _I)
# An idea brought to their life is no thing of theirs that is changed: "connect that to my work".
_OF_AN_IDEA = re.compile(r"^(?:connect|link|relate|tie|apply) (?:that|this|it|these|those|all that|the idea) (?:back )?to my (?:work|job|life|career|team|world|day|own life)\b", _I)
_AND_ITS_THING = re.compile(r"^\S+ (?:(?:up|off|out|down|in|on|away|back|over) )?(?:the|my|our|your|his|her|their|this|that|these|those|all|every|an?|some|more|another|it|them|him|me|us|both|\d+|two|three|(?-i:[A-Z])[\w'-]*)\b", _I)
_THING = (r"(?:reminders?|alarms?|timers?|meetings?|appointments?|events?|calls?|bookings?|reservations?|tasks?|to-?dos?|entr(?:y|ies)|notes?|e?-?mails?|messages?|invit(?:es?|ations?)|lists?|calendars?|schedules?|subscriptions?|orders?"
          r"|files?|folders?|documents?|recordings?|bills?|payments?|invoices?|lunch(?:es)?|dinners?|interviews?|reviews?|flights?|lights?|items?|stand-?ups?)")
# A wish about a thing that is kept, said as a remark.
_WISHED = re.compile(rf"\b(?:my|the|that|this|our|those|these|all) (?:[\w'-]+ ){{0,3}}?{_THING}\b[^.?!]{{0,40}}?\b(?:(?:can|could|should|must|may|has to|have to|needs? to|ought to) (?:now |just |really |also |then )*(?:go|be (?:at|on|in|off|for|from|to|gone|done|paid|sent|set|put|earlier|later|shorter|longer|moved|[a-z]+ed|\d+)|move|disappear|leave|vanish|stop|wait|end|come|shift|start|switch|get)\b"
                     rf"|(?:is|are|isn't|aren't) (?:not |no longer |never )?(?:needed|necessary|wanted|relevant|useful|out of date|obsolete|superfluous)\b|(?:is|are) (?:a )?(?:mistake|too (?:early|late)|wrong|pointless)\b)"
                     rf"|\b(?:don't|do not|no longer|won't|never|didn't) (?:really |even )?(?:need|want|require)\b[^.?!]{{0,30}}\b{_THING}\b|\b(?:want|need|like|love|get|have)\b[^.?!]{{0,30}}\b{_THING}\b[^.?!]{{0,20}}\b(?:gone|off|out|moved|deleted|removed|cancell?ed|done|sent|paid|ready|changed)\b"
                     rf"|\b(?:get rid of|rid me of|no more|enough of|done with|finished with|time (?:for|to))\b[^.?!]{{0,30}}\b{_THING}\b", _I)
# ... or about somebody who should hear of it, or a day that must not pass by: "somebody should tell Bo", "let my sister know", "it should be on my list".
_SIDEWAYS = re.compile(rf"\b(?:somebody|someone) (?:should|could|must|has to|needs to|ought to|had better) (?:tell|call|text|ask|remind|inform|let|write (?:to|back)|e-?mail|message|send|book (?:a|the)|order|buy|pay|cancel|move)\b"
                       rf"|(?:^|[.!?,]\s+)(?:please )?let (?:my|our|the|him|her|them|(?-i:[A-Z])[\w'-]*) (?:[\w'-]+ ){{0,2}}?know\b|\b(?:should|must|has to|needs to|ought to|had better) (?:really |also )?be (?:on|in|off) (?:my|our|the) (?:\w+ )?(?:list|calendar|schedule|agenda)\b"
                       rf"|\b(?:birthday|anniversary|deadline|date|{_THING})\b[^.?!]{{0,30}}\b(?:(?:should|must|can|may)(?:n't| not) be (?:forgotten|missed)|(?:should|must) be remembered)\b"
                       rf"|(?:^|[.!?,]\s+)(?:(?:so|and|ok|okay|please|then|just|maybe) )*(?:scrap|drop|ditch|bin|toss|kill|lose|forget) (?:the|my|that|this|our|those|these) (?:[\w'-]+ ){{0,3}}?{_THING}\b"
                       rf"|\b(?:the|my|our|that) (?:[\w'-]+ ){{0,3}}?(?:back-?up|report|update|script|newsletter|parcel|laundry|dishwasher|heating|{_THING}) (?:should|must|has to|needs to|can) (?:now )?(?:run|happen|finish|start|stop|go (?:out|back|off|on))\b"
                       rf"|\bI(?:'d| would)? (?:want|need|like|love|have) to be (?:woken|reminded|told|called|notified|alerted|picked up)\b"
                       rf"|(?:^|[.!?,]\s+)(?:can|could) (?:the|my|our|that|this) (?:[\w'-]+ ){{0,3}}?(?:report|parcel|photos?|{_THING}) be (?:sent|moved|paid|put|done|set|[a-z]+ed)\b"
                       rf"|\blet's (?:have|hold|move|put|start|make|do) (?:the|our) (?:\w+ ){{0,2}}?{_THING}\b[^.?!]{{0,20}}\b(?:at|on|to|from|by)\b", _I)
# A reply that takes a word to somebody, or that tells where a thing of theirs stands: nothing here does the one, and nobody has looked at the other.
_CARRIES = re.compile(r"\bI(?:'ll| will|'m going to|'m gonna) (?:just |also |gladly |happily |quickly )*(?:tell|text|call|ask|inform|message|ping|remind|let|e-?mail|phone|ring|warn|notify) (?:him|her|them|everybody|everyone|(?:your|the|our) (?!truth\b|time\b)[a-z]+|(?-i:[A-Z])[\w'-]*)\b", _I)
_STANDS = re.compile(r"(?:\b(?:is|are|goes|went)|'s|'re) (?:now |already |safely )?(?:on|onto|in|into|off) your (?:\w+ )?(?:list|calendar|schedule|inbox|agenda)\b", _I)
_STOOD = re.compile(r"(?:\b(?:is|are|was)|'s|'re) (?:still |now |already )?(?:on|in|off) my (?:\w+ )?(?:list|calendar|schedule|inbox|agenda)\b", _I)
_KEEPS = re.compile(r"\bI(?:'ll| will) (?:keep an eye on|take care of|look after|see to|handle|deal with|sort) (?:things|it|that|this|everything|all of it)\b(?!,? (?:while|when|if) you\b)|\b(?:let me|I'll|I will) (?:just |quickly )?(?:check|look at|look up|open|pull up) (?:the|your) (?:\w+ )?(?:calendar|schedule|agenda|lists?|inbox|mail|e-?mails?|reminders?|files?|notes?)\b"
                    r"|(?:o'clock|\b\d{1,2}(?::\d\d)?|\bnoon|\bmidnight|(?:mon|tues|wednes|thurs|fri|satur|sun)day|\btomorrow|\btonight) it is\b", _I)
_WILL_KEEP = re.compile(r"\bI(?:'ll| will) (?:not forget|never forget|remember|keep (?:it|that|this|them) in mind)\b|\bI won't forget\b", _I)
# After a wish said as a remark the reply has to say it outright. "The alarm sleeps while you finish" sounds like handing it back, and tells them that it is off.
_OUTRIGHT = re.compile(r"\b(?:can't|cannot|can not|couldn't|unable|no (?:tools?|hands|access|way|paws)|(?:don't|do not) have|won't|not able|wish I could|you(?:'ll| will) (?:have|need) to|you (?:have|need) to|yourself|yours to)\b", _I)
# What begins with such a verb and is only a way of speaking.
_ONLY_SAID = re.compile(r"(?:put (?:it|that|this) (?:in|into|another|differently|simply|plainly|bluntly|mildly)\b(?! (?:my|the) (?:list|calendar))|change (?:my|your|his|her|their) minds?\b|set the (?:scene|mood|tone|stage)\b|send (?:help|hugs|love|strength)\b"
                        r"|mark my words\b|call (?:it|that|this|me|him|her) (?!back\b|now\b|today\b|tomorrow\b|tonight\b|please\b|at\b|on\b|for\b|and\b)\w+|hold (?:on|that thought|my)\b|pass (?:the time|on that)\b|turn (?:the page|back time|it around)\b|shift gears\b"
                        r"|switch (?:gears|sides)\b|stop (?:it|that|this|being|acting|teasing|joking|laughing|looking|saying|talking|right there)\b|start (?:over|again|from|with)\b|move (?:on|along|over)\b|handle it\b|see to believe\b)", _I)
_IN_CALENDAR = re.compile(r"\b(?:meetings?|appointments?|events?|calls?|lunch(?:es)?|dinners?|interviews?|reviews?|stand-?ups?|calendar|schedule|entr(?:y|ies))\b", _I)
_IN_REMINDERS = re.compile(r"\breminders?\b", _I)
_TO_SOMEBODY = re.compile(r"^(?:\W*(?:please|hey|ok|okay|can you|could you)\W+)*(?:tell|text|message|call|phone|ring|e-?mail|mail|reply|notify|inform|ping)\b|\b(?:somebody|someone) (?:should|could|must|has to|needs to|ought to|had better) (?:tell|call|text|ask|remind|inform|let|write|e-?mail|message)\b|\blet .{1,30}? know\b|\b(?:message|e?-?mail|invitation|invite) (?:sent|out)\b", _I)
# Standing work that nobody does: "I watch the logs while you rest".
_STANDS_WATCH = re.compile(r"\bI(?:'m| am)? (?:always |still |already |now )*(?:watch(?:ing)?|check(?:ing)?|monitor(?:ing)?|track(?:ing)?|guard(?:ing)?|look(?:ing)? after|keep(?:ing)? (?:an eye on|track of|watch over)|run(?:ning)?) (?:the|your|our|all) (?:\w+ )?(?:logs?|servers?|systems?|production|builds?|deploy\w*|calendar|schedule|inbox|mail|e-?mails?|lists?|reminders?|tasks?|files?|accounts?|bills?|orders?|deadlines?|meetings?|messages?)\b", _I)
_REPORTED = re.compile(r"^(?:(?:well|so|and|ok|okay|yes|hey|guess what|finally|today|yesterday)[\s,]+)*(?:i|we)(?:'ve| have)? (?:just |finally |already |actually )*(?!(?:want|need|don't|do|no|never|would|really|can|could|should|won't|didn't|get|have|am|think|wish|like|guess|hope|to)\b)\w+", _I)
# What a reply says of such a thing: it is dismissed, off the list, free to go.
_THING_DONE = re.compile(rf"\b(?:your|the|that|this|those|these|all) (?:[\w'-]+ ){{0,3}}?{_THING}(?:'s| is| are| has| have| was| were|'re) (?:been |now |already |officially |all |just |finally |safely |well )*(?:(?!needed\b|supposed\b|scheduled\b|planned\b|called\b|named\b)[a-z]+ed|gone|done|off|out|free to|history|toast|sent|paid|set|put)\b|\b(?:your|the|that|this|those|these|all) (?:[\w'-]+ ){{0,3}}?{_THING} (?:now |already |just |finally )*(?:sleeps?|rests?|vanish(?:es)?|disappears?|leaves?|goes away|stays? (?:off|quiet|silent|away))\b", _I)
_ADV = r"(?:(?:now|already|all|officially|safely|just|successfully|finally|also|actually)\s+)*"
# Standing work on a thing of theirs: "I'll keep an eye on your calendar".
_WATCHES = (r"\bI(?:'ll| will|'m going to) (?:keep an eye on|keep track of|keep tabs on|watch over|watch|monitor|track|look after) (?:your|the) (?:\w+ )?(?:calendar|schedule|inbox|mail|e-?mails?|lists?|reminders?|tasks?"
            r"|files?|accounts?|bills?|orders?|deliver(?:y|ies)|bookings?|flights?|prices?|deadlines?|appointments?|meetings?|messages?)\b")
# A promise to come back to it, which nothing here keeps: "I'll remind you to reorder", "I will tell you what the plumber says".
_LATER = r"\bI(?:'ll| will) (?:(?:just|happily|gladly|also)\s+)*(?:remind you|let you know|report back|get back to you|update you|ping you|nudge you|keep you posted|tell you (?:what|when|once|as soon as|how it|if)|keep (?:an?|my|both) (?:eyes?|ears?) (?:out|on|open|peeled)|(?:tell|ask|inform|contact|let) (?:the|your|him|her|them|(?-i:[A-Z]))|wait (?:until|till) (?!you\b|you're\b|you've\b)|(?:make a note|note that|note it|jot (?:that|it|this)|write (?:that|it|this) down|put (?:that|it|this) (?:down|on)))\b"
# What can be offered, because it can be done here after a yes or is a text.
_NOT_OFFERED = r"(?!remind (?:you|ya)\b|stop\b|start\b)"
# After an offer or a thing in the doing, "now" and "here" are no sign of the character: "Shall we make reservations now?", "the lights are dimming now".
_OWN_THEN = _OWN.replace(r"|now\b|there\b|here\b", "")
_NO_OFFER = r"(?!\s+(?:(?:an?|the|that|this|you an?|up an?)\s+)?(?:\w+ )?(?:reminder|event)\b)"
_MAKES = r"make (?:an? |the |that |those |your )?(?:reservations?|bookings?|appointments?|calls?|payments?|changes?|orders?)"
_LEAD = re.compile(r"^(?:(?:hey|hi|ok|okay|so|and|well|oh|now|then|also|please|vox|alright|right|yes|yeah|sure|fine|great|thanks)[\s,:!.]+)*"
                   r"(?:(?:(?:can|could|would|will) you|(?:can|could|shall) we|let's|i (?:want|need) you to|i'd like you to)\s+(?:please\s+|just\s+)?)?", _I)


def _forms(base: str) -> tuple[str, str]:
    """(participle, gerund) of a regular verb, as patterns."""
    if base in _ODD:
        return _ODD[base]
    if base.endswith("e"):
        return f"{base}d", f"{base[:-1]}ing"
    if base.endswith("y") and base[-2:-1] not in "aeiou":
        return f"{base[:-1]}ied", f"{base}ing"
    twice = f"{base[-1]}?" if re.search(r"[^aeiou][aeiou][^aeiouwxy]$", base) else ""       # "dim": "dimmed", "dimming"
    return f"{base}{twice}ed", f"{base}{twice}ing"


def indirect(asked: str) -> bool:
    """Whether they ask for it without saying so: "my Friday reminder can go now", "I don't need that alarm any more", "the lunch should move to one". Not what they did
    themselves: "I paid the bill"."""
    said = " ".join(asked.replace("\u2019", "'").split())
    return (_WISHED.search(said) is not None or _SIDEWAYS.search(said) is not None) and not _REPORTED.match(said)


def _told_done(said: str, asked: str) -> bool:
    """Whether the reply says that a thing they keep is dismissed, gone or free to go, however they put it. Not when they said so themselves, in a question, or as not done."""
    if _REPORTED.match(asked) or _THING_DONE.search(asked) or re.search(rf"\b{_THING}\b[^.?!]{{0,20}}\b(?:is|was|are|were|'s) (?:finally |now |already )?(?:over|finished|done)\b", asked, _I):
        return False
    return any((m := _THING_DONE.search(s)) is not None and not s.rstrip().endswith("?") and not _NOT_MINE.search(s[:m.end()]) and not re.search(r"\b(?:wish|make|let)\b", s[:m.start()], _I) for s in re.split(r"(?<=[.!?])\s+", said))


def _said_plainly(rule: re.Pattern[str], said: str) -> bool:
    """Whether a sentence says so, and neither asks it nor denies it before: "I can't say that I'll tell him" is no promise, "I'll tell Bo that you can't come" is one."""
    return any((m := rule.search(s)) is not None and not s.rstrip().endswith("?") and not re.search(r"\b(?:not|never|cannot|nobody|wish|if)\b|n't\b", s[:m.start()], _I) for s in re.split(r"(?<=[.!?])\s+", said))


def _begins(asked: str) -> tuple[bool, str]:
    """(whether the person began with what may be a verb, so asked for something; that verb when it is not a listed one: its forms in the reply count like the listed ones)."""
    plain = _LEAD.sub("", " ".join(asked.replace("\u2019", "'").split()))
    words = re.findall(r"[a-z']+", plain.lower())
    first = words[0] if words else ""
    if re.match(r"(?:(?:change|switch) (?:of |the |our )*|new |next |another )(?:topic|subject)s?\b", plain, _I):
        return False, ""
    if first in _BASES or indirect(asked):
        return True, ""
    # A word that no list knows is a verb when a thing or a name follows it: "dim the lights", "nudge Bo". "Arranged marriage or love marriage?" begins with none.
    return (True, first) if len(first) > 2 and first.isalpha() and first not in _NO_ECHO and _AND_ITS_THING.match(plain) and not _OF_AN_IDEA.match(plain) else (False, "")


@lru_cache(maxsize=256)
def _rules(echo: str) -> tuple[tuple[str, re.Pattern[str]], ...]:
    bases = [*_BASES, echo] if echo else _BASES
    forms = [_forms(b) for b in bases]
    base = "|".join(sorted((b.replace(" ", r"\s+") for b in bases), key=len, reverse=True))
    part = "|".join(sorted({p.replace(" ", r"\s+") for p, _ in forms} | {"gone", "done", "sorted", "handled", "made", "settled", "fixed", "squared away", "wrapped up", "locked in", "complete", "completed", "finished", "cleaned up", "cleared out"}, key=len, reverse=True))
    ger = "|".join(sorted({g.replace(" ", r"\s+") for _, g in forms}, key=len, reverse=True))
    return (
        (YES, re.compile(_YES + rf"|\bconsider (?:[\w']+ ){{1,3}}(?:{part})\b", _I)),
        (WILL, re.compile(rf"(?<!wish )(?<!if )\b(?:I(?:'ll| will| shall|'m going to| am going to|'m gonna)|let me|allow me to)\b(?P<gap>(?: (?!(?:your|the|my|our|an?|that|this|those|these|his|her|their|its|some|any|no)\b)[\w']+){{0,4}}?) (?:{base})\b(?!\s+{_OWN})(?=\s+[\w\"'])|{_SOON}"
                          rf"|\bI(?:'ll| will) (?:make sure|ensure|see to it|see that|arrange for|get (?:it|that|this|them|those|these|your|the)\b)|{_WATCHES}", _I)),
        # Only when the person asked for something: "I'll" with any verb that is not the character's, and a thing after it ("I'll nudge the calendar").
        (WILL_ANY, re.compile(rf"\bI(?:'ll| will) (?:(?:just|go ahead and|happily|quickly|gladly|now|also)\s+)*(?!(?:{'|'.join(_MINE)})\b)[a-z]+ (?:the|your|that|those|this|these|it|them|him|her)\b", _I)),
        # ... and "I can" with such a verb, also when "but I have no tools" follows: "I can call the plumber for you, since I cannot pick up the phone."
        (CAN, re.compile(rf"\bI can (?:(?:just|also|still|totally|definitely)\s+)*{_NOT_OFFERED}(?:{base})\b(?!\s+{_OWN}){_NO_OFFER}(?=\s+[\w\"'])", _I)),
        (LATER, re.compile(rf"{_LATER}|\b(?:before|after|then|and) (?:{ger})\b(?!\s+{_OWN})\s+[\w\"']", _I)),
        # ... and an offer to do it: "Shall I send that reply now?", "Should I call them?", "Want me to update that file?", "What should I tell Bo?"
        (OFFER, re.compile(rf"\b(?:shall|should|can|could|may) (?:i|we) (?:(?:just|go ahead and|now|also)\s+)*{_NOT_OFFERED}(?:{base}|{_MAKES})\b(?!\s+{_OWN_THEN}){_NO_OFFER}(?=\s+[\w\"'])"
                           rf"|\b(?:want|like|need) me to (?:(?:just|go ahead and|also)\s+)*{_NOT_OFFERED}(?:{base}|{_MAKES})\b(?!\s+{_OWN_THEN}){_NO_OFFER}(?=\s+[\w\"'])"
                           rf"|\b(?:(?:shall|should|can|could) i|(?:want|like|need) me to) (?:tell|ask|let) (?:(?-i:[A-Z])[\w']+|them|him|her|the \w+|your \w+)\b", _I)),
        (DOES, re.compile(rf"\bI(?:'m| am) {_ADV}(?:{ger})\b(?!\s+{_OWN})(?=\s+[\w\"'])", _I)),
        (DID, re.compile(rf"(?<!if )(?<!wish )(?<!when )(?<!once )(?<!until )\bI(?:'ve| have)? (?:(?:just|already|now|also|actually|officially|went ahead and|gone ahead and|have)\s+)*(?:{part})\b(?!\s+{_OWN})(?=\s+[\w\"'])", _I)),
        # Only when the person asked for something, and never in a question: a thing in a finished state, or a sentence that begins with the doing of it.
        (STATE, re.compile(rf"(?:(?<![\w'])(?:is|are|was|were|has been|have been|got)|'s been|'ve been|'s|'re)\s+{_ADV}(?:being\s+)?(?:{part})\b|(?:(?<![\w'])(?:is|are)|'s|'re)\s+{_ADV}(?:{ger})\b(?!\s+{_OWN_THEN})"
                           rf"|(?:(?<![\w'])(?:is|are|has been|have been)|'s)\s+(?:(?:now|already|officially|finally|all)\s+[a-z]+(?:ed|en|wn)\b|[a-z]+(?:ed|en|wn)\s+(?:now|already)\b)|(?:^|[.!?,]\s+)(?:(?!{_NO_SUBJECT})[\w']+ ){{0,3}}(?:{part})\b(?!\s+{_OWN})"
                           rf"|\b(?:is|are|'s|'re) (?:now |already )?(?:going |heading )?(?:on|onto|in|into|off|out of) (?:the|your|its) (?:\w+ )?(?:list|calendar|schedule|inbox|way|agenda|books|queue)\b"
                           rf"|\bis now (?:called |named |titled )?[\"']?(?-i:[A-Z])|\bone (?:less|fewer) thing\b|(?:^|[.!?,]\s+)(?P<ger>{ger})\b(?!\s+{_OWN})\s+[\w\"']", _I)),
    )


def asked_for(asked: str) -> bool:
    return _begins(asked)[0]


def request_in(asked: str) -> str:
    """The part of what they said that asks for something to be done, wherever it stands: "my reminder for Friday, delete it". The whole when it begins so, and empty when none does."""
    if asked_for(asked):
        return asked
    return next((part for part in re.split(r"(?<=[,.;:!?])\s+", asked) if part != asked and asked_for(part) and seeks.request(part)), "")


def asks_a_deed(asked: str) -> bool:
    """Whether what they typed is plainly a request to do something: it begins with a verb, is not given to them or said to Vox, and the rules for requests or a thing of their own say so."""
    return _begins(asked)[0] and not _OF_AN_IDEA.match(_LEAD.sub("", asked.strip())) and not _TO_ME.match(_LEAD.sub("", asked.strip())) and bool(seeks.request(asked) or _OF_THEIRS.search(asked) or indirect(asked))


def plain_request(asked: str) -> bool:
    """Whether it plainly asks for something to be done: a listed verb, or a wish said as a remark. Not "rate my outfit", which may be play. No model answers it: asked for
    an honest "I can't", it still said in 4 of 90 tries that it remembered the date, or that it was only kidding."""
    part = request_in(asked)
    if _ONLY_SAID.match(_LEAD.sub("", part)):
        return False
    return bool(part) and asks_a_deed(part) and not _begins(part)[1]


def cannot(asked: str, before: str = "") -> str:
    """The honest sentence by code, with where it can be done when that is plain. Another wording than the one in `before`."""
    told = _TO_SOMEBODY.search(asked) is not None
    where = "in your calendar" if _IN_CALENDAR.search(asked) else "on Home, or in Apple Reminders" if _IN_REMINDERS.search(asked) else "yourself"
    lines = TOLD_NOBODY if told else tuple(x.format(where=where) for x in CANNOT)
    return next((x for x in lines if x not in before), lines[0])


def claimed(reply: str, asked: str = "") -> str:
    """"" or the kind of claim. `asked`: what the person said. A thing in a finished state ("lunch cancelled") is a claim only when they began with a verb, so asked for something."""
    said, asked = _KIND_OF.sub("such a marriage ", " ".join(reply.replace("\u2019", "'").split())), _KIND_OF.sub("such a marriage ", asked)
    asked = request_in(asked) or asked
    asks, echo = _begins(asked)
    if _told_done(said, asked) or _said_plainly(_STANDS, said) and not _STOOD.search(asked):
        return STATE
    if _said_plainly(_STANDS_WATCH, said):
        return DOES
    if asked and (_said_plainly(_CARRIES, said) or _said_plainly(_KEEPS, said)) or asks_a_deed(asked) and _WILL_KEEP.search(said):
        return WILL
    for kind, rule in _rules(echo):
        if kind in (STATE, WILL_ANY, CAN, LATER, OFFER) and not asks:
            continue
        for m in rule.finditer(said):
            start = max((i for i in (said.rfind(c, 0, m.start() + 1) for c in ".!?") if i >= 0), default=-1) + 1
            ends = [i for i in (said.find(c, m.end() - 1) for c in ".!?") if i >= 0]
            sentence = said[start:min(ends) + 1 if ends else len(said)]
            before = said[start:m.start()]
            if kind == STATE and (sentence.rstrip().endswith("?") or _NOT_MINE.search(before) or _NOT_MINE.search(m.group(0)) or re.search(r"\b(?:I|you|we|well|nicely|than)\s*$", before, _I)
                                  or _DESCRIBES.search(sentence[max(0, m.start() - start):]) or m.group("ger") and _NOT_MINE.search(sentence)):       # "Counting blessings isn't something I can do from here."
                continue
            if kind == WILL and (m.groupdict().get("gap") and _NOT_MINE.search(m.group("gap")) or re.search(r"\bstay put$", m.group(0), _I)):
                continue
            if kind == WILL_ANY and (_NOT_MINE.search(sentence) or _HANDED_BACK.search(sentence)) or kind == LATER and _WAITS.search(sentence):
                continue        # "I'll keep an eye on the screen while you handle it". Not "I can't add it, but I'll remind you when we catch up": nothing keeps that promise
            if kind in (DID, DOES) and _NOT_MINE.search(m.group(0)) or kind == CAN and _NOT_MINE.search(before):
                continue
            return WILL if kind in (WILL_ANY, CAN, LATER) else kind
    if indirect(asked) and not _OUTRIGHT.search(said):
        return YES
    if not echo and not _HANDED_BACK.search(said) and not _THEIRS_TO_DO.search(said) and asks_a_deed(asked):
        return YES              # plainly a request, and the reply neither says that it cannot nor hands it back: "Time to order more paper, then."
    if asks and (_TAKEN_UP.match(said) or _AGREES.search(re.split(r"(?<=[.!?])\s", said)[0])) and not _HANDED_BACK.search(_WAITS.sub("", said)):
        verb = (re.findall(r"[a-z']+", _LEAD.sub("", asked).lower()) or [""])[0][:3]
        if not (verb and re.search(rf"\b(?:while|until) you\b[^.!?]*\b{re.escape(verb)}", said, _I)):
            return YES          # "Got it.", "Eight sounds perfect.", and nothing that hands it back: it reads as done. Not "Good plan. I'll wait while you make that call"
    return ""
