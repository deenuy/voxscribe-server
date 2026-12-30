# Feeds, and what Vox says while it looks something up

Two things that belong together: what the person follows is fetched before they ask, so that the answer is there at once;
and when a lookup does take time, Vox says something useful instead of going silent. Both are behind one switch,
`VOXSCRIBE_FEEDS`, off in code, and both are the personal product's only.

## Feeds (`app/local/feeds/`)

A feed is one adapter: `fetch(window, prefs)` gives items in one form, and it says how often it is brought and how long
its items stay good. Items are kept in the person's own database (`feed_items`, migration 062): one row for one title in
one country, because the day and the services differ by country.

| File | What it does |
|---|---|
| `items.py` | the rows, what the person follows (`feed_settings`), and what a lookup asked them (`lookup_prefs`) |
| `tmdb.py` | films and series from TMDB, with the operator's key |
| `movies.py` | the question rule, the answer from what is kept, and the bringing |
| `refresh.py` | brings every feed once a day, and on Thursday at six in the evening for the films of Friday |
| `service.py` | starts and stops it with the engine |

To add a feed: write its adapter beside `movies.py` and add one line to `refresh.FEEDS`.

### Films and series

"What movies are out this Friday?", "any new series on Netflix this week?" and "what should we watch?" are recognised by
rule (`movies.asks`). The answer is made from the rows, with no model and no call to anybody:

- by voice, three titles with one reason each, and one from each of the person's countries when that country has any;
- in the chat, the whole list under them. A spoken turn's row in the chat history holds the whole list too.

The country is named only when it matters: when the days or the services differ, or only one country has the title.
A title, a day or a service is said only when a row holds it. No plot is told.

Where the rows come from:

1. **TMDB**, when the operator set `VOXSCRIBE_TMDB_KEY` (a v3 key or a v4 read token; never logged, and no route gives it
   out). One question for each country and kind, then one for each title. What leaves the device: a country code, two
   dates and the number of a title. TMDB tells where a title can be watched now; what a service announces for the coming
   days is added from one web search for each country.
2. **A web search**, without a key: one search for each country, one after the other. The local model lists the titles,
   and code keeps a title only when a result writes it out, and a service only when the same result names it. Such a
   row has no day. The list says where the key goes.

When a bringing fails, what was kept before is told with its age, for up to eight days. When nothing is kept, the
question is looked up like any other, and the feed is brought beside the turn for the next time.

`GET` and `PUT /v1/feeds/settings` hold the countries (CA, US and IN until changed), languages, services, kinds of film,
and how much Vox says while it looks. `GET /v1/feeds/movies` shows what is kept; `POST /v1/feeds/movies/refresh` brings it now.

## While a lookup runs (`app/local/turns/bridge.py`)

For every lookup that leaves the turn: the web, a place near the person, films on a miss. A `Lookup` record says how long
that kind usually takes (the middle of its last twenty runs, and a guess until there are three), whether it can be
cancelled, and what it may ask about.

| Usual wait | What Vox says |
|---|---|
| under 1.5 s | nothing: the answer comes |
| 1.5 to 4 s | one short line that says what is being looked at |
| 4 to 20 s | one question whose answer the lookup can use, or the line when there is none to ask |
| over 20 s | how long it will be, and that the answer will be in the chat |

- A ready answer is never held back for a line or a question.
- At most one question for one lookup. Not one that was asked in the last seven days, and not one the person answered lately.
- The answer is kept, named back ("Got it, thriller"), and used: the lookup is begun again with it, and the films that
  are kept are ranked by it for the evening. With shared memory on it is also kept as something the person said.
- No question when the words are about health, money or bad news, after "just tell me" in the session, or with the
  setting on `off`. "Never mind" cancels, as before.
- A result that arrives while the person speaks waits for their next turn, and is in the chat either way.
- The log holds, without words: the kind of lookup, the expected and the real wait, what was said, and whether the
  question was answered.

## The spoken reply model

`VOXSCRIBE_VOICE_REPLY_MODEL` names it. A model that the model server does not have is answered for by `llama3.2`, so a
setting for a model that was never downloaded costs no reply. For a model that can think first, thinking is turned off,
and anything between `<think>` and `</think>` is left out of what is spoken.
