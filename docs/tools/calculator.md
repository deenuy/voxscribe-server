# Calculator

## What it does

Answers arithmetic: "what is 18 percent of 240", "divide 144 by 12", "the square root of 81". Personal and
IdeaScribe only.

## How it works

`match()` turns a whole spoken request into an expression by rule, or returns None so that the turn goes on as
before. `evaluate()` parses the expression and works it out with exact fractions, so 0.1 + 0.2 is 0.3. It is a
parser, not an `eval`: nothing but arithmetic can be written in it. A percentage added to an amount is a
percentage of that amount: 240 + 18% is 283.2.

A background run reaches the same `evaluate()` through a tool server named `calculator`.

A voice turn asks `match()` through one line in `app/local/turns/local_tools.py`, on the engine's own
microphone and for a client elsewhere. A turn it takes asks no model.

## Files

- `app/local/tools/calc.py`: the matcher, the evaluator and the in-engine executor
- `app/local/turns/local_tools.py`: the voice turn's route to it
- `app/local/connectors/servers/calc_server.py`: the tool server
- `app/local/tools/builtin.py`: the record `calc.evaluate`
- `app/local/connectors/catalog.py`: the connector `calculator`

## Inputs, outputs and limits

- In: `expression`, at most 200 characters: numbers, `+ - * / ^`, `%`, `% of`, parentheses, `sqrt()`.
- Out: `value`, digits with at most 10 decimals; `answer`, as the spoken line says it ("about 33.33").
- A number has at most 30 digits, an exponent is a whole number up to 1000, a result is below 10^30.
- Time limit: 200 ms in a turn; 8 s through the server, which includes starting it.

## Permissions and what leaves the machine

None needed. Nothing leaves the machine: no network, no file. The audit row keeps a digest and a length of the
expression.

## Settings and secrets

None.

## Run it alone

```bash
uv run python -c "
from app.local.tools import calc
expression = calc.match('what is 18 percent of 240')
print(expression, '->', calc.evaluate(expression))"
```

Through its server process:

```bash
uv run python -m app.local.connectors.probe calc.evaluate '{"expression": "sqrt(2) * 100"}'
```

## Test it

```bash
uv run --extra dev pytest tests/voice/unit/test_calc.py -q
```

## What goes wrong and how to tell

- `match()` returns None for something that is a sum: the words are not in its lists. It takes a request only
  when all of it is arithmetic. "9/11", "24/7" and "7-11" are left alone on purpose.
- `failed` with `not_arithmetic`, `division_by_zero` or `out_of_range`: the expression has no answer here.
- `tool_changed` on the connector: the server's definition differs from the approved digest.

## Change or remove it

New words go into `_LEAD`, `_SHAPES` or `_PHRASES`, each with a test for what must still not match. A new
operation goes into `_Parser`, with a bound on its size. A change to the server's arguments or description needs
its new digest in `catalog.py`. To remove it, delete the record, the `calc` line in `TOOLS`, the connector, the
two files, their tests and this page.
