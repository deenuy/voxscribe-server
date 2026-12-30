# Google Maps

## What it does

Three things: places near the person, how long a way takes, and the weather. Places: "a massage therapist within 5 km, free 4 to 8 pm". Personal product only, with `VOXSCRIBE_PLACES`
and one Vox on. The voice says the first three, the chat shows up to five with links.

## How it works

The question is read by rule (`app/local/ask/nearby.py`). Code then calls the tool `search_places` of Google's Maps Experience agent tools
over MCP, with the person's request and the time they said as the text, and the middle of their town with a distance (5 km when none was
said) as the place to look around. No model chooses the tool, sees its definition or writes its words. When they are free comes from their
calendar and stands beside it. The answer is written by code.

**A way** (`maps.way`, VOX-TLS-031): "how far to reach the cinema in Norwick", "when should I leave to get there by 7". `app/local/places/where.py` reads the
question by rule and `app/local/places/travel.py` finds the places and the way. By voice, in the chat and over the API alike: [how](../places.md).
**The weather** (`maps.weather`): now, today and tomorrow, at the home address or in a named town. The other source answers for a week and when Google does not.
**Saved places** (`app/local/places/saved.py`, table `saved_places`, `GET/PUT/DELETE /v1/me/places`): what the person typed, and Google's id of the place they
picked. An address goes to Google when one of these is asked for. It is in no prompt, no web search and no log; a model is told the names of the places only.

Without a key, over the day's limit, or on any fault, the map of OpenStreetMap answers (docs/places.md), and after it the web search.

## Files

- `app/local/places/travel.py`, `where.py`: the way somewhere, and how it is asked for and said
- `app/local/places/maps.py`: the question, the answer and its two forms
- `app/local/places/kept.py`: what may be written down of what was said
- `app/local/tools/google_maps.py`: the record `maps.search_places`, the key, the limit and the call
- `app/local/connectors/client.py`: the MCP client
- `app/local/answer_blocks.py`: the block `map_places` for the chat

## Inputs, outputs and limits

- In: `query`, at most 300 characters; `within_m`, at most 50 km. Out: `result_count`; the places go to the caller only.
- Five results and no more, no extended details and no search along a route: that keeps each call at the cheaper price.
- 100 searches and forecasts a day for the whole engine, and 5,000 ways a month: with traffic they are of the dearer kind, and so many are free. One answer takes one search and two to five ways. Counted
  before each call in the table `map_calls`. The two do not share.
- Time limit: 10 s. No second try.
- Google's order is kept. A place clearly outside the distance is left out.
- It never says that an appointment is free. With a time in the question it says that it cannot see bookings.

## Permissions and what leaves the machine

It is a remote tool: refused in senior care and classroom, and unless the person's privacy setting is "connectors". What leaves: what is
looked for, the time they want, the middle of their town and a distance. No name, address, calendar entry or anything else about them.
Google sees the network address of the engine and the key. The audit row keeps the distance, and a digest and a length of the query.

**Google's rules, in code.** Only the ids of places are kept. The names, distances and Google's summary are shown and said once; the
conversation keeps links made from the ids, and every place that stores what was said leaves the names out. "Google Maps" stands right
under the results, unchanged. The voice says that answers can come from Google Maps the first time, and again after half a year.

## Settings and secrets

- The key: in the app, Tools, Google Maps. It is encrypted and never in a log. Afterwards only its first and last four characters are
  shown, to tell which key it is. A new key is tried with one search before the page calls it ready. Or the setting
  `VOXSCRIBE_GOOGLE_MAPS_KEY`, which counts when none was saved in the app.
- In Google Cloud: billing on, the service `mapstools.googleapis.com` enabled for the project, the key restricted to that service.

## Run it alone

On the tool's page in the app, "Check it" makes one real call about a public library in Toronto. It counts as one of the day.

## Test it

By hand: "Find a pharmacy near me" in the chat and by voice, then reload the conversation: the names are gone and the links are there.
Without a key the same question is answered from OpenStreetMap.

## What goes wrong and how to tell

- `no_secret`: no key. `credential_refused`: Google refused it; look at the service, billing and the restriction of the key. It is
  tried again after five minutes, or at once when it is replaced.
- `allowance_used`: 100 calls today. It goes on tomorrow (UTC).
- `privacy_offline`: the person's privacy setting.
- `unreachable`, `bad_answer`, `tool_error`: Google did not answer, or not as expected.
- The log line `maps: status=... code=... found=...` has no word of the question.

## Change or remove it

Delete the key in the app to stop asking Google. To remove the tool, delete the record, the `maps` line in `TOOLS`, the first two files,
the block and this page; `places/service.py` then answers alone.
