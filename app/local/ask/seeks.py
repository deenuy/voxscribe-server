"""Whether a turn asks for something that a source can answer (VOX-PSN-010). Only then is anything looked up: everything else is talk.

    source(text)    why it is looked up, as a code for the log, or "" when nothing in it asks for a source
    deed(text)      whether it asks for something to be done that nothing here carries out: towards somebody, to a thing of theirs, or in doubt
    request(text)   whether it asks for something to be done, got or made, and is no question: such a turn never goes on to the web by itself
    of_this_chat(text, turns)   whether the conversation itself answers it: "what did I say about ...?", "sum up our chat"
    talked_over(text)   whether a question on what they are talking about is answered in the talk, and not looked up
    writes(text)    whether it asks for a text or a plan to be made, which is written from what is generally known
    to_vox(text)    whether it is said to Vox about Vox

A source can answer: something of the person's own that is named or clearly meant (calendar, mail, reminders, books, files, notes,
projects), the news, the weather, the web, a search that is asked for, a task that needs looking, and a question of fact about the
world. A request to do or change something is looked up too, whatever its verb, so that what answers it says whether it can be done:
a reply in a conversation must never sound as if it had been done. A question to Vox about itself, a yes-or-no question about the person
themselves, a remark and a tease are none of these. In doubt it is talk: a reply in a conversation states no fact of the world as known, and offers to look.

Rules alone, with no model, so that nothing is added before the first word of an answer.
"""
from __future__ import annotations

import re

from app.local.ask import rules
from app.local.ask.survey import named_own

OWN, KEPT, SEARCH, TASK, WANTS, RECORD, THEIRS, WORLD, GOES_ON = "own", "kept", "search", "task", "wants", "record", "theirs", "world", "goes_on"
TALKED, LOOKED = "talk", "lookup"       # what the turn before was
# A request to do something that no path of Vox carries out. The words of the first two say something to somebody or of a thing of the person's own: they are told so
# by code, and nothing of them is searched anywhere. In doubt whether it is one, what is kept may be searched, and it never goes on to the web by itself.
TO_OTHERS, ON_THEIRS, IN_DOUBT = "to_others", "on_theirs", "in_doubt"
_I = re.IGNORECASE
_LEAD = re.compile(r"^(?:(?:hey|hi|hello|ok|okay|so|and|well|oh|now|then|also|please|vox|say|listen|quick question|one more thing|by the way|btw)[\s,:!.]+)*", _I)
# What is done to something: "move my meeting to three", "send an email to Bo", "delete it".
_VERBS = (r"move|shift|push|postpone|delay|reschedule|schedule|cancel|delete|remove|erase|clear|wipe|reply|respond|send|e-?mail|mail|text|message|ping|call|phone|ring|dial|forward|book|reserve|add|create|make|set|change"
          r"|edit|update|rename|mark|tick|complete|finish|close|archive|save|store|put|share|order|buy|purchase|pay|transfer|refund|invite|post|publish|print|turn|switch|enable|disable|activate|deactivate|play|start"
          r"|stop|pause|resume|mute|unmute|remember|forget|note|log|record|show|bring|download|upload|export|import|sync|install|uninstall|subscribe|unsubscribe|sign|accept|decline|approve|reject|confirm|snooze"
          r"|dismiss|assign|duplicate|copy|merge|lock|unlock|block|unblock|restart|reset|launch|submit|renew|upgrade|file|fill")
# "Can you ..." before a request, and "do you know ...", "tell me about ...": what follows is what they ask, and the "you" before it is no question to Vox.
_CAN_YOU = re.compile(r"^(?:(?:can|could|would|will) you|(?:can|could|shall) we|let's|let us) (?:please |just |quickly |maybe )?(?=(?:tell|check|say|explain|show|let|find|remind|help|plan|prepare|read|open|summari[sz]e|translate|list|compare|recommend|suggest|give|walk|teach"
                      r"|describe|define|convert|calculate|count|sort|organi[sz]e|outline|pull|bring|go|look|search|google|name|work|figure|take|" + _VERBS + r")\b)", _I)
_POLITE = re.compile(r"^(?:(?:tell me|let me know|explain to me|remind me)\s+(?:about\s+|(?=how|why|what|who|when|where|which|whether|if)\b)|(?:do you (?:happen to )?know|(?:do you have )?any idea|i wonder|i(?:'d| would) like to know|i (?:want|need) to know)\b[\s,]*(?:about\s+)?"
                     r"|what (?:can|do|could) you (?:tell me|know|say) about\s+)", _I)
