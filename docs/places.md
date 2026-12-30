# Places near the person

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
