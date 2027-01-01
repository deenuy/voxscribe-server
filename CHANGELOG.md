# Changelog

## What's New in VoxScribe 0.38.34

### Bug Fixes
- Fixed "found one new roles". One thing is now counted as one everywhere, by one helper: in notifications, in results, in the brief, about the week, and aloud.
- Fixed a notification being lost when the Mac refuses to show it. When the app is started again, what was refused since the day before and was not opened is offered once more, three times at most.

## What's New in VoxScribe 0.38.33

### Improved
- Vox is no longer silent when the computer that speaks is short of memory. A short line that lies ready as sound is said after 2.5 seconds without an answer, and another one after 7 seconds. The voice also makes itself ready as soon as you begin to talk.
- Added the setting `VOXSCRIBE_CARAMEL_WIRED_GB`: so much of the voice's model stays in memory for good. It is off (0) by default.
- When Vox says a sentence again in a long talk, it says so.
- A 20-minute test is not begun on a computer that is short of memory, unless `--memory-short` is given. The run then says so.

### Bug Fixes
- Fixed a question being lost, or asked twice, when the connection to the engine drops. Each message has an id and is answered once, also when it is sent again. An answer that was being made goes on, and is told when the connection is back.
- Fixed a talk ending in the middle when the connection drops. Vox says so after eight seconds, keeps the question for a minute, and finishes the answer. No new "Hey Vox" is needed.
- Fixed a spoken answer being replaced by "Fair. I walked into that one." when it only spoke of you by your name.
- Fixed "arranged marriage" being taken for something that Vox had arranged, so that an answer broke off with "I haven't changed anything".
- Fixed your name taking a place among the words that Vox avoids because it used them too often.

## What's New in VoxScribe 0.38.32

### Improved
- A short question of fact in the middle of a conversation is looked up with its own words, without a model choosing other ones, and answered in one or two sentences. That leaves out one step and most of the writing.

### Bug Fixes
- Fixed words that you say about yourself reaching the web by voice. Only a question that needs a source is sent, and nothing else of what you said. When your question cannot be told apart from the rest, nothing is sent, and if you asked for a search, Vox says so.
- Fixed the search words of a look-up being taken from what the reply model knows of the whole talk. Only your own question is sent.
- Fixed "want me to check that on the web?" sending the whole sentence after a yes. It sends the question, and it is not offered when there is none.
- Fixed the forecast and the map being given the rest of a sentence as part of the place.
- Fixed a remark that follows a search without a full stop or a comma being sent with it, by voice and in the chat. When it cannot be told where your question ends, nothing is sent and Vox says so.
- Fixed a yes to "Shall I look on the web?" sending the whole message. It sends the question.
- Fixed a search for a place near you sending the whole message to the map, such as "My knee hurts. Any pharmacy near me?". Only the question for the place goes.
- Fixed "What did we decide about ...?" being looked for in the calendar when it was agreed a few minutes before in the same conversation.

## What's New in VoxScribe 0.38.31

### Bug Fixes
- Fixed a remark that somebody made about themselves being looked up on the web. "I baked a pie and I can't settle" or "my knee hurts" became search words. By itself the web is now asked only for a question that needs a source, and only that question goes out: nothing that somebody says about themselves, how they feel, and no greeting, also when a question stands beside it. In doubt nothing goes. A search that is asked for is a yes, as before, and goes without the reason that was told with it.
- Fixed a question of fact after a remark not being known as one ("The poor keeper. Who inherits the lighthouse, Ada or Bram?"), so that it was answered from memory.
- Fixed a question of taste or of life being searched for. "Who apologises after a quarrel?", "Recommend one cheerful song for the kitchen" and "Why do people keep diaries?" are answered in conversation. When, who and where of a thing that only they can know, such as the rent, is looked for in what they keep and not on the web.

## What's New in VoxScribe 0.38.30

### Improved
- A conversation stays open while Vox still owes an answer, for a minute at most. When it takes longer or does not work, Vox says so.
- Vox waits up to three seconds after words that cannot be the end of a sentence, such as "I would like to know".
- A question that names Bookhound is looked up there, and is not answered from memory.

### Bug Fixes
- Fixed answers from your books, and of other background work, never being spoken. They were ready after a few seconds and stayed in the app, because only the computer that runs the engine could say them. The Mac you talk to says them now.
- Fixed the second half of a slow sentence being lost when it came while the answer was being prepared. The two halves are one question. What was already done for the first half, such as a timer that was started, is not done a second time: Vox says it, and takes the rest as the next thing you say.
- Fixed a wrong time when the end of "Hey Vox" was heard as the first word of the question, and a wrong weekday when a date was heard as two sentences.
- Fixed "the weather there in spring" being answered with today's weather in a town called Springs. "There" is the place you talk about, and a season is no town.
- Fixed your name being said twice at the beginning of an answer.

## What's New in VoxScribe 0.38.29

### Improved
- Heavy work makes way for a whole conversation, spoken or typed. A summary waited 15 minutes at most and then began in the middle of the next talk: the voice's model was thrown out of memory, and a person waited nine seconds. It now waits until no conversation is open, for three hours at most, and one that is under way is given up and made again later. The same holds for the notes and the tasks.
- In a talk, a picture that Vox keeps coming back to is left out after the third time.
- Asked what was said in this talk, Vox is given the very sentences, with who said them.
- Asked about something that is about the person ("why would I like it?"), Vox ties its answer to one thing that it knows of them.
- Where a reply can go on after a "mm-hm" (VOXSCRIBE_QUICK_WORDS), Vox is silent sooner when somebody speaks over it.

### Bug Fixes
- Fixed a name that somebody gave being contradicted from memory. Vox says that it is not sure, unless it looked it up.
- Fixed a sentence being written down two or three times over by the short window of the recognizer.
- Fixed the end of a series told from memory when it was asked with "who becomes ...?", and a winner told from a hint in a search result.
- Fixed a view being looked up on the web because "today" stood in the question.
- Fixed "no, do not do that" being answered as an order that cannot be followed, and a goodbye that did not close the talk when the name was misheard.

## What's New in VoxScribe 0.38.28

### Improved
- In the chat Vox knows the conversation from its first message to its last. Until now it was given the last two exchanges, shortened. "What did I say about ...?" and "sum up our chat" are answered from the conversation itself.
- On a topic such as a film, love, faith, politics or an idea Vox has a view with a reason, in up to four short sentences in writing and three aloud. When somebody holds against it, it does not give up its view at once.
- A question of opinion in the middle of a talk is answered in the talk. A question of fact is looked up as before, and in the middle of a talk at once on the web.
- A reply in conversation comes sentence by sentence. Each sentence is shown only after it passed every check that a whole reply passes. When something is asked to be done, the reply is still held until all of it was checked.
- When a reply in conversation is stopped before it is finished, what was shown of it stays in the conversation.
- The model is read into memory when the chat is opened.
- In a spoken conversation, too, the whole of it is known, and what is said in the first minute can be asked for in the twentieth.
- An answer that is begun during the pause is used. Before, it was always asked again, because each turn has a note of its own.
- Words such as "I find that funny" or "good news" no longer begin a web search. In a talk about a film or a series, who plays in it, its year and how it ends are looked up. No other question gets a look-up that it did not have.
- Lines that Vox says around an answer name the person more seldom, and none follows a view on a topic.
- A spoken reply is written with calmer settings of the model: shorter, plainer, and a comparison only now and then. Asked for a topic, a film or a series, Vox names one.
- During a conversation the model is not warmed up with other words in between, so what it has read of the conversation stays read.
- With VOXSCRIBE_QUICK_WORDS on (off by default), a voice client writes the last words down during the pause and reads a shorter window of sound. No turn ends before its last words are there, so the second half of a slow question is no longer lost. A "mm-hm", "right" or "okay" while Vox speaks silences it for a moment, and it goes on from the same place; "stop" ends the reply as before.

### Bug Fixes
- Fixed a reply that said something was done when the request stood later in the sentence ("my reminder for Friday, delete it").
- Fixed a spoken reply that said something was cleared, sent or done when nothing was. The voice now has the same check as the chat.
- Fixed a title missing from a spoken reply ("I'd watch , again"): what stands between stars is said. Stage directions are still left out.
- Fixed a new question being dropped, and the one before it answered again, when it ended with the same words as the reply it interrupted.
- Fixed "what day of the week is March 14, 2027?" being answered with the day of today. The day of a date that is named is worked out, and the clock answers only when nothing else is asked.
- Fixed a question being swallowed when it began with "hold on", or held "what did you say", "louder" or another word for the voice itself. Such words count only when nothing else is said with them.
- Fixed the time in another city: it was answered with the time here. A place that is not known gets one sentence that says so, and nothing of a question for the time is looked up on the web.
- Fixed "I'm a big fan of that film" being noted as the person's role.
- Fixed a reply that said a reminder, a meeting or another thing that is kept was dismissed or gone after a wish said as a remark ("my Friday reminder can go now"). The reply itself is looked at, however the request was put.
- Changed the answer to a plain request in a talk ("my Friday reminder can go now", "let my sister know I arrived"): it is one honest sentence by code that nothing has changed, with where it can be done. No model is asked for it.
- Fixed "I can't do that from our chat" as the answer to a plain question that begins with an unusual word ("arranged marriage or love marriage?").
## What's New in VoxScribe 0.38.27

### Bug Fixes
- Fixed a spoken conversation ending by itself at its twentieth turn, after about five minutes. With the person's own assistant it ends by their word or by silence. Classroom and senior care keep their limits.

## What's New in VoxScribe 0.38.26

### Bug Fixes
- Fixed Career Scout reading postings a second time after its worker was stopped in the middle of a run. Each posting is stored when it was read, and not after all that still wait for their turn. Still two at a time.

## What's New in VoxScribe 0.38.25

### Bug Fixes
- Fixed a job roundup telling hybrid or on-site work from a sentence that speaks of something else, such as an event or a customer. It is told only where the page says it of the work.
- Fixed Career Scout reading a share of the company cut in half, and leaving out the last field when it looks a second time.
- Fixed Career Scout telling one job twice when it stands on two sites. Two companies with different names are never taken for one.
- Fixed Career Scout taking a sentence about the applicant, a customer or an investor as evidence about the company.

## What's New in VoxScribe 0.38.24

### Bug Fixes
- Fixed a reply in conversation that said something was done, is being done or will be done for the person, such as "That reminder is gone now.", "Lunch cancelled." or "I'll send it right away." The talk writer has no tools, so nothing was done. Such a reply is never shown: it is written once more with the plain word that nothing can be done from a conversation, and if the second one says it as well, a fixed line says that nothing was changed and what Vox can do here. The same goes for a promise to come back to it, an offer to do it, and "I can" with such a deed. When what was typed is plainly a request to do something, the reply has to say that it cannot or hand it back to the person: one that only plays along is written once more too. On such a turn the writer is also told beforehand that it has no tools, so most replies say so at the first writing. Rules in code check each reply, with no model; a reply that passes takes no longer than before.
- Fixed the sentence "the AI on your engine did not answer" being shown when a reply was there and the policy gate stopped it. Such a reply is written once more, and if that one is stopped as well, the person reads that Vox thought better of its reply.

## What's New in VoxScribe 0.38.23

### Bug Fixes
- Fixed a typed request that nothing here can carry out being looked up on the web, with its words and any name in them. A request towards somebody (send, forward, share, message, reply, call, invite, pay) or to a thing of the person's own (delete, cancel, move, rename, mark, archive, change) now gets the sentence by code about what can and cannot be done here, at once, with no model, and nothing of it is searched: not what is kept, and not the web, also with the web on.

### Changed
- The web is asked by itself only for a question, never for a typed request. A request to do, get or make something ("book a table for two", "order more printer paper", "buy somebody a present", "I need a plumber"), whatever its word, is looked up in what is kept. When nothing there answers it, the card asks whether to look on the web, as it did before 0.17.0.
- What goes on to the web as before: a question; what asks to be told ("explain ...", "show me the weather in Lisbon", "compare ..."); a search that is asked for ("look up ...", "search the web for ...", "find me flights to Lisbon"); and search words that begin with such a word as a thing ("phone plans in Canada", "share price of ...", "order tracking").
- In doubt between a request and a question the web is not asked: when only a name follows ("call Bo"), when a name is where it goes ("order flowers for ...", "share notes with ..."), and when a word that no rule knows is followed by a thing ("hire a plumber").
- A text or a plan that is asked for ("make a packing list for Lisbon", "create a plan for the week") is written from what is generally known, and says so, instead of from the web.

## What's New in VoxScribe 0.38.22

### Bug Fixes
- Fixed a typed request to do or change something being answered in conversation since 0.38.19, such as "Move my meeting with Sam to tomorrow at three", "Delete my reminder for Friday" or "can you send an email to Bo". It is looked up again as before, so that the sentence by code says what can and cannot be done here, whatever the verb and also for "delete it" and "cancel your reminder".
- Fixed a question in few words at the start of a conversation, a question with a question mark but no question word, and a question about one's own days being answered in conversation since 0.38.19: "What is it?", "A fact about the harbour?", "What do I have tomorrow?", "Did we pick the blue boat?". In the middle of a conversation a few words with a question mark stay a remark.
- Fixed a short follow-up after an answer that was looked up, such as "And the bells?", being answered in conversation.

## What's New in VoxScribe 0.38.21

### Bug Fixes
- Fixed a job roundup telling the stage of a company from a sentence about the applicant, its customers or its investors. It is told only where the page says it of the company, and else left open.
- Fixed a job roundup telling the turnover of a company, or the pay of other offers on the same page, as the pay of the role.

## What's New in VoxScribe 0.38.20

### Bug Fixes
- Fixed Career Scout leaving out what a job site prints beside an offer about visa sponsorship: the page's own words for it count as evidence now.
- Fixed Career Scout judging a role by its place or its visa, which code checks before.

### Improvements
- Improved the chat with Career Scout while Vox still looks after the routine: it speaks of what its last trial found, and says that it was one.

## What's New in VoxScribe 0.38.19

### Improvements
- Improved what is looked up: talk is now the rule. A typed turn is looked up only when it asks for something that a source can answer: a question of fact, something of the person's own that is named or meant (calendar, mail, reminders, books, files, notes, projects), the news, the weather, the web, or a search that is asked for (`app/local/ask/seeks.py`). Everything else is answered in conversation. The wording rules for remarks to Vox are gone. A spoken turn already went this way.
- Improved a reply in conversation: it gives no fact of the world as known. It says that it would have to look, and "yes, look it up" then looks up what was asked (prompt `talk/v4`).
- Improved "who am I?": the first one of a conversation is answered at once with a fixed line. Repeats, "do you know me?" and "what's my name?" are still written fresh. How often it was asked is counted in the conversation and no longer for the person.

### Bug Fixes
- Fixed an answer to "who am I?" that said who Vox is, or spoke of the person in the third person: it is written once more, and then a fixed line is said.

