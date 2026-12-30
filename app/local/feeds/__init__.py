"""What the person follows, fetched before they ask (VOX-TLS-030).

A feed is one adapter: `fetch(window, prefs)` gives items in one form, and it says how often it is brought up to date and how
long its items stay good. The items are kept in the person's own database (items.py), so that a question about them is
answered from there with no call to anybody. The first feed is films and series (movies.py).

To add a feed: write its adapter beside movies.py and add it to refresh.FEEDS. Nothing here speaks: a turn asks movies.py
for sentences, and the gate decides each of them like any other.
"""
