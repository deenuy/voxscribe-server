"""Questions about the person's own books, from the words to the answer (docs/tools/book_library.md).

    words.py     what is asked, of which book, about which subject, on which pages
    titles.py    which of the books that came back is meant, and whether a book is on a subject at all
    steps.py     the next call, or the end: a rule chooses every one
    lines.py     the answers that need no model
    shown.py     the same answers for a screen, as cards
    sources.py   what a model wrote, held to the passages it was given, with the book and the page
    recent.py    what the last answer was about, for "it" and "the next ones"; in memory only
    desk.py      the part of a run that uses them
"""