_WH = re.compile(r"^(?:who|whom|whose|what|which|when|where|why|how)(?:'s|'re|'d)?\b", _I)
_AUX = re.compile(r"^(?:is|are|was|were|does|do|did|can|could|will|would|has|have|had|should|may|might|must|shall|am)\b", _I)
# Without a question mark, as it is typed in haste, only what cannot be a statement: "is it true that ...", "did we pick the blue one".
_BARE_AUX = re.compile(r"^(?:(?:is|are|was|were|am) \S+ \S|(?:do|does|did|can|could|will|would|has|have|had|should) (?:i|we|you|he|she|they|it|there|this|that|these|those|any\w*|every\w*|some\w*)\b)", _I)
# A statement with a tag at its end asks for nothing: "..., right?", "not bad, is it?".
_TAG = re.compile(r"[,.!]\s*(?:right|no|yes|yeah|huh|eh|hm+|ok|okay|correct|true|(?:is|was|does|did|do|can|will|would|could|should|has|have|are|were)(?:n't)? (?:it|he|she|they|you|we|i|that|there))\s*\?\s*$", _I)
# About themselves: "am I ...", "should we ...", "is it silly that I ...". And a wh-question that no source answers: "why am I like this?".
_SELF = re.compile(r"^(?:[\w'-]+ ){0,2}(?:i|i'm|i've|i'd|i'll|we|we're|we've)\b|^(?:is|was|isn't|wasn't|would) it\b.*\b(?:that|if|when) (?:i|we)\b", _I)
_REFLECT = re.compile(r"^(?:why (?:am|do|did|can't|must|would) i\b|how am i(?: doing| looking| supposed to [\w' ]+)?\W*$|what am i (?:doing|supposed|even|missing)\b|where did i go wrong\b|who am i to\b)", _I)
_VERB = re.compile(r"\b(?:is|are|was|were|do|does|did|can|could|should|would|will|has|have|had|many|much|long|far|old|often)\b|'s\b", _I)
# A remark in the form of a question: "isn't it a lovely day?", "really?", "guess what?".
_REMARK = re.compile(r"^(?:isn't|aren't|wasn't|weren't|doesn't|don't|didn't|won't|wouldn't|can't|couldn't|shouldn't|guess what|you know what|know what|right|really|seriously|honestly|how about that|what gives|why not|what (?:an?|fun|nonsense|luck|rubbish)\b|how (?:about|come|lovely|nice|sweet|kind|rude|funny|awful|very|odd|strange|typical)\b|how(?:'s| is| are) (?:life|things|everything|tricks)\b)", _I)
_SMALL = frozenset("what why how so now then that this it is not else next again about really when where who which one and but or the for was are do did does can will would should knows cares come on to me us you".split())
# Things that are kept, when they are spoken of as theirs or as the ones at hand: "my meetings", "any news", "the forecast".
_KEPT = re.compile(r"\b(?:my|our|the|this|that|these|those|today's|tomorrow's|tonight's|any|some|new|unread|upcoming|next|latest|recent|which|what|how many|more) (?:[\w'-]+ ){0,2}?"
                   r"(?:calendar|schedule|agenda|appointments?|meetings?|events?|reminders?|alarms?|timers?|to-?dos?|tasks?|lists?|notes?|e?-?mails?|inbox|messages?|books?|library|recordings?|transcripts?|files?|documents?|docs|pdfs?"
                   r"|projects?|weather|forecast|news|headlines|roles|jobs|openings|vacancies)\b|\b(?:my|our) (?:day|week|weekend|month|morning|afternoon|evening|tomorrow)\b", _I)
_BARE = re.compile(r"^(?:my|our) [\w'-]+\W*$", _I)       # "my day", and nothing else: they want to see it
_NEAR = re.compile(r"\bnear (?:me|here|us|my [\w'-]+)\b|\bnearby\b|\baround here\b|\bclose by\b", _I)
_SEARCH = re.compile(r"^(?:search|find|google|research|look (?:up|for|into))\b|\bsearch (?:for|the|my|through)\b|\blook (?:it |this |that |them )?up\b|\blook(?:ing)? (?:for|into)\b|\bsearching for\b|\b(?:just|please|to|can you|could you) google\b|\bgoogle (?:it|that|this|them|for)\b"
                     r"|\b(?:can|could|would|will) you (?:please )?(?:find|check|search|look)\b|\bfind (?:me|out)\b|\bhelp me find\b|\bon the (?:web|internet)\b|\bonline\b", _I)
# Something to be worked out or shown, which a conversation cannot do.
_TASK = re.compile(r"^(?:help me\b|remind me\b|show me\b|walk me through\b|take me through\b|teach me\b|read (?:me |out )?(?:my|the|this|that)\b|open (?:my|the|this|that)\b|pull up\b|bring up\b|go (?:through|over) (?:my|the|this|that)\b"
                   r"|(?:plan|prepare|organi[sz]e|sort|outline|check|count|add up|work out|figure out) (?:my|our|the|a|an|out|how|what|which|whether|if|today|tomorrow|tonight|next|this|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b"
                   r"|(?:explain|describe|define|summari[sz]e|translate|convert|calculate|compute|compare|recommend|suggest|list|name) (?!me\b|it\b)['\"]?\w"
                   r"|give me (?:an?|the|my|our|all|every|more|some|\d+|two|three|four|five|six|seven|eight|nine|ten) (?!break\b|second\b|sec\b|minute\b|moment\b|hug\b|hand\b|chance\b|smile\b|shout\b)\w)", _I)
# After an answer that was looked up: more of it, or something to be done with it.
_ON = re.compile(r"(?:and|also|more|what about|how about|tell me more|go on)\b", _I)
_OF_IT = re.compile(r"(?:summari[sz]e|explain|translate|describe|list|compare|read|shorten|expand|rewrite|repeat|check) (?:it|that|this|them|those|these)\b", _I)
# Something to be done or changed. Whether it can be done is said by what answers a lookup, and never by a conversation.
_DO = re.compile(r"^(?:" + _VERBS + r")\s+\S", _I)
# ... said of a thing that is kept, in any form: "my meeting with Sam needs to move to Thursday".
_ANY_DO = re.compile(r"\b(?:mov|shift|push|postpon|delay|reschedul|cancel|delet|remov|eras|clear|wip|send|sent|forward|add|creat|chang|edit|updat|renam|archiv|sav|shar|pay|paid|invit)(?:e|es|s|ed|d|ing|led|ling)?\b", _I)
# ... and what only sounds like one: "stop it", "forget it", "play nice", "stop being so smug", "call you later".
_NOT_DONE = re.compile(r"^(?:(?:change|switch) (?:the |our |to another )?(?:topics?|subjects?)\b.*|(?:stop|forget) (?:it|that|this)(?: (?:already|now|please|then))?|start over|play (?:nice|fair|along|dead)|bring it on|call it a (?:day|night)|show off|put it there|mark my words"
                       r"|(?:stop|start) (?:being|acting|judging|teasing|laughing|staring|mocking|nagging|worrying|pretending|showing off)\b.*|make (?:me|us|my day)\b.*"
                       r"|(?:call|text|message|ring|ping|e-?mail|phone|pay|book|send|invite|forward|show) you\b.*)[\s.!?]*$", _I)