## What's New in VoxScribe 0.38.18

### New Features
- Added Career Scout, an agent that finds and assesses founding and engineering leadership roles, with a memory of its own and a process of its own. Off until `VOXSCRIBE_SCOUT_AGENT_ENABLED` is on. Migrations 082 and 083 only add tables.
- Added a harness for such agents (`app/local/harness/`): work that survives a crash, budgets, a list of tools, and a model that is asked only while nobody is talking.
- Added what the agent learned, in versions that can be edited and gone back to (`GET /v1/scout`), and a trial of its work that is told to nobody.

## What's New in VoxScribe 0.38.17

### Improvements
- Improved the answer to "What is my team working on?": two pieces of work of one name are told as two.
- Improved the staff board: a watch is seen at work while it looks.

### Bug Fixes
- Fixed a typed "yes" to a watch of the news being answered with "What should I say yes to?" instead of starting the watch.

## What's New in VoxScribe 0.38.16

### New Features
- Added the AI staff board (`GET /v1/staff/board`): Vox as Chief of AI Staff, every agent, each piece of work with its state, what needs you, and what closed lately. Off until `VOXSCRIBE_STAFF_BOARD` is on. Migration 080 only adds tables.
- Added one place to pause, resume, give more time to, cancel or run a piece of work now (`POST /v1/assignments/{id}/{action}`), and one to see its timeline and its runs.
- Added the answer to "What is my team working on?", typed or spoken, from the same board.

### Improvements
- Improved a routine that begins at its time: the screens hear at once that it works. With the board on, a watch without a last day ends after 30 days, and says so before you agree.

## What's New in VoxScribe 0.38.15

### Bug Fixes
- Fixed small talk in unusual words being looked up instead of answered: good news told with an exclamation mark, a tease about where it comes from, and questions about the life of Vox itself.
- Fixed an answer to "who am I?" that spoke about you instead of to you.

## What's New in VoxScribe 0.38.14

### Improvements
- Improved "who am I?" in the chat: when the model's answer runs on, its first sentence is kept, and a second attempt is told why the first could not be said. The fixed lines are needed less often.
- Improved questions about Vox's own life ("do you ever get bored in that corner?"): it answers from its corner of the screen and does not turn the question back.

### Bug Fixes
- Fixed Vox calling itself a lump of code in banter.

## What's New in VoxScribe 0.38.13

### Improvements
- Improved how Vox takes good news about itself: it says "we" and no longer explains that the product is Vox, and the reply comes sooner because nothing has to be written twice.
- Improved banter: Vox agrees with what you call it and gives it a turn of its own, instead of taking it back ("I'm not sitting..."), and it ends on a statement. Asked whether it is something that it is not, it says what you see on your desktop.
- Improved thanks and praise: they get one short line and no question back.
- Improved what counts as good news ("we got it running", "it is finally out") and as a tease ("you're such a ...").

## What's New in VoxScribe 0.38.12

### Improvements
- Improved Vox in conversation: it is one character on every turn, typed or spoken. It knows its name, the product it is, who built it, the avatar it wears and where it lives (a SelfCard, given to every reply), so its own demo is "we" and not somebody else's news, and it plays along when you call it what you see on your desktop. The card follows the avatar: choose another one, and the next reply knows it.
- Improved the answers to "who am I?", "do you know me?" and "what's my name?" in the chat: a model words them each time, and the fixed lines are only what is left when a reply may not be said. How often that happens is in the log as counts.
- Improved times in the chat: figures ("1:00 PM to 4:00 PM") where a spoken answer says words ("one to four this afternoon"). Free time is told to the quarter of an hour, and "from now until 4:00 PM" when it has begun; the time of an entry is never rounded.
- Improved a yes to an offer: "want me to point out your best free stretch?" gets that stretch and nothing else, with one of your own projects that it would suit. The open offer is kept with the conversation's state.
- Improved long calendar titles in a sentence: they end at their first break instead of after six words.
- Improved casual replies: two sentences at most, no jokes about machines, no greeting-card phrases. A reply that steps out of character is written once more in the chat, and loses that sentence when spoken.

### Bug Fixes
- Fixed "what do you look like?", a tease that is no question and a greeting with a pet name being looked up instead of answered.

## What's New in VoxScribe 0.38.11

### New Features
- Added an avatar for each of your agents (`avatar` in `/v1/personal-agents`): one of the app's avatars in the agent's colour, or its simple face. Migration 079 only adds a column.
- Added which agent a routine belongs to (`agentId` in `/v1/routines`): the one of the chat that it was begun in, or none for Vox itself.
- Added how the last answer begins to each conversation in the history (`preview` in `/v1/ask/recent`, `closing` in `/v1/meetings`).

## What's New in VoxScribe 0.38.10

### New Features
- Added the first words of a conversation by voice to the list of them (`opening` in `GET /v1/meetings`), so that one can be told from another.

### Improvements
- Improved small talk: good news gets one or two sentences and names nothing that you did not say, and Vox plays along when you call it a bear.

### Bug Fixes
- Fixed a free time that has begun being told as "from twelve fifty-nine": it is "from now".

## What's New in VoxScribe 0.38.9

### Bug Fixes
- Fixed a long dash in the questions that Vox suggests next.

## What's New in VoxScribe 0.38.8

### Bug Fixes
- Fixed the note about a draft showing at the end of an answer.

## What's New in VoxScribe 0.38.7

### Bug Fixes
- Fixed "What do my books say about ...?" being answered as if the passages were not from the person's own books.

## What's New in VoxScribe 0.38.6

### Bug Fixes
- Fixed a routine leaving out what a job site prints beside an offer: visa sponsorship, the share of the company, the years asked for and whether remote work is possible.

## What's New in VoxScribe 0.38.5

### Improvements
- Improved the days ahead for the screen: `GET /v1/week` also says which reminders are late, or that they could not be read.

## What's New in VoxScribe 0.38.4

### New Features
- Added the days ahead for the screen (`GET /v1/week`): appointments, clashes, free times and what is due, as the voice tells them.

### Bug Fixes
- Fixed a title cut in the middle ("Design Prep with"), and a holiday or a weekend named as your best free time.
- Fixed two things you said being told as one in "what were we just talking about?".

## What's New in VoxScribe 0.38.3

### Improvements
- Improved "who am I?", "do you know me?" and "what's my name?": each gets another line, at once, and asked again Vox takes up the repeat instead of saying it over.
- Improved answers from your books, notes and lists: the answer first in one or two sentences, then at most four short points. With Length on Detailed they are as long as before.
- Improved "is my week too packed?": only what has a set time counts, the next thing is named, and there is always one offer that Vox can keep.

### Bug Fixes
- Fixed a long dash in what Vox writes and says: a comma, a full stop or "to" stands there now, also in the results of routines ("$220K to $300K").
- Fixed Vox taking a project out of its own instructions for one of yours.

## What's New in VoxScribe 0.38.2

### New Features
- Added Vox as a companion: "who am I?" and "do you know me?" are answered with who you are to Vox, in words that you set under Personalize, and with a line that is new each time.
- Added teasing: off, light or cheeky. Vox teases about your projects, your testing and your meetings, never about looks, family, health, faith, origin or money, and never when you are upset or at work. "Ease up" stops it for the session.
- Added "give me a proper summary of my background" for the full version. Otherwise Vox says at most two things about you, as a friend would.

### Improvements
- Improved the chat's answer about the weather: it comes from the weather source at once, and no longer from a web search.
- Improved the week in the chat: the verdict in words first, days without a set time on one line, and the hours as one says them.

### Bug Fixes
- Fixed Vox speaking of bedtime at noon.
- Fixed the same phrase coming back in one conversation.

## What's New in VoxScribe 0.38.1

### Improvements
- Improved the answers about yourself: each question gets what it asks for, in new words each time, and no fact is mixed with another.

## What's New in VoxScribe 0.38.0

### New Features
- Added answers about yourself: "what's my name, and what do you know about me?", "what am I working on?", "what did we talk about earlier?" are answered from what you told Vox, in the chat, in the small chat and by voice. No book or page is searched for it, and what you have not told is asked for and never made up.
- Added one manner for writing and speaking: Vox takes in what you say first, asks at most one question, never two in a row about how you feel, does not say the same phrase twice, and uses your name now and then. It holds for two hours in memory and is kept nowhere.
- Added an honest answer to "is my week too packed?", from your calendar, and "yes, help me" after it: the clash to solve first, the fullest day and the longest free time.

### Improvements
- Added a week overview: ask how the upcoming week looks, what next week or this week looks like, or whether you are busy. Vox says the count, the load, the busiest day, a clash, a free time or the first thing, from the calendar it reads.
- Added follow-ups to the week: "what about Thursday?", "when am I free?" and "and the week after?". Vox cannot move or change an event, and says so.
- Added the week in chat, grouped by day, with clashes and free times marked. Travel from home is worked out for in-person events once the calendar helper sends their places.
- Added reminders due in the week: VoxScribe's own reminders and the open Apple Reminders that fall in the range, named aloud in one clause and listed in chat.
- Improved small talk: a remark to Vox is answered and no longer looked up on the web.

### Bug Fixes
- Fixed Vox saying that it does not know your name while your profile has it.
- Fixed Vox saying how full your week is without having looked at your calendar.

## What's New in VoxScribe 0.37.4

### Bug Fixes
- Fixed "the airport" meaning one that is hours away when that one had the plainer name: the nearest international airport is meant, and it is told by its own name.

## What's New in VoxScribe 0.37.3

### Bug Fixes
- Fixed made-up times for "what about by bike?" when the spoken conversation had ended in between: Vox goes on from the last way that you asked for aloud in the last half hour, and otherwise asks where you want to go.
- Fixed "the airport" being told by the name of an airline's desk in it.
- Fixed the distance of another place being the one by car after you asked for the bus, the bike or the way on foot. The other places are mentioned aloud once, and not again in each answer that goes on from it.

## What's New in VoxScribe 0.37.2

### Improvements
- Improved "tell me more about the second one": what they do, whether they ask for US work authorization, and Y Combinator's batch said in words.

### Bug Fixes
- Fixed a day being named for a posting whose page only says "about 1 month".

## What's New in VoxScribe 0.37.1

### Improvements
- Improved what a routine tells: "on-site" or "hybrid" when the words of the posting say so, a title without the place that stands in the line anyway, and a word when none of the finds is the co-founder seat you asked for.

### Bug Fixes
- Fixed a posting in the right place being left out because the local model took it for another one.

## What's New in VoxScribe 0.37.0

### New Features
- Added travel questions as you would ask them: "how far to reach the cinema in Norwick?", also when a word was misheard. Vox finds the place in that town, takes the nearest when there are several and tells you that there is another one.
- Added going on from the last answer: "what about walking?", "how long by transit?", "and the other one?", "from the station?".
- Added "when should I leave to get there by 7?", worked out for the traffic of that hour.
- Added one form for a way, for voice, chat and API (`POST /v1/me/places/travel`): the place, the distance, the time now and usually, the traffic, and when to leave and arrive.

### Improvements
- Improved how a way is said: the time first, then the place and the distance, in at most two sentences and in whole words.
- Improved the chat: the way with a link to Google Maps, the usual time beside the time now, and the other places that fit.
- Improved "the airport": the international one is meant.

### Bug Fixes
- Fixed made-up times for a question that went on from a way, such as "what about walking?".
- Fixed a time to a place that does not exist: Vox says that it did not find it.
- Fixed your home address standing in the link to Google Maps of an answer, and of the list of your places.

## What's New in VoxScribe 0.36.1

### Improvements
- Improved where a routine finds roles: Y Combinator's pages and its list for the place come first, then the company boards, then the open web.
- Improved a find from the open web: title, company, day, place and pay come from the data in the page. An offer whose page names no company is not told.
- Improved the order of finds: the newest first, and roles that welcome new graduates last, with a word about it.
- Improved asking Vox whether a search ran: when you have one routine, "did my job search run?" means it, also when its name has other words.

### Bug Fixes
- Fixed a routine beginning a second before its time, which its history showed as a minute early.

## What's New in VoxScribe 0.36.0

### New Features
- Added talking to Vox about what a routine found: after the first three were said, "tell me more about the second one", "skip that" and "save it" work on those finds, and what you saved or skipped is kept with them.
- Added asking Vox about your routines: "what routines do I have?", "did my job search run?", "tell me the results of my job routine", and "pause my job routine", which is read back and paused only after your yes.
- Added "announce" to a run that you start yourself, so that Vox says aloud that the result is in as soon as nobody speaks.

- Added Y Combinator's public job pages to the places a routine looks in, with pay, equity, visa and stage as they stand there.

### Improvements
- Improved the form of a result: one readable line for each find with its page behind the title, "$220K–$300K plus equity", what the company makes, stage, place, and what the visa line means when you count on a TN visa. A routine with a form of its own keeps it.
- Improved what is opened: only postings whose title names a kind of role that you asked for.
- Improved what is said aloud: the first three finds in about half a minute, money as one says it ("220 to 290 thousand dollars"), and no address or symbol.
- Improved a run that a restart cut off: it is begun again once, also one that you started, it goes on where it was, and nothing is told twice. An older one is ended as interrupted.
- Improved the place of a posting: hybrid, on site or remote as its board says it, with its other places.
- Improved the date of a posting: one of another year is told with its year, and the result says between which times the links were opened.

### Bug Fixes
- Fixed a posting that says it sponsors visas in other words ("visa sponsoring", "help with visas", "visa support") being told as "visa not stated". A page that says yes in one place and no in another is still told as not stated.
- Fixed postings from another place being told when the routine asks for one region, and remote ones when it does not allow remote.
- Fixed postings older than 90 days being told as new when the routine asks for recent ones.
- Fixed "the airport" meaning a convention hall nearby.

## What's New in VoxScribe 0.35.2

### Bug Fixes
- Fixed "how long to the doctor?" being answered with a made-up place when you saved no doctor: Vox asks for the name.
- Fixed "the airport" meaning a private terminal nearby.

## What's New in VoxScribe 0.35.1

### Bug Fixes
- Fixed "how far is the airport from home?" being answered with made-up minutes: "the airport" is the one near your home now, and when Google Maps knows no way, Vox says so.

## What's New in VoxScribe 0.35.0

### New Features
- Added what a favourite place is for: a salon, a doctor, a gym, a school, shopping, food, family, travel for work or a vacation. "How long does it take to the salon?" finds it without its name, and Vox asks when you saved more than one.
- Added the time from home, with the traffic now, to each place in the list.

## What's New in VoxScribe 0.34.0

### New Features
- Added home, work and favourite places to your account, picked from Google Maps. Vox knows them by name in voice and in the chat.
- Added "how long does it take to Kitchener?": the time from your home address with the traffic now, by car, on foot, by bike or by public transport, up to 5,000 a month.
- Added the weather from Google Maps for now, today and tomorrow, at your home address or in a town you name. The source before it answers for a week and when Google does not.

