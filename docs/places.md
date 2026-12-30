# Places near the person, and the way somewhere

## The way somewhere (VOX-TLS-031)

"How far to reach the cinema in Norwick?" Voice, chat and API ask one function, `travel_estimate` in `app/local/places/travel.py`. Code asks Google; no model chooses, sees or words anything.

1. `where.py` reads the words by rule: where to, from where, how (by car unless they say otherwise) and when. "How far along is my project?" is none of it.
2. `travel.py` starts at the saved home address unless another start is named. A place is looked for in the town that was named, and Google puts a misheard name right. Of several, the nearest by road counts.
3. It asks for the way: by car once with the traffic and once without, and without it for up to two other places. One answer is one search and two to five ways of the limits (`docs/tools/google_maps.md`). To be somewhere at a time,
   the way is worked out for the hour at which it has to begin, and "leave around" is rounded down to five minutes.
4. A way that is shorter than the straight line, or impossibly fast, is thrown away. Without a way there is the distance in a straight line, said as that, and no time.
5. The sentence and the block of the chat are written from the fields of the answer and from nothing else.

```sh
curl -s -X POST "http://127.0.0.1:8710/v1/me/places/travel" -H "Authorization: Bearer $VOXSCRIBE_TOKEN" -H "Content-Type: application/json" \
  -d '{"destination": "cinema in Norwick", "mode": "drive", "arrive_at": "2031-05-06T19:00:00-05:00"}'
```

| `status` | What it means |
|---|---|
| `ok` | a way, with `distance_km`, `duration_min`, by car also `duration_typical_min` and `traffic` |
| `degraded` | no way was found: `distance_type` is `straight_line`, and there is no time |
| `needs_choice` | several saved places fit (they are in `alternatives`), or one that is not saved was named by its kind |
| `no_home` / `not_found` / `unavailable` | no home address is saved / Google knows no such place / Google could not be asked |

**The next question.** The last way of a conversation is held in memory for half an hour, so "what about walking?", "and the other one?" and "when should I leave to get there by 7?" go on from it. It is
held before anything is looked up, so an answer that was interrupted counts too. "The other one" and "what about at 3?" mean a way only right after one.
A spoken session ends after a silence: the next one goes on from the last spoken way when it says how or when ("by bike?"). A chat goes on only from its own. It is never written down, and it is gone after a restart or when something was forgotten.

**The home address** goes to Google and stands in no answer, link, spoken word or log of a way; nor do its id or its coordinates. The link opens the way to the place, and Google Maps asks where it starts.
Only "what is my home address?" reads it out.

## Places near them

"A massage therapist within 5 km, free 4 to 8 pm." Off in code (`VOXSCRIBE_PLACES`), personal product only, and only with one Vox on.

With a key, Google Maps is asked first, for any kind of place ([its page](tools/google_maps.md)). Without one, over its limit of a day, or when it fails, it goes on as below.

1. `app/local/ask/nearby.py` reads the question by rule: what, how far, and the time they want to be free in. The town is the one the person said.
2. `app/local/places/service.py` knows six kinds: massage, restaurant (with a cuisine), pharmacy, cafe, gym, dentist. Another kind goes to the web search.
3. `app/local/places/osm.py` asks where the town lies (Nominatim, once for each name) and what is around it (Overpass, kept for a day).
4. The answer is written by code: the nearest three in a sentence, then up to eight with distance, address and hours when the map has them. When they are free, from their calendar, stands beside it.

Nothing found, a map that does not answer, or a network that is off: the web search, as before.

**What it never says:** that a place has a free appointment. With a time in the question it says that it cannot see bookings.

**What leaves the device** (to Google, also what is looked for and the time): the town, then the middle of it with a distance and a kind of place. No name, no address, no question, nothing of the calendar.

**The services' rules**, which hold in code: a program name with each request (`User-Agent: VoxScribe/<version>`), one request at a time and at most one a second, answers kept, and
"OpenStreetMap contributors" under the list. Distances are from the middle of the town, as the crow flies.

To add a kind: one line in `_KINDS` with its words and its tags on the map (https://wiki.openstreetmap.org/wiki/Map_features).