# Words or money to somebody, and a change to a thing that is there. What makes something new (add, create, book, order) is not among them: a reminder and an event have a
# path of their own, a list or a plan is a text, and a table or a flight names nobody.
_TO_OTHERS = re.compile(r"^(?:send|forward|share|message|text|e-?mail|mail|reply|respond|call|phone|ring|dial|invite|ping|notify|post|publish|pay|transfer|refund)\b", _I)
_ON_THEIRS = re.compile(r"^(?:delete|remove|erase|wipe|cancel|move|shift|push|postpone|delay|reschedule|rename|mark|tick|archive|change|edit|update)\b", _I)
# ... but not what is given to the person themselves or said to Vox: "send me the forecast", "share your thoughts", "move on".
_NO_DEED = re.compile(r"^[\w-]+ (?:me|us|your|yours)\b|^(?:move|push|shift) (?:on|over|along|back on)\b|^change (?:my|your|the) (?:mind|subject|topic)\b|^cancel culture\b", _I)
# ... and in doubt when it may be done to a text: "delete the second paragraph", "change the wording: ...".
_OF_A_TEXT = re.compile(r"\s(?:sentences?|paragraphs?|text|drafts?|wording|words?|lines?|commas?|typos?|summary|answer|code|function|table|essay|poem|story|bullets?|headings?)\b|:\s+\S+\s+\S+\s+\S", _I)
# Many of these words are a thing as well, and a search is typed without a question mark: "phone plans in Canada", "share price of ...", "call options explained",
# "update on the ferry strike". Such a word asks for something to be done only when what follows shows it.
_A_THING_TOO = re.compile(r"^(?:forward|share|message|text|e-?mail|mail|call|phone|ring|dial|invite|ping|post|pay|transfer|refund|move|shift|push|delay|mark|tick|archive|change|edit|update)\b", _I)
_CONTACT = re.compile(r"^(?:message|text|e-?mail|mail|call|phone|ring|dial|ping|invite)\b", _I)
_KIN = r"mum|mom|mam|mummy|mommy|mama|dad|daddy|papa|mother|father|grandma|grandpa|granny|grandad|nana?|sis|sister|brother|wife|husband|aunt|auntie|uncle|son|daughter"
_DAY = r"today|tonight|tomorrow|(?:mon|tues|wednes|thurs|fri|satur|sun)day"
_ONES = r"the|my|our|his|her|their|him|them|everyone|everybody|" + _KIN
# ... not after a word that makes it a thing: "delay in the ferry", "update on ...", "text to speech", "change is hard".
_AS_A_THING = re.compile(r"(?:in|on|of|for|from|near|at|to|with|without|within|vs|versus|and|or|between|among|during|after|before|under|over|about|against|by|into|through|per|as|than|is|are|was|were)\b", _I)
# ... shown by a thing or a person that is theirs, or a day: "call the plumber", "text mum", "move it", "shift tomorrow's review".
_SHOWN = re.compile(r"(?:the|my|our|his|her|their|this|that|these|those|all|every|each|both|him|them|it|everyone|everybody|someone|somebody|next|" + _KIN + "|" + _DAY + r")\b", _I)
# ... and for what is got or made also by one of something: "book a table", "order more paper", "buy two tickets", "get me a taxi".
_COUNT = r"one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
_SHOWN_ONE = re.compile(r"(?:an?|some|more|another|any|me|us|" + _COUNT + r")\b|.*\b(?:please|asap)[\s.!]*$", _I)
# ... by a name and what is said or given, or where and when: "text Ada that ...", "invite Dana to the tasting", "pay Bo 20 euros". "Mark Twain quotes" is none.
_NAME = re.compile(r"(?-i:[A-Z])[\w'-]*(?: (?-i:[A-Z])[\w'-]*)?", _I)
_THEN = re.compile(r"[:,]| (?:\d|(?:the|my|our|an?|this|that|his|her|their|about|regarding|and (?:ask|tell|say|let|see|confirm|check)|to (?:say|ask|tell|let|confirm|remind|" + _ONES + "|" + _DAY + r"|next)"
                   r"|with (?:" + _ONES + r")|(?:on|by|until|till|at|for|from) (?:next|" + _DAY + r")|" + _DAY + r"|back|now|asap|please|as (?:done|read|unread|complete|completed|finished))\b"
                   r"|(?:to|with) (?-i:[A-Z])|(?:to|on|by|until|till|at|for|from) (?:\d|(?:" + _COUNT + r")\b))", _I)
