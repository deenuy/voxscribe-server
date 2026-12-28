"""One tracer for the whole platform (VOX-OBS): what the assistant did, as names, counts, codes, durations and
identifiers, and never a word of what was said.

  spans.py     what a span may carry: the allow list
  tracer.py    the bounded queue and its writer
  trace.py     the trace that is under way: a turn, a run or a job. current().add(...) is how any part of the
               platform says what it did: a step of a tool's graph, a tool server, a look into memory
  store.py     the engine's own records: keeping, reading, bounding
  latency.py   the command that compares the steps of recent turns with their budgets

A turn, a run or a job waits for nothing here, and nothing here can break one.
"""
