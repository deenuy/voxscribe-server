"""The page of a tool (VOX-CTL-006, ADR 0008): what it is, what the person has to do, what works, and what to try.

    contracts.py    the types. A Profile is everything the page needs to know about one tool
    page.py         about() and check(), the same for every tool
    everyday.py, online.py, books.py, apple.py, added.py    the profiles

A new tool gets a Profile and a line in page.PROFILES. Nothing here runs a tool in a way of its own: a check goes
through the tool runtime, and what a person tries goes through a turn (POST /v1/voice/turns).
"""
