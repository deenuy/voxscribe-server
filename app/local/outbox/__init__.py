"""The outbox: what the assistant tells by itself, whether it arrived, and by which way (VOX-NTF).

    store.py    the rows and their states. Nothing is told unasked that is not a row there first
    banner.py   the words of a banner, and the ones for a locked screen

Who writes: the due-item scheduler (reminders, timers), the morning brief, and what looks ahead in the calendar.
Who reports back: the voice client, the desktop app, and the engine's own voice (routers/notifications.py).

A channel is asked first, told second and believed last. A try is a row before anything is said, so a stop in between
leaves "asked" or "given" and never nothing; a receipt then says how it went. What was given without a receipt is not
said again: it stays open on the screen.

A phone is a fourth channel (PHONE). To add it: something that takes the open rows that voice and banner did not
deliver, calls `begin(id, PHONE)`, sends, and brings the provider's answer to `receipt()`.
"""