### Bug Fixes
- Fixed the page of Google Maps answering "I can't answer that" to its own example questions.

## What's New in VoxScribe 0.33.0

### New Features
- Added routines that research: on chosen weekdays at a time of day, in a time zone of its own, Vox searches the web and the job boards Ashby, Greenhouse and Lever, opens every find to see that it is still open, and tells only what is new. Pay, equity, stage and visa are copied from the page or written as "not stated". Off until switched on.
- Added making, running and reading a routine through the API: create one, run it once now, and read what each time found, with each address that was checked.
- Added the form of the result, sources, the number of finds, where it is told, and limits of minutes and pages, all of which can be changed later.
- Added one spoken sentence when a routine has something new: say yes to open it, "read them" to hear the first three, or "later". It is asked once, and never on a quiet day.

### Improvements
- Improved a routine that fails: it is tried three times, and you are told once, not again each day.
- Improved what is read: opening a result anywhere marks it read everywhere.

## What's New in VoxScribe 0.32.2

### UX Improvements
- Improved the Google Maps key under Tools: its first and last four characters are shown, so you know which key it is, and the page calls it ready only after Google answered with it.

### Bug Fixes
- Fixed the voice saying "Google Maps" after the name of every place.

## What's New in VoxScribe 0.32.1

### Bug Fixes
- Fixed answers in the chat to something you tell Vox being replaced by "Something was forgotten while I was answering", although nothing was.

## What's New in VoxScribe 0.32.0

### New Features
- Added "delete it from my history too": what was forgotten can also leave your chat history, said, typed or with `history=true` on the memory route.
- Added one item for each fact: "remember that my sister is a nurse and my dog is called Rex" keeps two, so forgetting one leaves the other.

### Improvements
- Improved forgetting: it takes effect at once in every open conversation, spoken or typed. The turns that held it are never read again, notes made from them are written anew without it, and lookups or drafts that were begun before are dropped.
- Improved "forget that ..." for something you only said and never asked to keep: it is not read again either.

### Bug Fixes
- Fixed voice not knowing what you typed in the chat a moment ago: a conversation that is already open hears of it from its next turn on, and an answer that is begun while you still speak knows it too.
- Fixed something you tell Vox in the chat, such as "my boat is called Heron", being looked up instead of answered. What the chat found nothing for also counts as said.
- Fixed names of places with abbreviations being cut into pieces when they are spoken. The voice stops before the list, which the chat holds with the names as they are on the map.

## What's New in VoxScribe 0.31.0

### New Features
- Added Google Maps to the tools. Put your key in under Tools, Google Maps, and places near you come from there, for any kind of place: the voice says the first three, the chat shows up to five. Without a key, after 100 searches in a day or when Google does not answer, it goes on as before.
- Added a space for trying things apart from your data: what is tried there never stands in your history or memory, and is deleted in one step.

### Bug Fixes
- Fixed the spoken answer about places near you beginning to read out the list after the sentence that already names them.

## What's New in VoxScribe 0.30.3

### Bug Fixes
- Fixed the spoken answer about places near you ending after the time you are free: the places are named in the same answer.

## What's New in VoxScribe 0.30.2

### Bug Fixes
- Fixed spoken answers that hold a number such as "0.3 km": everything before the point was left out, and with it the names of the places.
- Fixed something forgotten coming back from what was said a moment ago: the turns that held it no longer go along with later questions. They stay in your chat history until you delete them.

## What's New in VoxScribe 0.30.1

### Bug Fixes
- Fixed "did you find it?": after a lookup it broke, and before one it could read out a result from days ago. It now means what you asked in this conversation or within the last hour.
- Fixed "what movies are out this Friday?": the titles for streaming count too, and when nothing that is kept fits, the web is asked instead of a guess.
- Fixed a corrected fact leaving the old one behind: "my mascot is a heron" replaces "my mascot is a walrus", and forgetting it brings nothing back. About people both are kept unless you say "now".
- Fixed "what is my name?": Vox answers with the name it calls you.
- Fixed the spoken answer about places near you: it names places, and says when you are free without reading out your calendar.

## What's New in VoxScribe 0.30.0

### New Features
- Added places near you from OpenStreetMap, off until switched on: massage, restaurants, pharmacies, cafes, gyms and dentists with distance, address and hours, beside the times you are free. The web search answers when the map has nothing.
- Added messages to your phone through ntfy, off until an address and a topic are set: reminders, check-ins, what waits for your yes and what you did not get yet, once each, while no app of yours is connected.
- Added to the heartbeat whether the calendar waits for a login on the engine's computer.

## What's New in VoxScribe 0.29.0

### New Features
- Added quiet days, on which no check-in comes: today only, a stretch of days with a name such as "Vacation", and weekdays that are always quiet. Your reminders still come, and Vox answers as always.
- Added "take the day off" and "I'm back", said or typed. When the quiet ends, the next check-in is an interval away, and nothing is made up for.
- Added a mark for conversations that were begun by voice to the list of recent ones.
- Added a runbook for the engine as a service, and `scripts/rollback.sh`, which goes back to the release before: the watchdog first, then a backup, then the engine.

## What's New in VoxScribe 0.28.0

### New Features
- Added a recorded heartbeat: each pass of the scheduler notes when it ended, what it last fired and its last trouble. `GET /health` answers without the database or a model, and says so when no pass ended for three minutes.
- Added `GET /v1/heartbeat` for the Monitoring page: the last pass, what is due next, recent failures, and each start of the engine with its reason.

### Bug Fixes
- Fixed work that comes round being reset by a restart: memory upkeep, the nightly facts, retention, learning from projects, the work memory owes and the feeds have a row each, with the next time, a lease and the tries. Nightly work that was missed is done once when the engine is there again.
- Fixed one failing piece of such work holding up others: it is tried again, later each time, and its trouble is noted.
- Fixed reminders, briefs and check-ins waiting for a person's first request after the engine started: everyone whose data is there is served from the first pass.

## What's New in VoxScribe 0.27.0

### New Features
- Added moods, off until they are switched on and you turn the timetable on: how Vox speaks follows your day, from a bright start in the morning over focused hours to a quiet night, by a timetable for weekdays and one for weekends that you set.
- Added nine moods that you can change, set back and copy: Fresh Start, Focus, Recharge, Steady, Unwind, Charm, Wind Down, Curious and Comfort. A mood changes how Vox says something, and never what is true or what it may do.
- Added your own choice of a mood on the screen or by saying "work mode", "let's relax", "be playful" or "back to auto". It ends with the block it was made in, or after two hours.
- Added the rules for a serious moment: when you sound upset Vox turns to Comfort at once, and for work, money, health or the law it drops the banter for that answer.
- Added Charm as a mood that is yours to allow, off until you turn it on, with three strengths. It is light and never explicit, steps aside for serious matters, and never writes a check-in or anything that goes to someone else. "Tone it down" and "stop flirting" work at once, and "Discreet" is one click.
- Added moods to check-ins: they are written in the manner of the mood that holds, come less often in Focus, and not at all in Wind Down.

## What's New in VoxScribe 0.26.0

### New Features
- Added check-ins, off until they are switched on and you turn them on: about once an hour Vox looks in on you with one or two warm sentences, written fresh each time, that fit the time of day and repeat none of the last twenty.
- Added the rules for when a check-in stays away: outside your hours, while it is put off, while you speak with Vox or did in the last half hour, and when something in your calendar runs or begins within ten minutes. It then tries again a quarter of an hour later, and none is kept for later.
- Added three answers to a check-in: "I'm good", "Need help", which opens a conversation that begins with it, and "Later", which puts them off for two hours. After two unanswered in a row they come half as often for the rest of the day.
- Added check-ins by voice for those who choose it: Vox says the words when nobody speaks, and listens for your answer without the wake phrase.

## What's New in VoxScribe 0.25.0

### New Features
- Added feeds, off until they are switched on: the films and series that come out this week and next are fetched once a day and on Thursday evening, for Canada, the United States and India until you choose otherwise. "What movies are out this Friday?" is answered at once from what is kept: three by voice with one reason each, and the whole list in the chat.
- Added films and series from TMDB when a key is set, with each country's own day and services. Without a key the titles come from a web search and have no days.
- Added what Vox says while it looks something up: nothing for a quick lookup, a short line for a longer one, and for a long one a single question whose answer it then uses. You can set this to off, light or chatty, and "just tell me" ends the questions for a conversation.

### UX Improvements
- Improved the spoken reply model's setting: a model that was never downloaded is answered for by the usual one, and a model that thinks first no longer speaks its thinking.

## What's New in VoxScribe 0.24.0

### New Features
- Added one memory behind voice and writing, off until it is switched on: what you asked Vox to remember is part of every spoken and typed answer, held ready so that no spoken turn waits for it.
- Added a setting for how Vox learns: not at all, by asking for your yes, or by keeping what it noticed in your own words. Health, money and passwords always wait for your yes.
- Added a number of days after which what Vox kept by itself is removed, if you set one.
- Added a view of what Vox is told about you in every answer.

### Bug Fixes
- Fixed something you asked Vox to forget staying in a conversation that was still going on, and in the notes of earlier conversations.
- Fixed a spoken conversation being noted twice when notes are on.

### UX Improvements
- Improved long spoken conversations: what you said before the last few turns stays known to Vox.
- Improved how fast a spoken answer begins when memory is slow: after a tenth of a second it goes on without.

## What's New in VoxScribe 0.23.0

### New Features
- Added places near you, with one Vox switched on: "a physiotherapist within 5 km" is looked up on the web with your town, which is asked for once and kept, and never in your notes, lists or books.
- Added your free time beside such places: with "free 4 to 8 pm" in the question, Vox reads your calendar and says when you are free in that time.
- Added the answer graph of Ask to spoken requests that one search does not answer: Vox says that it is on it, speaks the first sentences when they are ready, and keeps the whole answer in the chat.

### Bug Fixes
- Fixed "were you able to find it?" by voice: Vox reports on the last lookup, and no longer starts a new search or repeats one line.
- Fixed answers that spoke of "the information provided" or began a sentence with the number of a source.
- Fixed the check of an answer counting "I could not find ..." as an unsupported statement.
- Fixed your name twice in one answer.

### UX Improvements
- Improved the questions suggested after an answer: they go on with what you asked, or there are none.

## What's New in VoxScribe 0.22.0

### New Features
- Added one Vox behind voice and writing, off until it is switched on: a spoken conversation knows your name, your place and the time of day like a typed one, and shows in the chat history.
- Added the last typed or spoken turns to what Vox knows when you go on by the other way, so you need not say it twice.

### Bug Fixes
- Fixed "what do you know about me?" by voice: it answers from your profile and from what you asked to have remembered, as a typed question does.
- Fixed a morning greeting in the middle of the night: a spoken greeting fits the time of day.

### UX Improvements
- Improved how Vox takes its name when it is misheard, such as "Box" or "Woks": it answers as Vox and never corrects how you say it.
- Improved small talk by voice: Vox knows that it hears you, and no longer explains what it is unless you ask.

## What's New in VoxScribe 0.21.0

### New Features
- Added the colour of the avatar to the one choice that every window hears about: that of the agent you choose, or one of its own.

## What's New in VoxScribe 0.20.0

### New Features
- Added the choice of an avatar for Vox, off until it is switched on: one choice that every open window hears about at once, and that stays when you change or remove your texts under Personalize Vox.

## What's New in VoxScribe 0.19.0

### New Features
- Added Quality by conversation: one row for each conversation with its questions, tokens, checks, times and votes, so a weak answer is easy to find.
- Added greetings, off until you choose them: Vox says a short word with your name before it works, and offers a next step only when it can really do it.
- Added a warm close to spoken answers, with the greeting Warm: Vox ends with a short sentence, or offers to check the web, and your yes carries it out.
- Added a short "One moment" in spoken conversations when an answer is slow, off until you choose it, so you hear at once that Vox is working on it.
- Added reading a script aloud into sound files, for a talk or a demo that you prepare beforehand, in one steady voice at the speed you choose.

### Bug Fixes
- Prevented answers from sources from making up statements out of what you wrote about yourself; they follow how you like to be answered, and nothing else.

### UX Improvements
- Improved a plain "yes" or "no" after an offer: it does what was offered or puts it away, and is never searched.

## What's New in VoxScribe 0.18.3

### UX Improvements
- Improved general questions, which now go straight to the web and are answered about ten seconds sooner; a question that names something of yours still looks there first.

### Bug Fixes
- Prevented long tasks from keeping a copy of what you wrote under Personalize Vox, so that a text you delete is gone everywhere.

## What's New in VoxScribe 0.18.2

### UX Improvements
- Improved questions that nothing you keep answers: Vox goes on to the web after the first look, and no longer searches your books a second time first.

## What's New in VoxScribe 0.18.1

### UX Improvements
- Improved answers from the web, which come much sooner: only the pages that fit your question best are read, one of each site.
- Improved the length of answers from the web: a short version and at most three points, and a list only when you ask for one.

### Bug Fixes
- Prevented an answer from ending in the middle of a sentence when it reaches its limit.

## What's New in VoxScribe 0.18.0

### New Features
- Added Personalize Vox: what you say about yourself and how you want to be answered now shapes every answer, draft, agent and spoken conversation.
- Added real replies when you tell Vox something, such as how your day was, in place of a search.
- Added short notes on what you talked about, off until you turn them on, so Vox can take it up another day; each goes with its conversation and after 90 days.
- Added a preview of a style that keeps nothing, so it can be tried before it is saved.

### UX Improvements
- Improved how Vox answers something hard: it listens first, and gives no list and no plan before you want one.

### Changed
- Changed what happens when somebody's life may be in danger: fixed words lead to people who can help, and no model writes them.

## What's New in VoxScribe 0.17.0

### New Features
- Added looking on the web without asking first when nothing you keep answers a question, so an answer comes at once; a question that speaks of something of yours still asks.
- Added answers from general knowledge when neither your things nor the web have one, always marked as such.
- Added suggestions: ask for five to-dos or three questions for something, and you get them made from the conversation and not from your list.
- Added the time and the date here and in any larger city, told at once without a search.
- Added naming an agent for a single question in a chat that belongs to another.

### UX Improvements
- Improved the specification of agentic systems: its tables hold what is known, and only what belongs to your system is written anew.

### Changed
- Changed when the web is used: only the words of the question go there, without your name, addresses or numbers, and nothing that was read or said here.

## What's New in VoxScribe 0.16.0

