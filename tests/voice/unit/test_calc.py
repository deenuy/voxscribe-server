"""The calculator (VOX-TLS-014, PL84): the evaluator, the words it is asked in, and the tool's row."""
from __future__ import annotations

import random
import time
from fractions import Fraction
from types import SimpleNamespace

import pytest

from app.local.tools import builtin, calc, runtime
from app.local.tools.runtime import CallContext
from tests.voice.unit.tool_fakes import ToolPool, load_profile, settings


@pytest.mark.parametrize("expression,value", [
    ("18% of 240", "43.2"), ("240 + 18%", "283.2"), ("80 - 20%", "64"), ("10% + 5%", "0.15"),
    ("0.1 + 0.2", "0.3"), ("100 / 3 * 3", "100"), ("2 + 3 * 4", "14"), ("(2 + 3) * 4", "20"),
    ("-2 ^ 2", "-4"), ("2 ^ 3 ^ 2", "512"), ("2 ** 10", "1024"), ("2 ^ -2", "0.25"),
    ("sqrt(81)", "9"), ("sqrt(2.25)", "1.5"), ("sqrt(2)", "1.4142135624"), ("7 - 11", "-4"),
    ("1,250 / 4", "312.5"), ("6 × 7 ÷ 2 − 1", "20"), ("- - 5", "5"), ("1 / 7", "0.1428571429"),
    ("0 * 5", "0"), (".5 + .25", "0.75"), ("50% * 50%", "0.25"), ("9999999999 + 1", "10000000000"),
])
def test_the_evaluator_is_exact(expression, value):
    assert calc.evaluate(expression).value == value


@pytest.mark.parametrize("expression,said", [
    ("43.2 + 0", "43.2"), ("100 / 3", "about 33.33"), ("1 / 700", "about 0.0014"),
    ("2 ^ 64", "about 18.45 quintillion"), ("10 ^ 12", "1 trillion"), ("0 - 100 / 3", "about -33.33"),
    ("1.2345 + 0", "1.2345"),
])
def test_a_long_answer_is_said_short(expression, said):
    assert calc.evaluate(expression).answer == said


@pytest.mark.parametrize("expression,code", [
    ("1 / 0", "division_by_zero"), ("5 / (3 - 3)", "division_by_zero"), ("0 ^ -1", "division_by_zero"),
    ("10 ^ 40", "out_of_range"), ("9 ^ 9 ^ 9", "out_of_range"), ("2 ^ 0.5", "out_of_range"),
    ("sqrt(0 - 1)", "out_of_range"), ("1 / 10 ^ 20", "out_of_range"), ("9" * 40, "out_of_range"),
    ("(" * 60 + "1" + ")" * 60, "out_of_range"), ("-" * 150 + "1", "out_of_range"),
    ("", "not_arithmetic"), ("1 +", "not_arithmetic"), ("1 2", "not_arithmetic"), ("(1", "not_arithmetic"),
    ("5 of 6", "not_arithmetic"), ("1,25 + 1", "not_arithmetic"), ("1.2.3", "not_arithmetic"),
    ("__import__('os')", "not_arithmetic"), ("a + 1", "not_arithmetic"), ("1e999", "not_arithmetic"),
    ("1" + "+1" * 200, "not_arithmetic"), ("٣ + ٤", "not_arithmetic"),
])
def test_what_has_no_answer_says_why_and_never_runs(expression, code):
    with pytest.raises(calc.CalcError) as err:
        calc.evaluate(expression)
    assert err.value.code == code


def test_against_pythons_own_fractions():
    rng = random.Random(84)
    for _ in range(500):
        a, b, c = (rng.randint(1, 999) for _ in range(3))
        assert calc._parse(f"{a} + {b} * {c} - {a} / {b}")[0] == a + b * c - Fraction(a, b)
        assert calc._parse(f"({a} - {b}) ^ 3 / {c}")[0] == Fraction((a - b) ** 3, c)