# ... and after a word without a capital only by what a search does not say: "text ada that the ferry is late", "move lunch to friday", "mark laundry as done".
_SAID = re.compile(r"^[\w'-]*[^s\W] that (?:the|i|i'm|i'll|we|we're|we'll|my|our|he|she|they|it's|there)\b|\b(?:and (?:ask|tell) (?:for|him|her|them|if|whether|about|that)|and (?:say|let)|to (?:say|ask|tell|let|confirm)"
                   r"|(?:to|with) (?:him|her|them|everyone|everybody|" + _KIN + r")|to (?:" + _DAY + r")|as (?:done|read|unread|complete|completed|finished))\b", _I)
# In doubt: only a name follows, a name and later where it goes, or a number to call: "call Bo", "share Lisbon plan with Jonas", "call 555-0100".
_TOWARDS = re.compile(r"\b(?:to|with) (?-i:[A-Z])", _I)
_FOR_A_NAME = re.compile(r"\b(?:for|to|with|at|from) (?-i:[A-Z])", _I)
_NUMBER = re.compile(r"\+?\d[\d ()-]{3,}\d\b")
# A thing of the person's own after a word that tells what to do with it, in a turn that is no question: whatever the word, it does not go to the web by itself ("hide the
# birthday list from the shared folder").
_OWN_THING = re.compile(r"^(?!(?:about|inside|behind|in|on|of|for|from|with|without|under|over|after|before|during|between|against|around|near|like|than|as|to|at|by|into|through|and|or|not)\b)[\w'-]+ "
                        r"(?:my|our|the|this|that|these|those|all) (?:[\w'-]+ ){0,2}?(?:calendar|schedule|agenda|appointments?|meetings?|events?|reminders?|alarms?|timers?|to-?dos?|tasks?|lists?|notes?|e?-?mails?|inbox|messages?"
                        r"|recordings?|transcripts?|files?|folders?|documents?|docs|pdfs?|projects?|invoices?|bills?|accounts?|contacts?|photos?)\b", _I)
# ... and with a small word between: "turn off the lights", "fill in the form".
_AND_A_SMALL_WORD = re.compile(r"^\S+ (?:on|off|up|down|out|back|in|over|away) (?:the|my|our|his|her|their|this|that|these|those|all|an?|some)\b", _I)
# What asks to be told something is a question, with or without a question mark: "explain ...", "show me the weather in Lisbon", "compare ...", "give me a recipe".
_TELL = re.compile(r"^(?:tell|explain|show|compare|describe|define|summari[sz]e|list|name|translate|convert|calculate|compute|recommend|suggest|give (?:me|us)|teach|walk|take (?:me|us) through|read|check|count|work out"
                   r"|figure out|add up|help|remind|bring up|pull up|go (?:through|over)|discuss|identify|analy[sz]e|review|solve|estimate|rank|evaluate|clarify|elaborate|illustrate|interpret|simplify|spell"
                   r"|pronounce|quote|cite|predict|verify|prove|state|say|answer|recap)\b|^add (?:\d+|a hundred|" + _COUNT + r")\b(?=.*\b(?:and|plus|to)\b)(?!.*\b(?:my|our|the|list|basket|cart)\b)", _I)
# A text or a plan to be made, of nothing that is theirs: "make a packing list for Lisbon", "create a plan for the week", "write a toast for a wedding".
_WRITES = re.compile(r"^(?:make|create|write|draft|compose|prepare|put together|come up with|build|design|plan|outline) (?:me |us )?(?:an?|some|" + _COUNT + r") (?:[\w'-]+ ){0,3}?(?:list|checklist|plan|schedule|agenda"
                     r"|itinerary|outline|menu|recipe|routine|budget|template|speech|talk|toast|poem|story|letter|essay|script|timetable|programme|program|workout|quiz|slogan|names?|ideas?)\b(?!.*\b(?:my|mine|our|ours)\b)", _I)
# A word and then a thing: the form of a request, whatever the word ("hire a plumber", "rent a car in Lisbon", "fix the printer"). Not after a word that begins no request.
_A_WORD_AND_A_THING = re.compile(r"^(?!(?:about|inside|behind|in|on|of|for|from|with|without|under|over|after|before|during|between|against|around|near|like|than|as|to|at|by|into|through|and|or|not|but|if|so|because"
                                 r"|while|since|half|such|quite|many|just|only|even|still|once|twice|top|best|worst|first|last|next|same|both|all|any|some|more|most|every|each|no|yes|maybe|also|then|now|here"
                                 r"|there|today|tomorrow|tonight|i|you|we|he|she|it|they|that|this|these|those|what|who|how|why|when|where|which|is|are|was|were|do|does|did|can|could|will|would|should)\b)"
                                 r"[a-z][\w'-]* (?:the|my|our|his|her|their|this|that|these|those|all|an?|some|more|another)\s+\S", _I)