### New Features
- Added personal agents with a name, a face, a manner, skills and the places they look in, and seven ready-made ones for everyday work.
- Added chats that belong to an agent and begin with its skill by themselves where that is its job.
- Added a code review skill that names a fault only beside a line that stands in the files you added.
- Added skills: a way of working is written down once, and Vox finds it by what you ask and follows it step by step.
- Added a skill that turns a one-line idea into requirements with a sourced market, prices of rivals, an architecture, tests, fourteen days and a launch plan, and a clickable prototype of the first version, making it possible to start building at once.
- Added a skill that researches a company with the page behind each statement, and ends with a short list of tasks for you.
- Added a skill that writes a specification of an agentic system in fifteen sections, with evaluation, tracing, rollout and code patterns that were run, and that calls a part of yours existing only when a file you added shows it.
- Added importing skills in the open format of Claude, ChatGPT, Codex and Perplexity, from a Markdown file or a zip, which stay off until you have read them and turned them on.
- Added versions of your skills, so that an earlier text can be used again.
- Added skills of your own as plain text, with a clear sentence on what to change when Vox could not follow one.

### UX Improvements
- Improved what is not known: a price or number that no page says is called unknown, and proposals of Vox are marked as assumed.
- Improved research on a new idea, which first finds out what such tools are called and who makes them, instead of trusting names that the model remembers.
- Improved open decisions in requirements, which now come with a recommended choice and say which ones you need before you begin.

### Bug Fixes
- Fixed the value of a company being told as money that it raised.

## What's New in VoxScribe 0.15.0

### New Features
- Added answers in blocks: your calendar, reminders, to-dos and promises come as what they are and not as a paragraph, in about a second.
- Added an overview of your day, which puts what begins soon and what is late first.
- Added free time worked out from your calendar, so you can answer "when am I free?" at a glance.
- Added action cards in Ask: an event or a reminder is shown first, can be changed, and is done once, after your yes.
- Added what to ask next under answers from your own lists, making it one press to go on.

### UX Improvements
- Improved questions about email, health, bank or job data: Vox says at once what is not connected, and reads no other list in its place.
- Improved reports on any subject, which answer each question in a few sentences and then show the facts behind them.
- Improved launch kits with communities and investors to show it to, and a launch day you can follow step by step.

### Bug Fixes
- Fixed times such as "7 to 9 in the evening", which were read as seven minutes to nine. Two times are a beginning and an end now, in Ask and by voice, and Vox asks when both readings are possible.
- Fixed whether one time is free, such as "could I fit in a lunch at noon tomorrow?", which is worked out from your calendar and no longer guessed.
- Fixed answers that said there were no reminders above a list that showed one.
- Fixed "the day after" and "that day", which now follow the day you asked about before.
- Improved finding one entry of your calendar by its name, such as "which day is the festival?", in about a second.
- Improved what Vox says at once that it cannot do, also when you ask in other words, such as "push my interview back" or "has she replied?".
- Prevented a mark of the program from standing under an answer.
- Fixed answers on free time, which left out the hours before the first event.
- Prevented entries that were not read for your question from ever being shown.

## What's New in VoxScribe 0.14.0

### New Features
- Added long work beside the conversation: ask for a report, requirements or a plan, go on asking other things, and the finished page comes back to you.
- Added a report on the best ideas for you, one for each job you know and compared with each other, with the need, its market, rivals and their funding, what to build in two weeks and what would prove it wrong.
- Added product requirements for the idea you choose, with user stories, a picture of how it is built and a plan of fourteen days, making it possible to begin at once.
- Added clickable prototypes with made-up data, so that you can walk through a product before anybody builds it.
- Added technical build plans for agents and services, with steps that run side by side, what has to be proven, stops for a person, tests and two weeks day by day.
- Added launch kits with a readme, posts and who should see them, all as drafts that nobody sends but you.
- Added full reports on any subject, in which every statement names the page behind it.
- Added going on after a restart, so that long work never begins again from the start.
- Added a checklist of what has to be proven, so that Vox looks up only what is missing or too old, and tells you why it looked.
- Added a second look at ideas, stories and plans, which sends weak work back once before you see it.
- Added a memory for facts on markets, so that later work does not look up again what is still fresh.
- Added changing requirements afterwards in your own words, and both pages are made anew.
- Added measuring of every finished page, making it certain that its sources, numbers and buttons hold.

### UX Improvements
- Improved what Vox offers for a goal: when you work in a rhythm, such as a product every two weeks, it splits the work along your days.
- Improved the updates on long work, which now say what is still missing and for which idea.
- Improved requests, so that what you want may stand in a later sentence.

### Bug Fixes
- Prevented numbers that do not stand in their source, and forecasts told as today's market, from reaching a report.
- Fixed long work and background work that began the same step again every minute, because keeping the voice ready counted as talking to you.
- Prevented true statements about something else, such as the size of another market, from counting as evidence for your idea.
- Prevented answers that only tell what "the passages" do not have; Vox now says that it found nothing.
- Prevented tasks from naming a person or a day that nobody mentioned, so you can trust what stands in your list.
- Fixed tasks of long recordings, which were made from the first part only.
- Prevented phrases on web pages that are written for an AI from reaching it.
- Prevented a number from passing for its source when only the digits agree, such as three billion for three million.
- Prevented facts without a date from counting as fresh for years.
- Prevented long work from going on after you erase everything, so nothing can come back.
- Prevented your choice from being used twice when the engine stops right after it.
- Prevented notes and error details from reaching the log when enriching a note fails.
- Prevented recordings, notes, tasks and memory from being sent to a model outside your own computers, even when such a model is chosen by mistake.
- Prevented tables from being made outside the place that was named for them.

## What's New in VoxScribe 0.13.1

### Bug Fixes
- Fixed what you are asked to approve in background work: the day, the time and the name are now written from what will really happen, so a yes can never be for something else.
- Prevented background work from proposing a time that has passed, that does not exist or that lies a year or more ahead.

## What's New in VoxScribe 0.13.0

### New Features
- Added goal planning in Ask: tell Vox what you want to reach, and it answers with the work it can take on for you, fitted to what you already said.
- Added questions with ready-made choices, so you can tell Vox where to start with one press or answer in your own words.
- Added web research in Ask, which begins with a short answer and names the page behind each statement, making it easy to check what you read.
- Added routines: ask for something "every morning", see exactly what will be done and which words leave your home, and it begins only after your yes.
- Added a first result on request for a new routine, so you can see what it brings without waiting for the next morning.
- Added first versions of letters, pitches and profiles written only from what you told Vox, for you to check and copy.
- Added a news watch that looks for one event for as long as it takes and tells you once at the first sign.
- Added truthful answers to "what are you working on for me?", so you always know what Vox is really doing.
- Added web search that runs on your own computer, so no search company stands between you and the web.
- Added the time, the date and sums on your Mac while your main computer is away, so simple questions still get an answer.
- Added a voice report that shows how long you wait for an answer and how often Vox was interrupted by nobody, making it possible to see whether conversations get better.
- Added an optional second voice model that answers when the usual one does not.
- Added an optional way for Vox to begin speaking with the first part of a sentence, which stays off until it has been tried with real voices.
- Added optional preparation of an answer during your last pause, which stays off until it has been shown to shorten the wait.

### UX Improvements
- Improved Ask by saying at once what Vox is going to do, so you never wait in front of a silent page.
- Improved questions that nothing you keep can answer by offering to look on the web, instead of ending with "I found nothing".
- Improved research about rules and permits by using only pages about the place you ask about.
- Improved conversations by waiting when a sentence is clearly half finished, such as "Can you tell me", so you have time to think.
- Improved Tools by showing both parts of the web search and checking each of them.
- Improved the message when the voice model is not available, so it says what still works.

### Bug Fixes
- Fixed Ask searching through books and recordings for requests that needed neither.
- Fixed Vox remembering a whole answer after you had interrupted it, so follow-up questions fit what you really heard.
- Fixed the news watch refusing its own example questions on its page in Tools.
- Prevented a failed search from being reported as "nothing new".
- Prevented Vox from saying that it is looking something up while the web is turned off.
- Prevented Vox from claiming that nothing was set when the connection broke after your words had been sent.
- Prevented words that were sent early from being answered after you had gone on speaking.
- Prevented web pages from leading Vox to addresses inside your home network.
- Prevented Vox from claiming that it is watching, has stopped or has changed something for you when nothing of the kind was done.

### Changed
- Changed web search to use only your own search service, so Firecrawl is no longer part of VoxScribe.
- Changed the data store to two databases only, one for your live data and one for development, making it impossible for a test to reach what you keep.

## Technical notes on changes between 0.12.0 and 0.13.0

Uses voxscribe-core 0.9.0. Migration 027 adds one column to `assistant_profiles`. Migration 028 adds the table `connector_secrets`. Migrations 029 to 033 and the one for `run_states` add the tables for agents, runs, the run journal, proposals, shared memory, traces and evaluation results, and let a tool call be recorded without a voice session.

### New Features
- Half a sentence is no longer answered after the short pause because the recognizer put a full stop behind it (`app/local/voice/unfinished.py`).
  "Can you tell me?", "I was wondering.", "Remind me to." and the like are held as unfinished: 2.5 seconds in place of 0.9 at a conversation's
  pace. A sentence that is whole ends as before, and the patient pace of senior care and classroom is not touched.
- The first clause of an answer may be said while its sentence is still being written (`app/local/voice/opening.py`), off:
  `VOXSCRIBE_EARLY_CLAUSE=on`. Only in the personal product, only a clause that the gate passes and in which nothing that a rule finds fault
  with can begin, and never when the question asks for something that changes. The gate still judges the whole sentence before the rest is said.
- The voice client on sound from files (`python -m evals.voice.from_files script.json`): the real detector, recognizer, connection, engine
  and voice, with neither microphone nor loudspeaker. It measures the machine and not how well people are understood.
- The steps that were missing between the last word and the first sound: the network, reading the model into memory, making the voice, and how long
  an interruption takes to stop the reply. `VOXSCRIBE_SOUND_SOURCE=microphone|replay|synthetic` marks what the client hears. The scorecard
  (`python -m app.local.observability.scorecard`) gives each figure with its count, keeps the three apart, and says what is too few to tell.
- Ask outside a project always looks at what the person told VoxScribe about themselves, beside its other searches (`app/local/ask/person.py`):
  at most three things that fit the question closely, cited and counted like every source. No model is asked for it and nobody waits for it.
- The receipt under an answer (VOX-AGT-023, `app/local/memory_store/uses.py`): `GET /v1/memory/uses?sessionId=` says for each answer of a
  thread of Ask or of a conversation by voice which remembered items it used and what was kept in it. Used means cited, read out, or seen in
  the reply's words; an item that the reply model was only given does not count. The record holds identifiers and codes, is written after the
  answer, is kept for 90 days, goes with its conversation, and is in the export and an erase. `GET /v1/memory/known` says in how many answers
  of this month an item was used. A turn of `GET /v1/meetings/{id}/turns` has its `id`. Migration 046 adds `memory_uses`.
- "Vox noticed ...": when a session with Ask outside projects is over, the local model may propose what to keep of what the person stated
  about themselves: "You said you prefer morning meetings. Keep it?" (`app/local/projects/noticing.py`). Nothing uses a proposal before the
  yes. It is off until `PUT /v1/memory/learning` turns it on, and no question from before that is read. At most three a day, never aloud,
  gone after 30 days without an answer or with the conversation it came from. A no is kept as a digest, so that the same is not proposed
  again. Spoken conversations are not read. Migration 045 adds `memory_settings` and `memory_declined`. A note that says exactly what the
  person said was sometimes thrown away in projects, because a word such as "meetings" was cut short twice; that is put right.
- What Vox knows about you, as one page (`app/local/memory_store/known.py`): `GET /v1/memory/known` puts what is remembered about the person
  and their household under headings, says what is new this week and what waits for a yes, and names the projects that have a memory of their
  own without showing it. `GET /v1/memory/known/text` is the same as a text file, and `POST /v1/memory` adds something in the person's own
  words. Rules make the page and no model does. "Remember that ..." and "forget that ..." typed in Ask outside a project are now done, as they
  are by voice. Personal product only, no migration.
- Vox can hold on to something for days (VOX-WCH, VOX-RSP, `docs/tools/news_watch.md`). "Watch the news for the CEO of Example Robotics
  resigning", by voice, typed or in Ask: it asks once for what is missing, reads back what it would do, where, how often and until when, and
  begins on the yes. "I have started" is said only when the row is there, the first look worked and an app is connected. It looks every
  ten minutes, also after a restart, asks no model while nothing is new, and tells a first sign, several sources that do not copy one another,
  and the confirmation by a source of record, each once, by voice, banner and list. The confirmation ends it. A text that no model could judge
  is told as "not checked". "Stop watching ...", "pause", "keep going" and "every hour" work by words and by `/v1/responsibilities`, which also
  lists what was left out and why. Vox gives no advice on buying or selling. Sources: GDELT and NPR, without a key, and the company's own page
  when the person gives it; operators can add feeds (`VOXSCRIBE_WATCH_FEEDS`). When to look is behind one small interface
  (`responsibilities/timing.py`). Migration 047 adds the tables, and the kind `watch` to notifications. Event `responsibility.changed`.
- What Vox says about its own work is true (VOX-WCH-007, `app/local/responsibilities/`). "What are you watching for me?", "what are you
  working on?" and "what have you been doing while I was away?" are answered from stored rows by rule, in a conversation and in Ask. The
  reply model used to answer them, and named work that nobody was doing. The response gate also stops a sentence of any model that says
  it is watching for something, or will tell the person later, unless a stored watch that goes on stands behind it.
- Ask answers what the library's own records know (chapters, authors, pages, books by an author or on a subject) by the assistant's rules, whole and without a model, and looks inside a book that is named before it looks elsewhere. Lists show ten lines and offer the rest (`checks.rest`). What the person only asked before is no evidence.
- Words can be dictated into a field of the app, on the Mac from beginning to end (`app/local/voice_client/dictation.py`). The voice client
  uses the microphone it has and the recognizer of a conversation, and gives the words to the app over their pipe. No sound and no word
  goes to the engine, into a file or into a log. Commands `dictate_start`, `dictate_stop`, `dictate_cancel`; the message `dictation` says
  what the microphone does. It ends after two seconds of silence, ten in which nothing was said, or sixty in any case, and gives way to a
  conversation. With the wake phrase off the microphone is open for the dictation alone; with it on, what is dictated never wakes Vox.
- Files can be sent to the engine (`POST /v1/sources/upload`, `app/local/kept_files.py`): the app usually runs on another machine, whose
  disk the engine cannot read. The file is kept in the person's own folder under a name of ours and read like every other source. What
  it is, is told by its content: PDF, Word, Excel, web page, Markdown, CSV, text. 50 MB at most (`VOXSCRIBE_MAX_UPLOAD_BYTES`), 5 MB
  for plain text, four at once. The same file is kept once. It goes with its source, with an erase, and is in an export. A backup of the
  database does not hold it: back up `<data folder>/tenants` too. Migration 044 adds two columns to `sources`.
