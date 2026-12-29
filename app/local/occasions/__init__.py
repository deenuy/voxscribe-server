"""What is ahead in the person's calendar and worth a word (VOX-JDG, VOX-SCH-003). Personal product only.

    rules.py    whether an entry is an interview: words and calendars, no model
    store.py    the occasions, what the person said about them, and the settings
    look.py     looks at the calendar every five minutes and follows what moved and what is gone
    tell.py     tells it once: the last look, may I speak, the line, the receipt, or a banner
    lines.py    the words
    answers.py  the short talk after the question; prepare.py, what the records have
    routes      app/local/routers/occasions.py

A title is read again when it is needed and is never stored with an occasion. It is text from outside: it is looked at by
the rules, shown or said after the response gate, and nothing in it is ever obeyed.
"""