# Of their own days: "what do I have tomorrow?", "are we free on Friday?", "could I fit in a lunch tomorrow?".
_HAVE = re.compile(r"\b(?:do|did|will|would) (?:i|we) (?:have|need to be)\b(?! to\b)|\b(?:have|had) (?:i|we) got\b|\b(?:can|could) (?:i|we) (?:fit|squeeze)\b", _I)
_FREE = re.compile(r"\b(?:am|are|will) (?:i|we) (?:be )?(?:free|busy|booked|available|due)\b", _I)
_WHEN = re.compile(r"\b(?:today|tonight|tomorrow|yesterday|(?:mon|tues|wednes|thurs|fri|satur|sun)day|this (?:week|month|morning|afternoon|evening|weekend)|next (?:week|month)|last (?:week|month|night))\b", _I)
# What they did, asked of what was kept: "did we pick the blue one?". Not how they did: "did I do okay?".
_DID = re.compile(r"\bdid (?:i|we)\b(?! (?:do (?:ok|okay|well|alright|all right|good|fine|the right)|mess|screw|overreact|go too far|say (?:something wrong|too much)))", _I)
# Of their own past, which only a record knows: "what did I say about the budget?", "have we paid the rent?".
_RECORD = re.compile(r"\b(?:did|have|had|do|does) (?:i|we)\b[^?]{0,60}?\b(?:say|said|tell|told|write|wrote|written|promise[ds]?|owe|agree[ds]?|meet|met|record(?:ed)?|save[ds]?|note[ds]?|mention(?:ed)?|plan(?:ned)?|schedule[ds]?|book(?:ed)?"
                     r"|pay|paid|send|sent|decide[ds]?|read|buy|bought|order(?:ed)?|sign(?:ed)?|discuss(?:ed)?|have (?:any|a|an|time|something|anything|to))\b", _I)
# How something is done, asked as of anybody: "how do I ...", "how do you make ...".
_HOW_TO = re.compile(r"\bhow (?:do|can|should|could|would|does) (?:i|we|one|you|a person|people|somebody|someone)\b(?! (?:feel|do\b|like|know (?:me|that|this|it)|manage|cope|stay|put up|think|see (?:it|me|this|that)|find (?:it|me|this|that)|sleep|look|sound))"
                     r"|\b(?:what|where|when) (?:do|can|should) i (?:do|use|look|find|start|check|write|buy|get)\b|\b(?:does|will|would) it (?:take|cost)\b|\bis it (?:possible|safe|true|legal)\b", _I)
# A sentence about oneself that says what is needed or was promised asks for it, or has it noted: "I need a train to Lyon", "I promised Theo the keys".
_WANTS = re.compile(r"^(?:i|we) (?:really |just |still |also )?(?:need|want|wish|promised|owe|agreed)\b|^(?:i|we)(?:'d| would) like\b|^(?:i|we)(?:'ve| have) promised\b", _I)
# Of the conversation itself, and of what was said in it.
_BY_NAME = re.compile(r"\b(?:our|this|the whole|entire) (?:little |whole )?(?:chat|conversation|talk)\b", _I)
_ANOTHER_TIME = re.compile(r"\b(?:today|yesterday|(?:this|last|next|that) (?:week|weekend|month|year|night|morning|afternoon|evening|spring|summer|autumn|fall|winter|time)|(?:on|last|this|next) (?:mon|tues|wednes|thurs|fri|satur|sun)day"
                           r"|(?:days?|weeks?|months?|years?|hours?) ago|in (?:the|my|our|a) (?:meeting|call|session|interview|recording|project)|(?:mon|tues|wednes|thurs|fri|satur|sun)day's|to (?!you\b|me\b|vox\b)(?-i:[A-Z])\w+)\b", _I)
_THIS_CHAT = re.compile(r"\b(?:(?:i|we|you)(?:'ve)? (?:said|told|mentioned|talked|spoke|picked|liked|asked|joked|started)|(?:did|have|had) (?:i|we|you) \w+)\b[^.?!]{0,60}"
                        r"\b(?:earlier|before|just now|a (?:minute|moment|while|few minutes) ago|(?:at|in|from) the (?:very )?(?:start|beginning|first)|when we started|so far)\b"
                        r"|\bwhat was your (?:own )?(?:view|take|pick|answer|opinion|stance|tip|idea|slogan)\b"
                        r"|\b(?:at|from) the (?:very )?(?:start|beginning) of (?:this|our)\b|\b(?:everything|all|what|things) we(?:'ve)? (?:talked|spoke|spoken|discussed|covered|said|chatted)\b", _I)
_SAID_HERE = re.compile(r"\b(?:did|have) (?:i|we|you) (?:just |already |even )?(?:say|said|tell|told|mention(?:ed)?|call(?:ed)?|pick(?:ed)?|recommend(?:ed)?|suggest(?:ed)?|promised?|talk(?:ed)?|compared?|joked?)\b"
                        r"|\b(?:i|we|you) (?:just )?(?:said|told|mentioned|picked|recommended|suggested|compared|joked)\b", _I)
_ASKING = frozenset("what when where which who whom said tell told mention mentioned about remember still again that this those these with from your mine have does were they them then vox earlier before just did talk talked call called pick picked"
                    " decide decided agree agreed settle settled choose chosen chose vote voted"
                    " recommend recommended suggest suggested compare compared joke joked".split())