- A question can have files (`files` of `POST /v1/ask` and `/v1/ask/search`): they are looked in first, and it says so.
- Ask is quicker. A question that one list answers whole (calendar, reminders, to-dos, promises) is answered by code without a model. A question that stands alone needs no plan of a model and is looked for everywhere at once. Models answer in short lines, and the page says what is being done from the first moment (`doing`). `checks.byCode` says that no model wrote an answer.
- What the assistant tells by itself is written down before it is told (VOX-NTF, `app/local/outbox/`): reminders, timers and the morning
  brief. A reminder that nobody received stays open: it is said in the next conversation, and `GET /v1/notifications` has it for an app
  that connects later. A stop between telling and writing it down no longer tells it twice, and a brief that a stop cut off is made
  again. `spoken` is now true only when the line was played to its end: whoever plays a line reports it to
  `POST /v1/notifications/{id}/receipts`, and fetching it says nothing any more. `GET /v1/notifications/banners` has what a banner is
  wanted for, with other words for a locked screen. The event `notification.changed` carries identifiers only. Migration 043 adds the
  tables. Personal product only; the others tell as before.
- The calendar is looked at ahead of time (VOX-SCH-003, `app/local/occasions/`): the next 26 hours, every five minutes, read only. An
  interview is recognised by rules: what the person said, a calendar they named, words in the title. Moved, cancelled and declined
  entries follow. `GET /v1/occasions` has what is ahead and when it is told, `POST /v1/occasions/{id}/answer` takes "not an
  interview" and "don't tell me", and `PUT /v1/occasions/settings` how long before. A title is never stored with it.
- The voice client knows whether it may speak by itself (`may_speak`, VOX-JDG-003): the wake phrase is on, no conversation and no mute,
  the screen is not locked, somebody used this Mac in the last five minutes, and no other program uses the microphone. It answers yes,
  or no with a code. What macOS cannot say counts as no. No new permission is needed, and which program it is stays on that Mac.
- Vox says by itself that an interview is near (VOX-JDG): "Robin, you have an interview in one hour. Are you prepared?", once for an
  entry and its start, with the time that is really left. The calendar is read once more right before, so a cancelled entry is never
  said. The voice client is asked first (`notification.line`) and fetches the line only when it may speak
  (`POST /v1/notifications/{id}/line`). Otherwise a banner on the Mac says it. While somebody speaks it waits, for a fifth of the time
  at most. In quiet hours nothing makes a sound. The name is the one in the person's profile. No model takes part.
- "Are you prepared?" takes an answer (VOX-JDG-004): yes, no, help me prepare, remind me in 20 minutes, not today, stop. By voice within
  two minutes, with the wake phrase; in the app as long as the entry has not begun (`POST /v1/occasions/{id}/answer`). A reminder that
  would come after the start is not taken, and the latest time that helps is offered. "Help me prepare" says what the records have and
  what they do not, by rule (`GET /v1/occasions/{id}/preparation`). `listenForAnswer` lets the microphone listen for eight seconds after
  the question without the wake phrase. It is off.
- While a conversation runs the voice client tells the app how loud the person and the assistant are (`wake.level`): two numbers, no sound.
- What a spoken answer looks like goes to the app with its first words: `show` on `POST /v1/voice/turns`, and `look` in the voice
  client's `wake.reply`, with who answered and how long the first sentence took. An appointment that stands in two calendars with the same title and times is told, shown and counted once.
- An answer is shown as what it is (VOX-RPL-014): besides an agenda, a checklist and a preview there are cards for books, passages, chapters, the weather, pages on the web, one figure, and a tool that did not answer. They are made by rule from what the tool returned, and every word from outside is put to the gate. `GET /v1/runs/{id}/result` has them too. See `docs/tools/README.md`.
- On a tool's own page a question is about that tool: `about` of `POST /v1/voice/turns`. "Who wrote Hamlet?" is then looked up in the library. It only narrows; what the tool cannot answer is told and goes nowhere else.
- A sentence of `POST /v1/voice/turns` says with `progress` that the work has only begun ("I'm looking that up"), so that a screen does not show it as the answer. A web search asked on a screen is answered in the turn that asked it.
- The guide of a tool has the words of its empty field (`placeholder`), and a small mark for each example (`icon`).
- A project remembers (`docs/projects.md`). Ten minutes after a session the local model notes the lasting facts, decisions, preferences and open questions that the person stated in it. Later sessions of that project are given the few that fit, cited and marked as not confirmed. Nothing that only a file, a web page or an answer says is noted, no secret is, and nothing outside projects is. It is on for each project and can be turned off (`learns`). "Remember that ..." in a session keeps something at once. `GET /v1/projects/{id}/memory` shows it all with its sources; it can be corrected, confirmed and forgotten, one by one or all together.
- A session is a conversation with Ask inside a project: `POST /v1/ask` with `projectId`. It looks through the project first and then where Ask looks anyway, or in the project alone with `"sources": ["project"]`. The project's instructions reach the step that writes and switch off no citation and no check. Outside projects Ask works as before. `GET /v1/projects/{id}/sessions` lists them, and `GET /v1/ask/recent` names the project of each conversation.
- Projects are places to work in (`docs/projects.md`): instructions, a context of files, folders, links, recordings and ideas (`/v1/projects/{id}/context`), reminders set in a project, a pin, and an archive. `GET /v1/projects` can be searched and sorted. Taking something out of a project deletes nothing, and a deleted project leaves its files and recordings. An idea keeps the project it was made in; before, `projectId` was accepted and forgotten. Migration 042.
- A voice that is chosen in the app is taken up by a voice client within three seconds, and no longer within a minute.
- Ask VoxScribe (`docs/ask.md`, `/v1/ask`): a question answered from the person's recordings, documents, ideas, conversations and book library, with a citation for each sentence, a check of each sentence against its place, live steps, and an answer that goes on when its page is left. What is not connected is said in a sentence, and nothing else stands in for it. The graph is copied from Bookhound (Apache License 2.0, `NOTICE`). `VOXSCRIBE_ASK_MODEL` and `VOXSCRIBE_ASK_CHECK_MODEL` choose its models. Migration 041 adds `ask_runs`, `ask_searches` and `ask_library_reads`. The routes under `/v1/chat` are unchanged.
- Ask VoxScribe (`docs/ask.md`, `/v1/ask`): a question answered from the person's recordings, documents, ideas, conversations, book library, calendar, Apple Reminders, Things, reminders, promises and memory, with a citation for each sentence, a check of each sentence against its place, live steps, and an answer that goes on when its page is left. What is not connected is said in a sentence, and nothing else stands in for it. The graph is copied from Bookhound (Apache License 2.0, `NOTICE`). `VOXSCRIBE_ASK_MODEL` and `VOXSCRIBE_ASK_CHECK_MODEL` choose its models. Migration 041 adds `ask_runs`, `ask_searches` and `ask_library_reads`. The routes under `/v1/chat` are unchanged.
- What the assistant used its AI for (`docs/usage.md`): every call of a model leaves a row with the model, the purpose, the tokens, the time, how it ended and the cost, and no word of anybody. `GET /v1/usage` gives the figures of a day, a week or a month against the period before, `GET /v1/usage/calls` the newest calls and `GET /v1/usage/export` a CSV file. Your own models cost nothing and are shown in seconds; a paid model without a known price is never shown as free. `PUT /v1/usage/limits` sets limits in tokens or money: at 80 percent they say so, and past one that is set to stop, a model outside your machine is not asked. Migration 039 adds the tables `ai_usage`, `ai_usage_days` and `ai_usage_limits`.
- The local AI can be looked at (`docs/usage.md`). `GET /v1/runtime` names the engine's machine and gives one row for each model with a readable name, its uses, whether it is in memory, and the memory, quantization, parameters and context window that the model server reports. `GET /v1/runtime/activity` says how the newest reply was written: the first token, the tokens per second by the model server's own clock, whether the model had to be loaded, and at most 128 samples of when the words came. It is kept in memory only, for each person apart. `POST /v1/runtime/test` runs a short fixed test of the reply model, which gives way to a person who talks; `DELETE` stops it. The event `runtime.activity` tells a screen when to look.
- The weather is answered in a conversation (VOX-TLS-015): "will it rain tomorrow?", "what's the weather in London, Ontario this weekend?". The place comes from the question, the town set for the brief, a remembered "I live in ...", or one question back. Before, such a question went to web search. Set `VOXSCRIBE_WEATHER_PROVIDER=open-meteo` to turn it on.
- A person who is talking gets the models first: the summary of a finished conversation now waits until nobody has talked to the assistant for a minute (at most 15). Before, it could hold a reply up for 20 seconds.
- A profile for the person the data belongs to (VOX-PLT-017): `GET` and `POST /v1/me` (or `PATCH`) for their name, location and time zone, `/v1/me/picture` for a picture, and initials when there is none. It exists without any account, and its town is the default for the weather.
- `scripts/adopt_history.py` takes everything an engine kept without sign-in into the account of the person who signs in: every table the database has, in one transaction, with the rows counted. It replaces `adopt_legacy_data.py`, which left out conversations' turns, memory, reminders, commitments and runs.
- A tool's page knows what to do next (VOX-CTL-006, VOX-TLS-028). `GET /v1/tools/{id}` has a `guide`: the parts that have to work, each by itself, the next step for the person, what each action may do and whether it can be used now, words to try, and what the tool never does. `POST /v1/tools/{id}/check` uses each part once for real and says how each did. For Apple Calendar and Reminders it reads, and tells only counts. Each tool has one typed profile in `app/local/tool_pages/`.
- "Who is the author of AI-Powered Search" and "find the book Notes on Fog" are looked for in the person's own library and no longer on the
  web, when there is a library. A tool that only reads can be asked for its answer as data: `POST /v1/tools/{id}/look`.
- Ask your books anything the library can tell (`docs/tools/book_library.md`): the chapters of a book, what it is about, a page or
  three read out, the books of an author, what one book says about something. "Who wrote it", "show me more" and "next page" go on
  from the last answer. Facts, lists, chapters and pages are answered from the data with no model. What the books say takes one model
  call in place of two, and always names the book and the page: a sentence that no passage holds is not said. A book that is only
  near a subject is called the closest, never a yes. A page that is long is spoken in short and is whole on the screen.
- "Remind me what's on tomorrow", "remind me who wrote Hamlet", "remind me about the dentist": in the personal product these are
  answered now and set nothing. "Add a reminder ..." and "remind me at five to ..." are read back and set after a yes, as before.
