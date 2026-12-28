"""Ask VoxScribe: a question answered from what the person keeps, each sentence with its source.

    graph.py      the LangGraph: plan, act, reflect, write, verify, suggest, and its bounds
    nodes.py      the six steps
    claims.py     an answer's sentences and what each one cites
    state.py      what moves between the steps, and the shapes a model must answer in
    models.py     the calls of a model: time limit, metering, way for a person who is talking
    tools/        where it may look, one file for each. All of them only read
    survey.py     which of them can be used at this moment, and why not the others
    reasons.py    the sentence for each reason
    library.py    the book library's connector, with its allowance
    live.py       an answer goes on when its page is left
    store.py      what is kept of a question and its answer
    search.py     the same places without a model

Copied from Bookhound (https://github.com/deenuy/Bookhound, commit 59ac5ed), Copyright 2026 Deenu Gengiti and
contributors, Apache License 2.0 (LICENSE in this folder, NOTICE at the root). Changed here: the engine's own store,
models, tool runtime, traces and tenants; more places to look than books; and what docs/ask.md lists.
"""