# "What did we decide about the walk?": only who decided something here asks so, or who has a recording of it.
_AGREED = re.compile(r"\b(?:did|have) we (?:just |already |ever )?(?:decided?|agreed?|settled?|choose|chosen|vote[dr]?)\b|\bwe (?:just )?(?:decided|agreed|settled|chose|voted)\b", _I)
_IN_A_PLACE = re.compile(r"\b(?:in|on|from|by) (?:my|our|the|that|this) (?:[\w'-]+ )?(?:calendar|schedule|agenda|meetings?|notes?|e?-?mails?|inbox|recordings?|transcripts?|files?|documents?|projects?|lists?|library|books?)\b", _I)
# Who did it, or who it is: a title, a name, a deed that is over, or what happens in a story. "Who apologises after a quarrel?" is asked of life, and no source knows it.
_VIEW_OF = re.compile(r"^who(?:'s| is| are| was| were) (?:the )?(?:more|less|most) (?!popul|expens)|\b(?:should|would|could|better|best|worse|worst|right|wrong|to blame|at fault|fault|responsible|cooler|smarter|funnier|deserves?|need|enough|too)\b", _I)
_WHO = re.compile(r"^who(?:'s| is| was| are| were) (?:the |an? )?(?:\w+ ){0,2}?(?:president|prime minister|king|queen|ceo|founder|author|writer|director|mayor|minister|captain|coach|owner|singer|actor|actress|inventor|winner|head|leader|governor|chancellor|pope|villain|killer|host|composer|painter|architect)\b"
                  r"|^who(?:'s| is| was) (?!(?:it|he|she|they|there|this|that|more|really|to|your|my|our|afraid|happy|in|on|at|the|a|an|not)\b)[a-z][\w'-]+(?: [\w'-]+){0,2}\W*$"
                  r"|^who (?:\w+ )?(?:[a-z]{2,}ed|won|wrote|sang|made|did|said|built|led|ran|drew|taught|became|got|took|gave|began|sold|beat|lost|left|shot|stole|found|sent|caught|brought|bought|spoke|flew|hid|chose"
                  r"|becomes?|dies|marries|survives|betrays|kills|ends up|plays|leaves|wins|directs|writes|sings|owns|runs|hosts)\b|^who\b.*(?<=\s)(?-i:[A-Z])\w+|^whose\b.*(?<=\s)(?-i:[A-Z])\w+", _I)
_WHEN_WAS = re.compile(r"^when (?:did|was|were) (?!(?:i|we|you)\b)|^when (?:is|does|do|are|will) (?:the (?:next|first|last|new) |.*(?<=\s)(?-i:[A-Z])\w+|.{2,40}\b(?:open|close|start|begin|end|come out|air|leave|arrive)s?\W*$)|^where (?:did|was|were) (?!(?:i|we|you)\b)|^where (?:is|are) (?!(?:the )?(?:love|home|god|heaven|happiness|fun|line|joy|hope|i|we|you)\b)", _I)
_MEASURE = re.compile(r"\b(?:tallest|highest|largest|longest|oldest|richest|fastest|deepest|hottest|coldest|heaviest|most (?:populous|expensive|spoken|watched|sold))\b|\bbiggest (?!(?:mistake|lie|lesson|fear|problem|enemy|risk|dream|secret|joy|regret)\b)|\bthe (?:capital|population|distance|height|length|size) of\b|\bcapital of\b", _I)
_FACT = re.compile(r"^(?:in )?(?:what|which) (?:year|country|city|film|movie|episode|season|actor|actress|director)\b(?! (?:(?:do|did|would|should|have|can) (?:i|we|you)|(?:is|was) (?:the )?(?:best|better|your|worth))\b)|^how (?:many|old|long|tall|high|wide|large|heavy|far|big|much)\b(?! (?:do|should|would|can) (?:i|we|you)\b)"
                   r"|^did (?!i\b|we\b|you\b|god\b)|^is it true\b|^what (?:does|did) (?-i:[A-Z])[\w'-]+(?: (?-i:[A-Z])[\w'-]+)* (?!think|mean|believe|feel|want|say about)[a-z]+\b|^what(?:'s| is| was| were) the (?:name|title|year|date|number|capital|cast|plot)\b|\bwhat (?:happens|happened)\b(?! (?:(?:after|when|if|once) (?:we|you|one|i|people|somebody|someone)\b|to (?:us|you|me|people|the soul|love)\b))|\bhow (?:does|did) .{2,40}\bend\W*$", _I)
_HOW_IT_WORKS = re.compile(r"\bhow (?:do|does|did) .{2,60}\bwork\b", _I)
_OF_NOW = re.compile(r"\b(?:today|tonight|tomorrow|yesterday|latest|newest|recent(?:ly)?|currently|this (?:week|weekend|month|year)|(?:last|next) (?:week|month|night|year)|news|headlines|weather|forecast|scores?|prices?|costs?"
                     r"|how much (?:is|are|does|do)|polls?|showtimes?|release dates?|(?:is|are|was) (?:it |they |that )?(?:out|released|streaming) (?:yet|now|on|in)|in (?:theatres?|theaters?|cinemas?))\b", _I)
_YOU = re.compile(r"\b(?:you|your|yours|yourself|you're|you've|you'd|you'll|vox)\b", _I)
_MINE = re.compile(r"\b(?:my|our|mine|ours)\b", _I)
_MOST_POINTING = 8


def _plain(text: str) -> str:
    return " ".join(text.replace("’", "'").split())


def to_vox(text: str) -> bool:
    """Whether it is said to Vox about Vox, and asks for nothing that is kept or known: "do you ever sleep?", "you're in a mood today"."""
    return _YOU.search(_plain(text)) is not None and not source(text)


def _shows(part: str, *, one: bool = False) -> str:
    """For a word that is a thing as well: whether what follows shows that something is to be done: "sure", IN_DOUBT or "". `one`: also one of something ("book a table")."""
    verb, _, after = part.partition(" ")
    if _AS_A_THING.match(after):
        return ""
    if _SHOWN.match(after) or one and _SHOWN_ONE.match(after):
        return "sure"
    contact = _CONTACT.match(verb) is not None or one and not _A_THING_TOO.match(verb)       # "call Bo", and "install Docker": only a name follows
    if name := _NAME.match(after):
        rest = after[name.end():]
        if _THEN.match(rest):
            return "sure"
        return IN_DOUBT if contact and not rest.strip(" .!") or _TOWARDS.search(rest) else ""
    if _SAID.search(after):
        return "sure"
    if one and (_TOWARDS if _A_THING_TOO.match(verb) else _FOR_A_NAME).search(after):
        return IN_DOUBT         # "order flowers for Mara Quill", "share notes with Ada": a name is where it goes, so the web is not asked by itself
    return IN_DOUBT if contact and _NUMBER.match(after) else ""