- The calendar is asked in many more ways: "remind me of my upcoming appointments next week", "what do I have tomorrow", "am I free on Friday", "when is my next meeting", "this month", "next month". "Remind me of my appointments" is told now and sets no reminder.
- A question about one's own days is also heard as "walk me through my schedule for next week", "go over my appointments" and "what does my week look like", with "um", a repeated word, a day put right ("this week, sorry, next week") or the end of the wake phrase in it. "Remind me my appointments for next week" sets no reminder. Before, "walk me through my schedule" went to the reply model, which cannot see a calendar.
- By voice, more than three calendar entries are summed up first: how many, the first one, and "Shall I go through the rest?". A yes within 20 seconds reads the others. On a screen nothing changed. "For next week", said after a pause, belongs to the question before it. What came due while nobody listened is no longer told between a question and its answer.
- A tool that its server changed can be looked at and approved by the person (VOX-TLS-022 item 8): `GET /v1/tools/{id}/changes` shows the old words beside the new, `POST` approves that very version. Only the changed tool is held back; the others of the same server go on working. "Server" says that it answers when it does. Migration 040.
- Things, the to-do app on the person's own Mac (VOX-TLS-029): "what's in Things today", "how much do my subscriptions cost", "add buy milk to Things". The desktop app talks to Things' own MCP server and to the engine over `POST /v1/devices/link`, which it opens itself. The engine can ask it for four fixed things and nothing else. See `docs/tools/things.md`.
- `GET /v1/tools/{id}/now` gives what is there at this moment from the person's own data: the next seven days, open reminders, timers, promises, what is remembered, the newest brief, the weather where they live. `POST /v1/tools/{id}/setup` does the engine's part of the next step: it opens the calendar helper's window, or the right page of System Settings, on its own Mac. It installs and allows nothing.
- An answer can come with `cards` for a screen (VOX-RPL-014): an agenda, a checklist, or a preview of something that waits for a yes. A yes given on a screen names the preview it answers (`answers`), so it can be read in peace for two minutes, and a yes to anything else does nothing. By voice nothing changed.
- Add MCP servers yourself (VOX-TLS-027): any address, a look at the tools before anything is stored, and a tick for each one the assistant may use. "Ask Garden Notes about roses" asks it. A tool that its server changes is not called until it has been looked at again. See `docs/tools/added_connectors.md`.
- `GET /v1/tools/{id}` says how a tool is connected (MCP or built in, its server and address, who the data comes from), how it is set, the steps of its graph and how it did in the last week. `POST /v1/tools/{id}/check` asks it a fixed public question for real (VOX-CTL-006).
- One tracer for the whole platform (VOX-OBS-001, `docs/traces.md`): turns, runs, scheduled jobs, the steps of every tool's graph, tool servers, model calls and memory look-ups leave the same kind of record, with no word of anybody. `GET /v1/traces` and `GET /v1/traces/{id}` read them; they are kept for 30 days.
- Tools have graphs, drawn with LangGraph in one common shape (`docs/tools/README.md`). The weather and web search are the first. LangGraph is now part of the `connectors` extra too.
- The model that answers the person is reserved (VOX-AGT-004). The engine does not start when `VOXSCRIBE_LLM_MODEL` or `VOXSCRIBE_LIVE_MODEL` names the same model as `VOXSCRIBE_VOICE_REPLY_MODEL`, a run never calls it, and `POST /v1/models/{id}/select` refuses it with 409. The model server takes one request at a time for each model, so other work on it holds up every answer.
- `GET /v1/dashboard` says when the engine's data was last backed up: `health.backup`, from the folder in `VOXSCRIBE_BACKUPS_DIR` (VOX-PLT-016). It is `late` after 48 hours without a good one.
- Added the morning brief and the weekly review (VOX-AGT-016 to 018). "What's my brief?" says the first event and at most three things, ranked by rule from what the person stated: late promises, reminders, approvals, runs that ended, the calendar, and the weather. No model is asked. Every line has its source; a source that is not connected or failed is named and never guessed. `POST /v1/brief` makes one, `GET /v1/brief` has the latest with its age. It can be made every day at a set time (`PUT /v1/chief-of-staff/settings`, off by default); the next conversation is told once that it is ready. Mail is not connected yet. Personal product only.
- Added commitments (VOX-AGT-015): "I promised Sam I would send the slides by Friday", "Sam owes me the contract", "what did I promise Sam?", "mark that done", and `GET`, `POST` and `PATCH /v1/commitments`. Tasks drafted from a recording are suggestions until the person accepts them. One is closed only by the person or by its task being done, and the record says which.
- Added the person's priorities, people and noise (VOX-AGT-014). They are facts in shared memory, so they are on the Memory screen too.
- Scheduled work that stops is now said in the next brief, once (the brief itself and the upkeep of memory).
- Added the voice suite, `python -m evals.voice --engine <address>`: whole conversations with a running engine and its real reply model, on this machine or another. It says how many questions got an answer, how many went the wrong way, how many were lost, and how long the first sentence took, and it ends with an error when a threshold is missed (VOX-OBS-006, VOX-OBS-009).
- Health and the dashboard now name a configured model that is not installed. `GET /v1/health` has gained `providers.reply`, the model that answers a person, with a `reason` when a model is not ok, and is `degraded` without it. `GET /v1/dashboard` has gained `missingModels`, and its `models` can be `degraded`. `GET /v1/engine/status` lists the role `reply`. The engine's log names a missing model at the start. Until now they all said ok while the reply model did not exist and every answer failed.
- Conversations with the assistant are told apart from recordings. `GET /v1/meetings` takes `kind=recording` or `kind=conversation` (both without it), `GET /v1/meetings/{id}/turns` gives a conversation turn by turn, what was heard and what was answered, and `GET /v1/stats` counts `conversations` on their own and no longer among `meetingsTranscribed`. A conversation's title is now "Conversation"; it no longer holds a time in UTC.
- Added Apple calendars and Apple Reminders on the engine's own Mac (VOX-TLS-011, VOX-TLS-017): "what's on my calendar tomorrow", "add dentist to my calendar on Friday at three", "what's in my Apple Reminders". A small helper app (`helper/`) holds the permission and answers the engine on a private socket; only a person's click in its window asks for that permission. An entry is added only after a read-back and a yes, and nothing can be changed or deleted. Personal and IdeaScribe only.
- Added a voice client, `voxscribe-voice-client`, for a machine whose engine runs elsewhere (VOX-WAK-013, VOX-RPL-013). It hears the wake phrase, recognises the words and speaks the engine's sentences with the Caramel voice, and can be interrupted. Only text leaves the machine. It opens no port and needs no database. A request said after a pause ("Hey Vox", then the question) is heard whole: the end of the wake phrase is no longer taken for the first word, and the acknowledgement sound gives way to a voice. Reminders and timers set from it are said by it.
- `GET /v1/wake/state` and the `wake_state` event now say why nothing hears the person: `problem` is `no_microphone`, `no_speaker` or `no_sound`.
- Added `GET /v1/tools`: every tool the assistant has, with its group, its state, a reason when it is not ready, and its actions. It is derived from the tool records and the connector catalog.
- Added a runbook for developers in `docs/tools/`, one page per tool, and `python -m app.local.connectors.probe` to run one tool server from a terminal.
- Added the control plane's records and routes (VOX-AGT, VOX-CTL). `GET /v1/agents` lists five fixed agents with their state, tools and counts; each can be paused, resumed or stopped and a tool can be withdrawn. `POST /v1/runs` queues a background request once runs are turned on (`PUT /v1/agents/enabled`). Every run has an append-only journal whose records are chained by digest, so a changed record is found and named. Personal product only.
- Added approvals (VOX-AGT-006): `GET /v1/approvals`, `/approve` and `/decline`. A yes is bound to the exact arguments that were shown and is used once. It is refused when the arguments differ, when it was already decided, after 24 hours, and when the tool changed or was withdrawn.
- Added shared memory for the agents and the owner's controls over it (VOX-CTL-005): list, search, correct, confirm, delete, export and revoke under `/v1/memory`. Trust comes from the kind of source. What came from outside never becomes a fact or a routine, and never replaces one, until the owner confirms it.
- Added how the agents use that memory (VOX-AGT-013). Items are found by meaning with the engine's own embedding model, and by their words when it is down. One model call is given at most 3 profile blocks and 8 items, whatever is stored, and what came from outside is kept apart. A write that looks like an order to the assistant, a secret or personal data waits for the owner. Untrusted items nobody confirmed go after 30 days, a conversation's items 7 days after it ended, and episodes after 90 days unless a fact cites them. At night the local model draws facts from episodes; no agent reads one until it was given again twice or the owner confirmed it.
- The assistant now recalls in a later conversation what a person asked it to remember (VOX-RPL-006, personal only). "What do you remember about me", "what did I tell you about the dentist" and "when is my pottery class" are answered by rule from the records, with "I don't have that" when there is nothing, and "no, it's Tuesday now" corrects what was just read out. For other turns the reply model is given at most three items that bear on the question. Only what the person stated or confirmed is used.
- Fixed harmless things said with "remember that ..." sometimes waiting for confirmation: an identifier the engine adds could look like a telephone number to the scan.
- Added "remember that ..." and "forget that ..." as tools (`memory.remember`, `memory.forget`), each answered with a line that is true of what happened.
- Added `GET /v1/dashboard` and `GET /v1/traces/status`: counts over stored rows, never words. New events `agent.state`, `run.state`, `run.result`, `approval.waiting`, `approval.decided` and `memory.changed` carry identifiers and states only.
- Added background runs (VOX-AGT-001 to 011). A request that takes several steps is worked on beside the conversation by a coordinator and named roles, within limits on steps, tokens and time, and its result comes back as sentences the gate decided. Off until the operator installs the `agents` extra and the person turns runs on. Rules choose the tools for sums in steps, the person's library and web search; a model chooses a tool only after a recorded evaluation pass. What a run reads can add no tool and cause no change.
- With runs turned on, a turn hands a request that needs them to a background run instead of the delegate lane, on the engine's microphone and for a client elsewhere. "Cancel that" ends it and "what did you find?" gives its result. A turn that starts no run is unchanged.
- A change that waits can be answered by voice (VOX-AGT-006). "What's waiting for me?" reads it out, and only a yes in the next turn, to a read-back that was heard to its end, approves it, bound to what was read. A no, silence, another request or a correction declines. Migration 035 records which turn decided.
- `GET /v1/agents` names a model that is not installed and the agents that need it, and a run that needs it says so.
- Added the binding of a run's change to the person's yes inside the tool runtime (VOX-TLS-004): it runs once, only for the tool, record version and arguments that were approved.
- Added `python -m app.local.agents.verify`, which checks a run's journal offline against the audit rows, the approvals and the gate records.
- `GET /v1/runs/{id}/result` now marks the run delivered the first time and says `alreadyDelivered` afterwards.
- Added shared memory for the agents and the owner's controls over it (VOX-CTL-005): list, search, correct, confirm, delete, export and revoke under `/v1/memory`. Trust comes from the kind of source. What came from outside never becomes a fact or a routine, and never replaces one, until the owner confirms it. No agent writes memory yet.
- Added `GET /v1/dashboard` and `GET /v1/traces/status`: counts over stored rows, never words. New events `agent.state`, `run.state`, `run.result`, `approval.waiting` and `approval.decided` carry identifiers and states only.
- A voice client on another machine now has a real conversation with the engine (VOX-RPL-013, VOX-WAK-013). `POST /v1/voice/turns` takes `sessionId` and `turnId` beside the words, keeps the conversation, the facts a person stated and a read-back waiting for its yes from turn to turn, and answers the clock, reminders, timers, sums, repeat and length requests and closing phrases by rule, with no model call. Each sentence is on record in the gate's ledger before it leaves the engine. With `Accept: text/event-stream` a sentence is sent as soon as the gate has decided it, and a client that disconnects stops the reply. The JSON answer has gained `sessionId`, `turnId`, `route` and `endSession`.
- "What is 18 percent of 240?" is now worked out in the turn, by rule, on the engine's own microphone and for a client elsewhere (VOX-TLS-014).
- A reminder or timer set from a voice client elsewhere now reaches that client when it comes due and is not said on the engine's machine (VOX-TLS-008). The event `reminder.line` carries identifiers only; `POST /v1/reminders/{id}/line` gives the line once, decided by the gate. A line nobody fetched is said after the first reply of the next conversation.
- Added tools that run as separate programs beside the engine (VOX-TLS-013, VOX-TLS-022). Each one is started when it is first needed, is given only the settings it names, is stopped when idle and when the engine stops, and is replaced when it hangs, crashes or answers with too much. A tool that changed since it was approved is turned off with a reason. Every call goes through the same checks and audit row as any other tool, and the row names the connector. Install with the `connectors` extra. Health lists each one under `connectors` as ok, degraded or off, with a reason code.
- Added a calculator (VOX-TLS-014): exact decimal arithmetic, percentages, powers and square roots, with a rule-based matcher for spoken sums ("what is 18 percent of 240"). Personal and IdeaScribe only.
- Added read-only tools over a Bookhound library (VOX-TLS-016), personal only: find books, one book's details, find passages, read up to three pages. The engine is a client of Bookhound's own connector on the same machine, which Bookhound runs; it has no access to the library's database. The credential is entered on the Tools screen, kept encrypted, and read from nowhere else. `VOXSCRIBE_BOOKHOUND_URL` changes the address, which has to be on the loopback interface.
- Added a weather tool (VOX-TLS-015). Off until the operator names a provider (`VOXSCRIBE_WEATHER_PROVIDER=open-meteo`) and the person's privacy setting is "connectors". Only the place asked about and its coordinates, rounded to one decimal degree, leave the device.
- Every tool record now carries two privacy labels: whether its result is the person's private content, and whether a call sends composed text off the device (VOX-TLS-021).
- Added a store for connector secrets (VOX-TLS-023). `GET /v1/connectors` lists each connector with its state, `PUT /v1/connectors/{connector_id}/secret` stores or replaces a secret, and `DELETE` removes it. A secret is encrypted in the person's own schema with a key kept in the macOS login keychain. No route, error, log line, event or export returns it, in plain or encrypted form. The engine refuses to store one when the keychain cannot be reached, when it runs with authentication off, or in senior care and classroom, and says why. If the key is lost, stored secrets cannot be recovered and the connector asks for its secret again. `VOXSCRIBE_KEYCHAIN_PATH` names another keychain file.
- Added a fixed gain for an added Caramel voice (VOX-SPK-007). An entry in `voices.json` may carry `"gain_db"`, a number from 0 to 30. It is applied to that voice's audio after the model and before the loudness step, so it changes no word the voice says. A voice made from a quiet reference could speak clauses too low to hear, because a clause under the loudness step's floor is played as it came. A gain that is not a number in range refuses the profile by name.
- Added a way to add a Caramel voice (VOX-SPK-007). `VOXSCRIBE_CARAMEL_VOICES_DIR` names a folder of voice profiles with a `voices.json` that lists each one with its checksum and kind. A listed profile that passes its checks joins the voice list after the release's two voices, can be stored like them, and can be the default (`VOXSCRIBE_CARAMEL_VOICE`). A profile that is not listed, does not match its checksum, is not a voice profile, or is not of kind `designed` is refused by name and the release's voices still speak. A cloned voice or one resembling a real person is not accepted.
- The voice list and the speed setting now follow the voice that is speaking (VOX-SPK-007). `GET /v1/assistant/voices` lists that provider's voices and reports `speed_fixed`; the profile reports the voice in use and `speed_fixed`. With the Caramel voice a different speed is refused (a save that repeats the stored speed is accepted), an unknown voice is refused by name, and asking aloud for faster or slower is answered with a short notice. Each provider keeps its own voice choice (migration 027 adds `caramel_voice_id`).
- Added a choice of voice: `VOXSCRIBE_VOICE_PROVIDER=caramel` speaks with the Caramel-2 voice on Apple Silicon, and `kokoro` (the default) keeps the voice the assistant has today. The Caramel voice is loaded and warmed when the engine starts, never during a conversation, and its audio starts playing with its first piece.
- Added the Caramel voice settings: `VOXSCRIBE_CARAMEL_WEIGHTS_DIR` (where its provisioned weights are; unset means the standard folder), `VOXSCRIBE_CARAMEL_VOICE` (`caramel-2-female` or `caramel-2-male`, used when the stored voice is not a Caramel voice) and `VOXSCRIBE_CARAMEL_MEMORY_LIMIT_GB` (the memory it may use, 6 by default). An unknown value stops the engine at startup with the setting named.
- Health now reports the voice under `providers.tts`: the voice asked for, the one speaking, and the reason when they differ.
- Numbers, prices, percentages, dates, times, phone numbers and measures are now written out as words before any voice speaks them ("$24.50" is given to the voice as "twenty-four dollars and fifty cents", "3 pm" as "three PM"). This happens after the safety gate, for every voice, in every product and speaking style. What is shown, captioned and stored keeps the text as it was written.
- Added a check of whether a voice says what it was given: `python -m app.local.voice.fidelity --provider kokoro --provider caramel`. It speaks a list of test clauses for each product through the real voice, listens with the engine's own recognizer, and reports every clause where a number, date, time or dose word came back changed, dropped or added. `--clips <folder>` saves those clauses as audio so a person can listen. A flagged clause is heard a second time with digits allowed, and both hearings are shown. The first measured result is in `LIMITS.md`: Kokoro comes back clean apart from one recognizer artifact, and Caramel does not yet meet the bar.

### Changed
- Requirements documents (PRDs) are gone from the product: `GET` and `POST /v1/ideas/{id}/prd` are removed, an idea's export has none, and Ask no longer searches them. Documents that were saved are not deleted: the table `idea_prds` stays, is in `GET /v1/data/export`, and is emptied by an erase like everything else. The readiness `prd_candidate` keeps its key and is called "Strong".
- "No, leave it", "no, never mind" and "leave it" now end a reminder's question like a plain no (VOX-TLS-004). The reply model used to be asked as well, and once promised the reminder that had just been refused; such a promise without a receipt is now replaced too.
- The rule that no action is claimed without a receipt now also holds for claims in the reply model's own words, such as "Done, I set the timer" or "your appointment has been booked", and for mail (VOX-SAF-005). Before, only a list of fixed phrases was recognised, and eleven of fifteen such sentences were spoken. The same rule no longer replaces honest sentences that offer, ask, deny or tell ("I can set a timer if you like", "I've created a little rhyme for you"): fifteen of sixty-three were. `python -m evals.claims` checks both and runs in a second. The floor's version in the gate's records is `host-floor-v7`.
- With the Caramel voice selected, everything the assistant says is now in that voice: replies, thinking lines, farewells, cues and refusals. The old voice could be heard at the start of a reply and whenever Caramel was slow (CA07, PL71, VOX-SPK-008). Fixed lines are rendered once after the voice has loaded and kept in memory for that voice.
- Kokoro now speaks only when the Caramel voice cannot load at all, and then for everything. A clause Caramel cannot produce is tried once more on Caramel and then left unsaid; its text is still shown. See LIMITS.md.
- The Caramel voice is kept in memory between conversations with a short discarded clause, on the same interval as the other models (`VOXSCRIBE_VOICE_KEEP_WARM_S`).
- When the Caramel voice cannot run (not Apple Silicon, MLX not installed, weights missing or not matching their checksums, or a failed load), the engine still starts and speaks with Kokoro, and health says why.
- The pronunciation table is now kept per voice: a respelling is applied only to the voices it was measured on. Kokoro's entries are unchanged. Caramel gets the three of them that help it, and one of its own: metres, litres and their multiples are given to it in the US spelling, which it reads correctly.
- Each Caramel clause is converted to the playback rate and brought to one loudness as it streams, so quiet and loud clauses sound alike.
- A Caramel clause that runs far past the length its words need, or stops arriving, is cut off and recorded as not heard.
- Speech now reaches the speaker a clause at a time as its audio is made, through the streamed speech ports of voxscribe-core 0.7.0. A voice that produces audio in pieces starts playing with its first piece. Kokoro still delivers a clause as one piece, so how the assistant sounds and when it starts are unchanged.
- A clause counts as heard only when its last sample has played, whatever number of pieces its audio arrived in. After an interruption the stored reply and the next turn's context still hold exactly the clauses that were heard to their end.
- While a clause's audio is still arriving the speaker counts as playing, so a late piece is a short silence inside the clause and is not taken for the start of a new reply by the interruption detector.
- Stopping playback in the middle of a clause drops the rest of that clause's audio, including pieces not made yet.

