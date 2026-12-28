"""Traces of turns and runs (VOX-OBS): what the assistant did, as names, counts, codes, durations and
identifiers, and never a word of what was said.

  spans.py     what a span may carry: the allow list
  tracer.py    what the rest of the engine calls, the bounded queue and its writer
  turns.py     the trace of one voice turn
  store.py     the engine's own records: keeping, bounding, handing over
  langfuse.py  the one adapter that knows the viewer
  sending.py   records to the viewer when it runs, once each; erase and age there
  latency.py   the command that compares the steps of recent turns with their budgets

The engine never needs the viewer, and a turn or a run waits for nothing here.
"""