def deed(text: str) -> str:
    """Whether it asks for something to be done that nothing here carries out: TO_OTHERS ("send Bo the slides", "call the plumber", "pay the bill"), ON_THEIRS ("delete the
    note", "cancel my interview", "rename the project"), IN_DOUBT, or "". What makes something new is none of these ("add", "create", "book", "order"): an event and a
    reminder have a path of their own, a list or a plan is a text, and a table or a flight is a thing of the world. Nor is a search that begins with such a word as a
    thing ("phone plans in Canada", "change management frameworks")."""
    said = _plain(text)
    asked = _CAN_YOU.sub("", _LEAD.sub("", said))
    for part in (asked, re.split(r"(?<=[,.;!])\s+", asked)[-1]):
        if _DO.match(part) and not _NOT_DONE.match(part) and not _NO_DEED.match(part) and (kind := TO_OTHERS if _TO_OTHERS.match(part) else ON_THEIRS if _ON_THEIRS.match(part) else ""):
            shows = _shows(part) if _A_THING_TOO.match(part) else "sure"
            if shows:
                return IN_DOUBT if shows == IN_DOUBT or _OF_A_TEXT.search(part) else kind
    marked = said.rstrip(" !.").endswith("?") or "? " in said
    question = marked or (_WH.match(asked) or _AUX.match(asked) or _POLITE.match(asked)) is not None
    return IN_DOUBT if not question and _OWN_THING.match(asked) else ""


def request(text: str) -> bool:
    """Whether it asks for something to be done, got or made: "book a table for two", "order more paper", "buy Dana a present", "I need a plumber", also with a word that no
    rule knows ("hire a plumber"). Such a turn never goes on to the web by itself (the owner, 2026-12-31). What does: a question, what asks to be told ("explain ...", "show me
    the weather in Lisbon"), a search that is asked for ("look up ...", "find me flights to Lisbon"), and search words that begin with such a word as a thing ("phone plans in
    Canada", "order tracking"). In doubt between the two it is a request."""
    if deed(text):
        return True
    said = _plain(text)
    body = _LEAD.sub("", said)
    if _SEARCH.search(body):
        return False            # their own yes to a search
    asked = _CAN_YOU.sub("", body)
    for part in dict.fromkeys((asked, re.split(r"(?<=[,.;!])\s+", asked)[-1])):
        if _TELL.match(part):
            return False
        if _DO.match(part) and not _NOT_DONE.match(part):
            return bool(_shows(part, one=True)) or _A_THING_TOO.match(part) is None and _AND_A_SMALL_WORD.match(part) is not None
    marked = said.rstrip(" !.").endswith("?") or "? " in said
    if marked or (_WH.match(asked) or _AUX.match(asked) or _POLITE.match(asked)) is not None:
        return False
    return (_WANTS.match(body) or _A_WORD_AND_A_THING.match(asked) or _KEPT.search(said) and _ANY_DO.search(said)) is not None


_NO_MATTER = frozenset("the and for you our did any was have had not but are his her its out with that this what when where which who about from your just now".split())