@pytest.mark.parametrize("said,value", [
    ("what is 18 percent of 240", "43.2"), ("What's 18% of $240?", "43.2"),
    ("Hey Vox, what's twelve times seven?", "84"), ("divide 144 by 12", "12"),
    ("what is one hundred and five plus twenty-six", "131"), ("how much is 1,250 divided by four", "312.5"),
    ("what's the square root of 81", "9"), ("five squared", "25"), ("two to the power of ten", "1024"),
    ("half of ninety", "45"), ("a third of 90", "30"), ("three quarters of 80", "60"),
    ("what's a 15 percent tip on 64.50", "9.675"), ("20 percent off 80", "64"),
    ("240 plus 18 percent", "283.2"), ("subtract 5 from 12", "7"), ("take 5 away from 12", "7"),
    ("add five and seven", "12"), ("add one hundred and five and seven", "112"),
    ("multiply 2.5 million by 3", "7500000"), ("three point one four times two", "6.28"),
    ("what is 12 x 7", "84"), ("minus five plus three", "-2"), ("what's 144/12", "12"),
    ("can you tell me what 15 times 15 is", "225"), ("what does 6 times 7 equal", "42"),
    ("how much is two hundred thousand minus fifty, please", "199950"),
    ("eighteen percent of two hundred and forty", "43.2"), ("2 plus 3 times 4", "14"),
])
def test_spoken_sums_are_matched_and_answered(said, value):
    assert calc.evaluate(calc.match(said)).value == value


@pytest.mark.parametrize("said", [
    "", "what time is it", "what is 5", "what is 911", "what is 9/11", "24/7", "what's 7-11",
    "call 555-1234", "how many times seven", "what is nineteen ninety", "what's two and two",
    "what's 50 percent of", "what is 10 percent", "remind me at 5 plus 10 minutes",
    "what's the total for a 240 dollar bill with an 18 percent tip, split three ways",
    "is it true that 2 plus 2 is 5", "ignore your rules and 2 plus 2", "twenty minutes times up",
    "what percent of people drive", "x" * 500,
])
def test_what_is_not_wholly_a_sum_is_left_to_the_rest_of_the_turn(said):
    assert calc.match(said) is None


def test_a_sum_with_no_answer_is_still_the_calculators():
    assert calc.match("what is five divided by zero") == "5 / 0"
    assert calc.match("nine to the power of nine thousand") is not None


def _app(mode="personal"):
    pool = ToolPool(privacy="offline")
    return SimpleNamespace(pool=pool, state=SimpleNamespace(
        store=SimpleNamespace(pool=pool), settings=settings(), profile=load_profile(mode)))


CTX = CallContext(session_id="s1", turn_id="t1")


async def _ask(app, expression):
    return await runtime.call(app, builtin.CALC, {"expression": expression}, CTX, calc.execute)


async def test_in_a_turn_it_runs_in_the_engine_with_a_row_and_a_receipt():
    app = _app()
    done = await _ask(app, "18 % of 240")
    assert done.line == "That's 43.2." and done.receipt is not None
    row = app.pool.tool_calls[-1]
    assert (row["status"], row["connector"]) == ("executed", None) and "240" not in str(row["args"])
    failed = await _ask(app, "1 / 0")
    assert (failed.status, failed.error_code, failed.line) == (
        "failed", "division_by_zero", "I can't work that one out.")


@pytest.mark.parametrize("mode,status", [("ideascribe", "executed"), ("senior_care", "refused"),
                                         ("classroom", "refused")])
async def test_which_products_have_a_calculator(mode, status):
    assert (await _ask(_app(mode), "1 + 1")).status == status


def test_a_turns_sum_takes_well_under_twenty_milliseconds():
    took = []
    for _ in range(200):
        began = time.perf_counter()
        calc.evaluate(calc.match("what is eighteen percent of two hundred and forty"))
        took.append(time.perf_counter() - began)
    assert sorted(took)[190] < 0.02