### Bug Fixes
- Removing a source while it was read ended the reader for good, and nothing added later was read. A stop waited for ever when sources were still waiting. They are now taken up at the next start.
- A question in a conversation no longer hears that something "waits for your yes" when that something belongs to another scope than the person's own.
- An engine that is told to stop now stops. It waited without a limit for the event stream that every open app holds, so a restart left the old engine working on the same database as the new one: a run could be worked on by both. Open connections now get 3 seconds.
- A run works with a model that cannot be held to a JSON shape. Some builds, `gemma4:12b` on the MLX runner among them, answer such a call with 501, and every run that needed the model to plan failed at its first step. The shape is now asked for in words and the reply is checked as strictly as before.
- Fixed a plain question getting "I'm sorry, I didn't catch that" a few turns into a conversation in the natural style (VOX-RPL-001, VOX-RPL-005). The reply model put plain facts in the marker that hands a question to the search helper, and the rule that removes stage directions took the marker for one, so nothing was left to say. The marker is now read before that rule, only a question about something that changes from day to day is handed on, the instructions say so, and a reply with nothing to say is asked for once more. The log names the rule that left nothing, never the words.
- Fixed the times of a turn not being stored, and with them the end of the turn and of the reply, on a machine that had been running for more than 24 days.
- Fixed the clock and the date the reply model is given being in UTC when no time zone was set. They now use the machine's own zone, as reminders and timers already did. `VOX_TIMEZONE` still wins.
- Fixed the first reply to a voice client elsewhere being slow after a start. The reply model is loaded with its instructions when the engine starts and kept ready (`VOXSCRIBE_VOICE_KEEP_WARM_S`).
- Fixed the voice host starting again every second on a machine with no microphone, asking the reply model for work each time and showing "armed" in between. A missing microphone is now a named state, looked for again every few seconds, and used when it appears without a restart. A microphone that stalls or goes silent is no longer shown as armed (VOX-WAK-011).
- Fixed failures in the voice host reaching the log without saying where they happened. A failure is now logged with its type and place, and without its message, which can hold what a person said.
- Fixed a web page being able to end the marked block its text was placed in and speak to the reply model as if it were the engine. Search results are now a message of their own after the instructions, never part of them, and nothing in them can read as the closing marker.
- Fixed the reply model being asked at a fixed address whatever `OLLAMA_HOST` said.
- Fixed `POST /v1/voice/turns` going on after a refused sentence. A refused or replaced sentence now ends the reply, as on the engine's own microphone, and a gate that is down gives the policy's fail-closed line instead of an empty sentence.
- Fixed the Caramel voice reporting ready a moment before its worker was free. A keep-warm touch made in that moment was skipped.
- Fixed replies starting late whenever the minute had changed since the last one. The clock time stood at the top of the reply model's instructions, so the model read all of them again; the date stays there and the time is now said just before the person's words. The model also reads the session's instructions when the session opens, while the first request is still being spoken (PL75, VOX-RPL-007).
- Fixed a person's words being thrown away when the recognizer was slow. A turn whose transcript had not arrived within the limit, and which had no partial text yet, was treated as holding no words; the transcript landed moments later and was stored unanswered. The engine now waits for it. The models are also no longer touched at the wake phrase when they were touched a moment before, which competed with recognising the first request (PL70, VOX-WAK-008).
- Fixed the assistant, in its natural speaking style, sometimes telling a person they had said something they never said ("You said you got a new puppy today"). The style examples in its instructions were written as a conversation and a small reply model answered them. They now state no fact about anyone, the instructions say that only this conversation is known, and an unclear or cut-off sentence gets "say that again?" instead of a guess.
- The reply request is smaller in the natural style: the date and time are said again before the person's words, not the whole set of instructions.
- Fixed the first request after starting, or after a few idle minutes, being slow or lost. The recognizer for a conversation's words is now loaded before the first wake phrase (only the small wake-check model was), and while the assistant waits, the recognizer, the reply model and the voice each do a moment of work every minute so none has been unloaded when a person speaks. The reply model and the voice are also woken the instant the wake phrase is heard. `VOXSCRIBE_VOICE_KEEP_WARM_S` sets the interval; 0 turns it off.
- Fixed words being lost when said just after the acknowledgement sound or the end-of-turn sound. The microphone was muted for the whole length of the sound file, about two seconds, most of which is silence; it is now muted only while the sound can be heard, plus the room's decay.
- Fixed the thinking line ("let me see") playing in front of an answer that was already worded, which made the answer later. The line is now said only when the reply model has produced no words by the time it is due.
- A conversation that ends on its own, because nobody spoke, now plays a closing sound, so a person can tell the assistant has stopped listening and needs the wake phrase again.

## What's New in VoxScribe Server 0.12.0

Release of 2026-11-20. Uses voxscribe-core 0.6.0. No database migration.

### New Features
- Added a speaking signal for voice replies that carries the words as they are spoken, making it possible for an app to show the reply and animate its companion while the assistant talks.
- Improved the natural spoken style with a warm, curious companion personality that knows its name and talks like a friend instead of a product description.

### UX Improvements
- Improved spoken replies by leaving out stage directions such as "(singing)" or "[Chorus]" instead of reading them aloud.
- Improved spoken replies by dropping sentences that describe the assistant as a program built for a purpose, while still saying plainly that it is an AI when asked.
- Improved spoken replies by stopping at a natural length, so a long answer no longer runs on.

### Bug Fixes
- Fixed replies being cut off the moment they started when the assistant's own voice reached the microphone.
- Prevented the assistant from answering its own words after a cut-off reply, so the person's question is answered again instead.
- Prevented an echo of the assistant saying "thanks" from ending the conversation.

### Changed
- Interrupting the assistant now needs a voice clearly louder than the assistant's own echo in the room, and is not judged during the first moments of each reply.

## What's New in VoxScribe Server 0.11.0

Release of 2026-11-19. Uses voxscribe-core 0.6.0. No database migration.

### New Features
- Added a natural spoken style for personal and IdeaScribe modes, making the assistant answer the way a person talks instead of reading out stock assistant phrases.
- Added brief reactions such as "Oh", "Ah" or "Hmm" at the start of a reply when they fit, never the same one twice in a row.
- Added a short thinking line such as "Let me see" when a reply is slow to start, so a pause never sounds like the assistant stopped listening.
- Added spoken endings, making it possible to finish a conversation by saying "that's all", "I'm done", "bye" or "stop" and hear a short farewell.
- Added an audition command that plays every reaction, thinking line and farewell, making it easy to hear each one and remove any that sound wrong.
- Added a setting to choose the plain or natural spoken style per device, with senior care and classroom staying plain by default.

### UX Improvements
- Improved pronunciation of "mm-hmm", "mhm", "mm" and "aww" so the voice no longer spells them out letter by letter.
- Improved interruptions so that saying "stop" or "wait" while the assistant is talking silences it and keeps the conversation open.
- Improved the first reply in a conversation so captions appear only for speech the assistant actually used.

### Bug Fixes
- Fixed the first reply of a conversation waiting up to eight seconds after the person had finished speaking.
- Fixed long first questions being cut off before the person finished.
- Fixed the end of the listening chime being heard as the person's speech.
- Fixed a single word or a burst of noise ending the whole conversation.
- Prevented a loud room from keeping a conversation open indefinitely when nobody is speaking.

### Changed
- Background noise no longer extends how long the assistant waits for the next turn; only recognised speech does.
- In natural style, the short "hm" sound before every reply is replaced by a thinking line that plays only when a reply is late.

## What's New in VoxScribe Server 0.10.0

Baseline release of 2026-11-19. Uses voxscribe-core 0.6.0. Starting this version applies migrations
020 to 026 to the database it is pointed at; all seven only add.

### New Features
- Added tenant isolation to the voice path: a device belongs to the person who arms it, and a voice session, its conversation, its tool calls and its reminders are stored in that person's schema.
- Added `POST /v1/tickets`: a short-lived, single-path ticket for opening a socket or an event stream, so a session token is no longer sent in an address. Access tokens must carry `typ: "access"`, and browser origins are checked.
- Added one safety path for speech: the host's gate delegates to core's policy gate, and every decision is kept in the append-only `gate_records` table.
- Added a typed event envelope (`v`, `id`, `type`, `sessionId`, `seq`, `data`) with one stream per tenant, replay from the last event received, and `stream.reset` when replay is not possible.
- Added a new first stage for the wake phrase: a speech-onset detector with a recognizer pass primed with the phrase, beside the keyword spotter. "hey vox" must begin the utterance.
- Added `POST /v1/wake/start`, which starts a voice session with no wake phrase, for a button in an app.
- Added the conversational pace as a setting: the pause that closes a turn comes from the product profile's `end_of_turn_pause_s`, or `VOXSCRIBE_END_OF_TURN_PAUSE_S`.
- Added a tool registry: one declarative record per tool, checked at start-up, with an audit row for every call and a receipt for every executed write. A reply may claim an action only when that turn has a receipt for it.
- Added one network rule for every remote tool: refused in senior care and classroom, refused when the profile turns the network off, and refused unless the tenant's privacy setting allows connectors.
- Added reminders and timers by voice: a reminder is read back and saved only on "yes", a timer starts at once, and both can be listed and cancelled by voice. Times are parsed and read back by `voice/spoken_time.py`.
- Added a scheduler that delivers due reminders and timers with no session open, after a restart, and without sound during quiet hours; `GET /v1/reminders`, `DELETE /v1/reminders/{id}` and the `reminder.due` event.
- Added the `meeting.pipeline` event and `GET /v1/meetings/{id}/pipeline`: the transcript, summary and tasks steps after Stop, each working, ready, failed or skipped with a reason code. Added the `meeting_steps` table (migration 023).
- Added `POST /v1/wake/stop` (End) and `POST /v1/wake/mute` (Mute) for a running voice session; `GET /v1/wake/state` reports `muted`.
- Added a machine-readable contract in `contract/` (`openapi.json`, `events.json`, `websocket.json`, `errors.json`), written by `python -m contract.export` and checked by the tests.

### Bug Fixes
- Fixed "Ask about this scribe" answering from a search over every source instead of the scribe's transcript, and chat searching through a connection of its own outside the tenant pool.
- Fixed the chat reply stream breaking on backslashes and control characters, and holding the event loop while the model generated.
- Fixed regenerating a summary, which never ran the model and left the summary pending; a regenerate while a summary is being written now attaches to that run.
- Fixed a task drafting timeout being logged with no reason; it is now `model_timeout` on the pipeline and can be retried with Generate.
- Fixed a saved reminder being followed by "I couldn't set that", a failed save being confirmed, and "timer set" being said without a timer.
- Fixed the assistant not answering after waking: a turn that begins with speech is now seen, and a first turn with words heard is answered when its wait runs out.
- Fixed the health route failing under isolation when no tenant was in scope.
- Fixed the delegate lane spinning when every pending write had already finished.
- Fixed a search warning that could log the query.

### Changed
- Changed the test suite to run in a dedicated `ideascribe_test` database and to refuse the development databases. An engine or a test run migrates the database it is pointed at.
- Changed migrations to expand-only: a migration may add, never drop or rename. `tests/test_migration_files.py` enforces it.
- Changed which privacy setting governs web search by voice: the tenant's stored setting, not the environment variable.
- Changed the gate's replacement line for an unbacked action claim to "I haven't set anything." (floor version `host-floor-v3`).

### Known Issues
- The first turn of a session does not close on the pause; it runs to its eight-second wait.
- A one-word turn outside a pending question ends the session with no reply, and in the first turn deletes the conversation after its captions were published. "stop" is not an ending phrase.
- The idle wait after a reply is extended by loud sound, not only by recognised speech, so the end of a session is not predictable.
- No event says that a session ended or why, and there is no single session state: `wake_state` knows off, armed, listening and error only.
- `wake_state` and the `/v1/wake/*` responses use `snake_case` fields (`meeting_id`); the other events and routes use `camelCase`.
- A refused web search ends the turn with the refusal line; the reply model is not asked instead.
- A failed refresh of the identity service's keys is retried on every request with no back-off, and logs no reason when the cause is a timeout.
- Reminders, timers and the scheduler have not been run with real audio. "set an alarm" is not recognised. The time zone is the machine's.
- The Dockerfile has never been built. The workflow in `.github/` runs the tests (which include the contract check) and the undefined-name lint, and has not yet run on GitHub; a full lint (173 findings) and a type check are not part of it.

## What's New in VoxScribe Server 0.9.0