def _words(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z']{3,}|\d+", text.lower()) if w not in _NO_MATTER and (w == "before" or w not in _ASKING)}


def of_this_chat(text: str, turns: list[tuple[str, str]]) -> bool:
    """Whether it asks for something that was said in this conversation. With "our chat" the words say so, and with "earlier" or "at the start" too, unless they name a thing they keep or another day. "What did I say about marriage?" may
    mean a recording as well: it is this conversation when that word came up in it."""
    said = _plain(text)
    if len(turns) < 2 or len(said.split()) > 40 or deed(said):
        return False
    if _BY_NAME.search(said):
        return True
    if _AGREED.search(said) and not _ANOTHER_TIME.search(said) and not _IN_A_PLACE.search(said):
        about = _words(re.split(r"[,;] ", said, maxsplit=1)[0])
        # One exchange of this conversation has most of it: then it is this one, also for "the reminders after supper", which the calendar would be asked for.
        return bool(about) and any(len(both := about & _words(f"{they} {you}")) * 3 >= 2 * len(about) and (len(both) > 1 or not _KEPT.search(said)) for they, you in turns)
    # A thing they keep, another day or another place: a recording, the calendar or memory knows that, also when the word came up here by the way.
    if _KEPT.search(said) or named_own(said) or _ANOTHER_TIME.search(said):
        return False
    if _THIS_CHAT.search(said):
        return True
    if not _SAID_HERE.search(said):
        return False
    here = {w[:5] for they, you in turns for w in re.findall(r"[a-z']{4,}", f"{they} {you}".lower())}
    about = [w for w in re.findall(r"[a-z']{4,}", said.lower()) if w not in _ASKING]
    return not about or 2 * sum(w[:5] in here for w in about) >= len(about)


def fact(text: str) -> bool:
    """Whether it asks who did it, when, how many or what happened: that is looked up, also in the middle of a talk (the owner wants no fact from memory). Who should have
    done it, or who was better, is an opinion. Each sentence by itself: "Oh, poor Ada. Who inherits the lighthouse, Bram or the cook?"."""
    parts = [x for p in re.split(r"(?<=[.!?;])\s+", _plain(text)) for x in (p, re.split(r"(?<=[,])\s+", p)[-1])]
    asked = (_POLITE.sub("", _CAN_YOU.sub("", _LEAD.sub("", p))) for p in dict.fromkeys(parts))
    # What is asked of Vox itself is none, and neither is a view.
    return any(_MEASURE.search(p) and (_WH.match(p) or "?" in p) or (_WHO.search(p) or _WHEN_WAS.search(p) or _FACT.search(p)) and not _VIEW_OF.search(p) for p in asked if not _YOU.search(p))


def how(text: str) -> bool:
    """Whether it asks how something is done or how it works."""
    return _HOW_TO.search(text) is not None or _HOW_IT_WORKS.search(text) is not None


def talked_over(text: str, *, names_own: bool = False, on_topic: bool = True) -> bool:
    """Whether this is answered in the talk that is under way. `on_topic`: its own words name a topic. Not a fact, not what is theirs, not a search that is asked for, nothing to be done, and nothing of now."""
    said = _plain(text)
    body = _CAN_YOU.sub("", _LEAD.sub("", said))
    if fact(said) or names_own or named_own(said) or _KEPT.search(said) or _SEARCH.search(body) or _NEAR.search(said) or _OF_NOW.search(said) or deed(said) or rules.lists(said) is not None or rules.find(said) is not None or rules.one_time(said):
        return False
    # How something works or is done, and a thing to be worked out that is not on the topic ("compare rents in two cities"), are looked up as before.
    if _HOW_TO.search(said) or _HOW_IT_WORKS.search(said) or _TASK.match(body) and not on_topic:
        return False
    return not _DO.match(body) or _TELL.match(body) is not None


def writes(text: str) -> bool:
    """Whether it asks for a text or a plan to be made, of nothing that is theirs. It is a request, so the web is not asked by itself: it is written from what is generally known."""
    return _WRITES.match(_CAN_YOU.sub("", _LEAD.sub("", _plain(text)))) is not None


def source(text: str, *, names_own: bool = False, after: str = "") -> str:
    """`names_own`: the words name a source of the person's own. `after`: what the turn before was, TALKED or LOOKED: a short question that
    points back goes on where the last answer came from."""
    said = _plain(text)
    if not said:
        return ""
    if names_own or named_own(said):
        return OWN
    if rules.lists(said) is not None or rules.find(said) is not None or rules.one_time(said) or rules.records(said) is not None:
        return KEPT
    body = _LEAD.sub("", said)
    request = _CAN_YOU.sub("", body)
    polite = _POLITE.match(request)
    asked = request[polite.end():] if polite else request
    marked = said.rstrip(" !.").endswith("?") or "? " in said
    tag = _TAG.search(said) is not None
    last = re.split(r"(?<=[,.;!])\s+", asked)[-1]
    if marked and not tag and last != asked and (_WH.match(last) or _AUX.match(last)):
        asked = last            # "we picked the blue one, what does it cost?": what is asked stands at the end
    words = re.findall(r"[a-z']+", asked.lower())
    if polite is not None and not words:
        return ""
    remark = tag or _REMARK.match(asked) is not None
    # It begins as a question does. Without a question mark, a wh-word needs a verb or more than two words: "what now" is none.
    opens = _WH.match(asked) is not None and (marked or _VERB.search(asked) is not None or len(words) > 2) or (_AUX if marked else _BARE_AUX).match(asked) is not None
    is_question = polite is not None or not remark and (opens or marked)
    small = bool(words) and all(w in _SMALL for w in words)
    if _SEARCH.search(body):
        return SEARCH
    if _KEPT.search(said) and (is_question or marked or request != body or _TASK.match(asked) or _ANY_DO.search(said) or _BARE.match(body)):
        return KEPT
    if after == LOOKED and not _YOU.search(asked) and (_ON.match(said) or _OF_IT.match(asked) or marked and (small or rules.leans(said))):
        return GOES_ON          # "and the bells?", "summarise it", "why?": it goes on with what was found
    if any(_DO.match(part) and not _NOT_DONE.match(part) for part in (asked, last)) or _TASK.match(asked) and not _YOU.search(asked):
        return TASK             # also "cancel your reminder", "delete it" and "alright, cancel the lunch": never answered in a conversation
    if polite is None and _WANTS.match(body):
        return WANTS
    if not is_question:
        return ""               # a remark, also one in the form of a question: "really?", "lovely day, isn't it?"
    if polite is None and (small and (after == TALKED or len(words) == 1) or not opens and after == TALKED):
        return ""               # "why?", and in the middle of a conversation "what is it?" and "pizza tonight?". At its start those are questions.
    if (_RECORD.search(asked) or _DID.search(asked)) and not _YOU.search(asked):
        return RECORD
    if (_FREE.search(asked) or _HAVE.search(asked) and _WHEN.search(asked)) and not _YOU.search(asked):
        return KEPT
    if _HOW_TO.search(asked) or _NEAR.search(asked):
        return WORLD
    if after == TALKED and len(words) <= _MOST_POINTING and rules.leans(asked):
        return ""               # "why is that?", in the middle of a conversation
    if _YOU.search(asked):
        return ""               # asked of Vox: it answers for itself
    wh = _WH.match(asked) is not None
    if _REFLECT.match(asked) or not wh and _SELF.match(asked):
        return ""               # "am I overthinking this?", "should I take it?", "why am I like this?": about themselves, and no source knows
    return THEIRS if _MINE.search(asked) or _SELF.match(asked) else WORLD      # "what's my sister's birthday?", "what should we prepare?": what they keep may know