### New Features
- Changed the wake phrase to "hey vox" behind a two-stage gate: a session starts only when the detector holds the phrase for two consecutive frames, at least 30% of the last second is voice, and a short Whisper pass confirms the phrase. "Hey jarvis" no longer wakes the assistant.
- Added two wake detectors behind one interface: an open-vocabulary keyword spotter that takes the phrase as plain text (the default) and an openWakeWord model trained on synthetic "hey vox" clips, selectable with `VOXSCRIBE_WAKE_DETECTOR=oww`.
- Added a capture watchdog that reopens the microphone stream when it stalls, delivers only digital silence, or the default input device changes, making the assistant recover automatically from hardware interruptions.
- Added quiet hours so the assistant stays silent during configured overnight windows, recording each rejected wake without playing a sound or opening a session.
- Added `POST /v1/wake/power` so the app can notify the engine of system sleep and wake events, keeping the microphone stream in sync with the device power state.
- Added a profile system with per-deployment configuration for wake sensitivity, reply style, guardrail level, network access, and enrollment requirements, loadable from YAML with no code changes.
- Added `GET /v1/assistant/profile`, `PATCH /v1/assistant/profile` and `POST /v1/assistant/profile/reset` so the assistant name, wake phrase, voice, speed, and system prompt can be changed at runtime with no restart.
- Added `GET /v1/assistant/voices` listing the available TTS voices for use in the settings screen.
- Added acoustic echo cancellation using the WebRTC AEC3 algorithm, so the assistant no longer hears its own replies through the microphone, making self-triggered sessions significantly less likely. `VOXSCRIBE_AEC_ENABLED=true` to enable; noise suppression is `VOXSCRIBE_NOISE_SUPPRESS_ENABLED` and off by default (raises WER on fan fixture).
- Added a background delegation lane that routes web searches and long lookups to a background task while the assistant keeps answering simpler follow-up questions immediately.
- Added native reminder and timer support: saying "remind me to call Alex at 3pm" creates a local reminder that fires at the next turn after the scheduled time, with no false confirmation when no action was taken.
- Added spoken controls so pacing, volume, reply length, hold, and repeat can be adjusted by voice during a session without interrupting the conversation.
- Added a session memory store that extracts facts from each turn and injects them as context for the next reply, so the assistant can use the person's name and preferences throughout a session.
- Added clause-level TTS streaming: synthesis of the second clause starts while the first clause is playing, reducing the gap between the end of the LLM reply and the start of the spoken answer.
- Added a tray state indicator that updates every two seconds to show the engine state (listening, speaking, follow-up, hold, and others) as a tooltip on the menu bar icon.
- Added an assistant settings screen in the app for changing the wake phrase, name, voice, and speed, wired to the new profile API.

- Added a delegate lane (`app/local/voice/delegate_lane.py`): a request that needs a web search is answered with "I'm looking that up, it'll take a moment" and runs as a background task, so the next question is answered while the search is still going. The result is spoken after the reply to a later turn, or when asked "what did you find?". A result that has waited longer than the stale limit (`STALE_RESULT_S`) is offered ("want me to run it again?") instead of read out.
- Added spoken cancel and change for a background task: "cancel that", "never mind", "forget it" and "stop searching" stop it and nothing is spoken later; "actually, ..." and "search for ... instead" replace it and only the new result is spoken.
- Added the `delegate_tasks` table (migration 017), one row per background task with its status and result, and a `task_id` column on `tool_calls` so every tool call names the task that made it.

### Bug Fixes
- Fixed the acknowledgement chime being transcribed as the user's first words, which caused the assistant to reply to its own sound at night; the chime is now muted in the capture signal for a window after it plays.
- Fixed sessions opening from a single noisy frame with no actual speech; the two-stage gate now requires patience, voice activity, and a phrase match before a session starts.
- Fixed the turn detector closing turns early by measuring pause length against engine uptime instead of stream time; pauses are now measured against the audio clock, so long mid-sentence pauses no longer cut off the speaker.
- Fixed the assistant claiming to set reminders or alarms when it had no tool for them; spoken sentences that claim to have taken an action without a matching tool call are replaced by a fixed clarification phrase.
- Fixed the assistant speaking at night and during other quiet periods by enforcing configurable quiet hours and checking the system power state before arming.
- Prevented sessions from persisting when no real speech was detected: a turn that the speech guard blocks on the first attempt silently discards the meeting row and returns the assistant to standby.

### Changed
- Replaced the wake loop with a ports-and-adapters voice host that wires ten typed session ports to swappable adapters, isolating the core voice logic from sound libraries, database drivers, and platform calls.
- Changed the debug trigger endpoint (`POST /v1/wake/trigger`) to require a `--debug-trigger` flag at startup, preventing accidental wake events from local processes in production.
- Removed the browser-based speech recognition fallback from the app; the Python engine handles all voice input.
- Requires voxscribe-core 0.5.0. The `wake` extra includes `pywebrtc-audio` for AEC; without it the engine runs with the time-based echo guard only.
- The reply model no longer has a tool path: web search moved from the reply turn to the delegate lane's thinker. The reply model's prompt asks it to emit `[DELEGATE: <request>]` for questions it cannot answer without a search; the marker is never spoken.

## What's New in VoxScribe Server 0.8.0

### New Features
- Added two live turn detection modes, `VOXSCRIBE_LIVE_VAD_MODE=silero` and `heuristic`, which segment speech with core's shared speech activity capability under its segmentation policy; the default stays `adaptive` and `silero` refuses to start with the reason when its model or runtime is missing.
- Added `at_ms`, `p` and `detector` to the live socket's `vad` message, so old clients keep reading `type` and `speech` while new ones get richer timing and probability data.
- Added an opt-in `vad.level` message (`levels=1` on the live URL, at most 10 per second of audio) that carries the detector's latest speech probability for a live level meter.
- Added `speech_activity` to `/v1/health`: the detectors this machine can run, the configured live mode and the spec version.
- Added a live turn detection evaluation script (`scripts/eval_live_vad.py`) that scores every mode on the baseline fixture with fan noise and noise-only clips and writes `results/eval-live-vad.json`.
- Added multi-turn conversations to the voice assistant: after answering, it stays listening for the next question for up to 20 seconds, so a full back-and-forth exchange needs only one wake phrase.
- Added stop-phrase recognition so saying "thank you vox", "bye vox", or similar phrases ends the conversation and returns the assistant to standby without waiting for the idle timeout.
- Added speculative response start that begins generating the reply while speech recognition is still finishing its final pass, reducing first-audio latency from around 4.7 seconds to around 2 seconds on a warm device.
- Added a no-authentication mode for development and testing, letting the engine accept WebSocket and trigger connections without requiring a token.

### UX Improvements
- Improved engine log output to show a structured timestamp, log level, and component label on every line, making it faster to identify which part of the voice pipeline each message came from.

### Bug Fixes
- Fixed voice-session recordings left open by a server restart appearing as interrupted sessions, which prompted a spurious resume dialog on the next app launch.
- Fixed the wake trigger endpoint returning before the meeting identifier was available, causing callers to receive an empty meeting ID.
- Fixed voice reply events not being forwarded to open WebSocket connections, so live session listeners now receive spoken response text as it arrives.

### Changed
- Changed the wake-word model setup so it loads only when the listener first activates, removing openwakeword and onnxruntime as declared install extras.
- Changed the live connection to log one summary per recording (seconds of audio and speech, utterances, recognizer time, mode and detector) at the end of each session.

## What's New in VoxScribe Server 0.7.1

### Changed
- Changed the voxscribe-core dependency to resolve from a tracked wheel file rather than a sibling source directory, so installs are reproducible without the separate repository being checked out.

## What's New in VoxScribe Server 0.7.0

### New Features
- Added multi-turn conversations to the voice assistant: after answering, it stays listening for the next question for up to 20 seconds, so a full back-and-forth exchange needs only one wake phrase.
- Added stop-phrase recognition so saying "thank you vox", "bye vox", or similar phrases ends the conversation and returns the assistant to standby without waiting for the idle timeout.
- Added speculative response start that begins generating the reply while speech recognition is still finishing its final pass, reducing first-audio latency from around 4.7 seconds to around 2 seconds on a warm device.
- Added a no-authentication mode for development and testing, letting the engine accept WebSocket and trigger connections without requiring a token.

### UX Improvements
- Improved engine log output to show a structured timestamp, log level, and component label on every line, making it faster to identify which part of the voice pipeline each message came from.

### Bug Fixes
- Fixed voice-session recordings left open by a server restart appearing as interrupted sessions, which prompted a spurious resume dialog on the next app launch.
- Fixed the wake trigger endpoint returning before the meeting identifier was available, causing callers to receive an empty meeting ID.
- Fixed voice reply events not being forwarded to open WebSocket connections, so live session listeners now receive spoken response text as it arrives.

### Changed
- Changed the wake-word model setup so it loads only when the listener first activates, removing openwakeword and onnxruntime as declared install extras.

## What's New in VoxScribe Server 0.6.1

### Bug Fixes
- Fixed audio frames sent during the final seconds of a recording being silently dropped by adding an end-of-audio handshake that holds the connection open until the engine confirms all frames are queued.
- Fixed per-session ring statistics being invisible in logs by promoting the end-of-session stat line to warning level.

## What's New in VoxScribe Server 0.6.0

### New Features
- Added real transcript import: a pasted text or a transcript file (.txt, .md, .srt, .vtt) becomes a finished scribe with a line for every cue or paragraph, keeping times and speaker names where the file has them.
- Added importing a YouTube link from the video's captions, with the video's title, when connectors are allowed.
- Added reading web pages added as sources: they are now fetched and indexed, and a page that cannot be read ends in an error with the reason.

### Changed
- Changed importing an audio file to answer that it is not available yet, instead of saving made-up text.
- Changed an import that fails to remove the scribe it started, so no empty scribe is left behind.

### Fixed
- Fixed imports of files and YouTube links saving the placeholder text "Imported file content" and "Transcribed YouTube video".
- Fixed web page sources being marked ready without ever being read.
- Fixed ingestion and retrieval in a throwaway test schema reading and writing the shared one.

## What's New in VoxScribe Server 0.5.0

### New Features
- Added separation between people: with an identity service configured, the engine verifies who is calling and keeps each person's data in a schema of their own, so one person can never see or change another's scribes, sources, ideas, projects, tasks, chats or settings.
- Added one atomic edit commit for a scribe (`POST /v1/meetings/{id}/edits`): its title, project, transcript lines, summary and tasks are changed together or not at all, each with the revision the editor saw, and a retry with the same Idempotency-Key is applied once.
- Added a revision to the scribe, the summary and each task so a stale edit is refused instead of overwriting, and the ability to edit a summary by hand, which marks it as edited.
- Added tasks: a to-do list for each scribe with a status (To do, In progress, Done), an owner, a due date and a project, written by hand or drafted by the AI from the transcript and the scribe's project, with a list across scribes that can be filtered by status or project.
- Added the ability to move a scribe into a project, or out of it, from the scribe's own update.
- Added `scripts/adopt_legacy_data.py` to copy data stored before separation into one person's own schema, and a script that puts two sample scribes and their projects into the development database.

### Changed
- Changed the live event stream, the live meeting events, the Google access token, background jobs, source ingestion and the chosen models to belong to one person each, so nothing is shared between people.
- Changed regenerating a summary that a person edited to need an explicit confirmation.
- Changed the delete-all-data call to cover every table, and to act only on the caller's own data.
- Changed the fake embedder to the width the database expects, which fixes ingestion in the built-in test engine.

### Fixed
- Fixed the AI giving no answer on models that reason before replying, by allowing them room to finish.
- Fixed ingestion and retrieval opening their own database connection that ignored any per-person setting.

### Prevented
- Prevented a database call from running with no person in scope when separation is on.
- Prevented tokens signed with another algorithm, another issuer or audience, or a refresh token from being accepted as identity.

## What's New in VoxScribe Server 0.4.0

### New Features
- Added a details report for the engine (version, running time, AI runtime, database connection and schema version) on its own address, so the frequently polled status stays small.

- Added a script that puts two sample scribes and their projects into the development database, and removes them again.

### Changed
- Changed the status report so each model has its own state (ready, on demand, not downloaded, error, starting), and the whole is the worst of them.
- Changed the status report to say "error" instead of "degraded", and to stop sending the engine version, running time, runtime and database.
- Changed the health report to name the kind of database instead of the database itself.

### Fixed
- Fixed the status report not showing an error when the database was down while using the built-in test engine.

### Prevented
- Prevented any database or environment name from leaving the engine in the status, details or health reports.

## What's New in VoxScribe Server 0.3.0

### New Features
- Added the engine's own health to the status report (its version, how long it has been running, and the database), all read from the running engine.
- Added a status report of the on-device AI that lists what is installed and what is in memory right now, so the app can show whether it is ready.
- Added a way to start the on-device AI from the app when it is not running, without ever starting a second copy.

### Bug Fixes
- Fixed the engine reporting a made-up version number instead of its real one.
- Fixed timestamps that apps could not read, which broke the Scribes list.
- Fixed an installed embedding model being shown as not installed.
- Fixed no model being shown as selected for the main and live work, and a chosen model being forgotten after a restart.
- Prevented choosing a new main model from leaving the old one also marked as main.

## What's New in VoxScribe Server 0.2.0

### New Features
- Added the ability to rename a label, delete a chat thread, list the sources attached to a meeting, and open a single project.

### Bug Fixes
- Fixed requests with unusual characters or oversized page sizes crashing the engine instead of being refused politely.
- Fixed unknown addresses and wrong methods answering in a different format from every other error.
- Fixed deleting a project or an idea answering with a body that browsers and proxies are not allowed to expect.
- Fixed idea extraction claiming to run when it could not, and it now says clearly that it is not available yet.
- Prevented blank or oversized names and titles, unknown idea types, ideas pointing at missing projects, and negative note times from being saved.
- Prevented an engine with a broken part from starting and looking healthy.

## What's New in VoxScribe Server 0.1.1

### Bug Fixes
- Fixed every save of notes erasing the enhanced notes, including ones you had edited.
- Fixed meetings that stopped automatically after silence staying in processing forever.
- Fixed meetings left in processing by a restart by finishing them at startup.
- Fixed stopping a meeting twice changing its end time or sending a finished meeting back to processing.
- Prevented two meetings from recording at the same time, and prevented a finished meeting from being started again.
- Prevented a late recognizer update from replacing a line you had edited.
- Prevented live connections from being cut by idle timeouts with a regular heartbeat.

## What's New in VoxScribe Server 0.1.0

### New Features
- Added a local meeting engine that records, transcribes, and stores every meeting on your own computer, making it possible to keep conversations private.
- Added live transcription with provisional lines that settle as you speak, so the transcript keeps up with the conversation.
- Added shorthand notes that are enhanced into clear notes using the live transcript, with a link from each line back to where it was said.
- Added automatic summaries when a meeting ends, and a way to update a summary on demand.
- Added transcript editing for published meetings, with a saved history of every change and protection against two people overwriting each other.
- Added a stored project on each meeting, making it easier to organize work by project.
- Added paging through very long transcripts, making hours-long meetings quick to open.
- Added searching words across all transcripts.
- Added meeting details such as origin, duration, word count, number of lines, and publish time, making each record complete.
- Added import of meetings from text, files, audio, and YouTube links.
- Added sources you can search and ask questions about, with answers that cite the passages they used.
- Added idea extraction with projects, readiness scoring, and PRD generation from your conversations.
- Added Google Drive and Calendar connections that keep their access on your device.
- Added model management with download progress and usage figures showing what ran locally.
- Added export of a meeting as Markdown with its notes, summary, and transcript.

### Bug Fixes
- Fixed transcripts keeping half-finished lines after a meeting was published.
- Prevented a transcript word count from going out of date when an edit and a publish happened at the same time.
- Prevented one person's older edit from silently replacing a newer one.
- Prevented unknown projects from being attached to a meeting.
