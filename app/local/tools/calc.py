"""The calculator (VOX-TLS-014): arithmetic asked aloud, answered by rule with no model.

    match(text)            "what is 18 percent of 240" -> "18 % of 240"; None when the words are
                           not wholly arithmetic, so the turn goes on as before
    evaluate(expression)   the parser and evaluator -> Answer, or CalcError with a code
    execute(args)          the in-process executor of the `calc.evaluate` record, for a voice turn

A run reaches the same evaluate() through the first-party tool server
(app/local/connectors/servers/calc_server.py).

The evaluator reads numbers, + - * / ^, `%`, `% of`, parentheses and sqrt(). It is a parser, not
an eval: nothing else can be expressed. Numbers are exact fractions, so 0.1 + 0.2 is 0.3 and
100 / 3 * 3 is 100. A percentage added to or taken from an amount is a percentage of that amount
(240 + 18% is 283.2), as on a pocket calculator. Every size is bounded.

Pure: no I/O and no log of what was asked.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, localcontext
from fractions import Fraction

from app.local.cards import Value

MAX_CHARS = 200
MAX_NUMBER_DIGITS = 30
MAX_EXPONENT = 1_000
MAX_DEPTH = 20
MAX_BITS = 4_096                      # numerator or denominator of anything on the way
MAX_RESULT = Fraction(10**30)
MAX_DECIMALS = 10                     # kept in `value`
SPOKEN_DECIMALS = 4                   # said exactly up to this many; more is "about", to two

INVALID, DIVISION_BY_ZERO, OUT_OF_RANGE = "not_arithmetic", "division_by_zero", "out_of_range"


class CalcError(ValueError):
    """An expression with no answer. Carries a code, never the expression."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Answer:
    value: str        # digits, at most MAX_DECIMALS decimals: "43.2"
    answer: str       # as the scripted line says it: "43.2", "about 33.33"


# -- the evaluator ------------------------------------------------------------

_TOKEN = re.compile(r"\s*(?:(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)(?![\d.,]*\d)"
                    r"|(sqrt|of|\*\*|[-+*/^%()]))", re.IGNORECASE | re.ASCII)
_SAME = {"**": "^", "×": "*", "÷": "/", "−": "-", "√": "sqrt"}


def _tokens(text: str) -> list[Fraction | str]:
    if not isinstance(text, str) or len(text) > MAX_CHARS:
        raise CalcError(INVALID)
    for mark in "×÷−√":
        text = text.replace(mark, _SAME[mark])
    out: list[Fraction | str] = []
    at, text = 0, text.rstrip()
    while at < len(text):
        m = _TOKEN.match(text, at)
        if m is None:
            raise CalcError(INVALID)
        if m[1]:
            digits = m[1].replace(",", "")
            if len(digits) > MAX_NUMBER_DIGITS:
                raise CalcError(OUT_OF_RANGE)
            out.append(Fraction(digits))
        else:
            out.append(_SAME.get(m[2], m[2].lower()))
        at = m.end()
    return out


def _bounded(value: Fraction) -> Fraction:
    if max(value.numerator.bit_length(), value.denominator.bit_length()) > MAX_BITS:
        raise CalcError(OUT_OF_RANGE)
    return value


def _divide(a: Fraction, b: Fraction) -> Fraction:
    if b == 0:
        raise CalcError(DIVISION_BY_ZERO)
    return _bounded(a / b)


def _power(base: Fraction, exponent: Fraction) -> Fraction:
    if exponent.denominator != 1 or abs(exponent) > MAX_EXPONENT:
        raise CalcError(OUT_OF_RANGE)
    n = int(exponent)
    if base == 0 and n < 0:
        raise CalcError(DIVISION_BY_ZERO)
    bits = max(base.numerator.bit_length(), base.denominator.bit_length())
    if abs(base) != 1 and bits * abs(n) > MAX_BITS:       # refused before it is computed
        raise CalcError(OUT_OF_RANGE)
    return _bounded(base ** n)


def _sqrt(value: Fraction) -> Fraction:
    if value < 0:
        raise CalcError(OUT_OF_RANGE)
    with localcontext() as ctx:
        ctx.prec = 60
        root = Fraction((Decimal(value.numerator) / Decimal(value.denominator)).sqrt())
    near = root.limit_denominator(10**12)
    return near if near * near == value else _bounded(root)


class _Parser:
    """sum := product (+|- product)* ; product := signed (*|/|of signed)* ;
    signed := - signed | power ; power := atom %? (^ signed)? ; atom := number | (sum) | sqrt(sum)

    Each level returns (value, percent): percent is true for a bare "18%", so the sum can take it
    as a share of what stands before it."""

    def __init__(self, tokens: list[Fraction | str]) -> None:
        self.toks, self.at, self.depth, self.operations = tokens, 0, 0, 0

    def peek(self) -> Fraction | str | None:
        return self.toks[self.at] if self.at < len(self.toks) else None

    def take(self, *wanted: str) -> str | None:
        tok = self.peek()
        if isinstance(tok, str) and tok in wanted:
            self.at += 1
            return tok
        return None

    def expect(self, wanted: str) -> None:
        if self.take(wanted) is None:
            raise CalcError(INVALID)

    def sum(self) -> tuple[Fraction, bool]:
        value, percent = self.product()
        while op := self.take("+", "-"):
            self.operations += 1
            right, share = self.product()
            if share and not percent:
                right *= value
            value = _bounded(value + right if op == "+" else value - right)
        return value, percent

    def product(self) -> tuple[Fraction, bool]:
        value, percent = self.signed()
        while op := self.take("*", "/", "of"):
            if op == "of" and not percent:
                raise CalcError(INVALID)
            self.operations += 1
            right, _ = self.signed()
            value = _divide(value, right) if op == "/" else _bounded(value * right)
            percent = False
        return value, percent

    def signed(self) -> tuple[Fraction, bool]:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise CalcError(OUT_OF_RANGE)
        if self.take("-"):
            value, percent = self.signed()
            value = -value
        else:
            value, percent = self.power()
        self.depth -= 1
        return value, percent

    def power(self) -> tuple[Fraction, bool]:
        value = self.atom()
        percent = self.take("%") is not None
        if percent:
            value /= 100
        if self.take("^"):
            self.operations += 1
            exponent, _ = self.signed()
            return _power(value, exponent), False
        return value, percent

    def atom(self) -> Fraction:
        tok = self.peek()
        if isinstance(tok, Fraction):
            self.at += 1
            return tok
        root = self.take("sqrt") is not None
        self.expect("(")
        value, _ = self.sum()
        self.expect(")")
        if root:
            self.operations += 1
            value = _sqrt(value)
        return value


def _parse(expression: str) -> tuple[Fraction, int]:
    """(value, how many operations it took)."""
    parser = _Parser(_tokens(expression))
    value, _ = parser.sum()
    if parser.peek() is not None:
        raise CalcError(INVALID)
    return value, parser.operations


def _digits(value: Fraction, places: int) -> tuple[str, bool]:
    """(plain digits rounded to `places`, whether that is the exact value)."""
    scaled = round(value * 10**places)
    exact = Fraction(scaled, 10**places) == value
    whole, rest = divmod(abs(scaled), 10**places)
    text = f"{whole}.{rest:0{places}d}".rstrip("0").rstrip(".") if places else str(whole)
    return ("-" if scaled < 0 else "") + text, exact


# Past this a voice reads digits one by one, so the line names the scale instead.
_SCALES = ((10**27, "octillion"), (10**24, "septillion"), (10**21, "sextillion"),
           (10**18, "quintillion"), (10**15, "quadrillion"), (10**12, "trillion"))


def _spoken(value: Fraction) -> str:
    size = abs(value)
    for scale, name in _SCALES:
        if size >= scale:
            text, exact = _digits(value / scale, 2)
            return f"{'' if exact else 'about '}{text} {name}"
    text, exact = _digits(value, SPOKEN_DECIMALS)
    if exact:
        return text
    places = 2
    while size < Fraction(1, 10 ** (places - 1)) and places < MAX_DECIMALS:
        places += 1                   # a small number keeps its first figures
    return f"about {_digits(value, places)[0]}"


def evaluate(expression: str) -> Answer:
    """The answer, or CalcError (not_arithmetic, division_by_zero, out_of_range)."""
    value, _ = _parse(expression)
    if abs(value) >= MAX_RESULT:
        raise CalcError(OUT_OF_RANGE)
    digits, _ = _digits(value, MAX_DECIMALS)
    if value != 0 and digits.strip("-") == "0":
        raise CalcError(OUT_OF_RANGE)
    return Answer(value=digits, answer=_spoken(value))


def card(expression: str, result: Mapping) -> Value:
    """The sum and what it comes to, for a screen."""
    return Value(label=re.sub(r"\s+%", "%", expression), value=result["answer"])


async def execute(args: Mapping) -> dict:
    """The in-process executor of `calc.evaluate`, run by the tool runtime."""
    from app.local.tools.runtime import ToolFailed  # lazy: this module stays pure for its server

    try:
        found = evaluate(args["expression"])
    except CalcError as exc:
        raise ToolFailed(exc.code) from None
    return {"value": found.value, "answer": found.answer}


# -- what a person says -------------------------------------------------------

_SMALL = {w: n for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: n * 10 for n, w in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2)}
_SCALE_WORDS = {"thousand": 10**3, "million": 10**6, "billion": 10**9, "trillion": 10**12}
_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+", re.ASCII)

_LEAD = re.compile(
    r"^(?:(?:hey|hi|okay|ok|so|and|now|um|uh|well|please|vox)\b[ ,]*"
    r"|(?:can|could|would|will) you (?:please )?(?=(?:tell|calculate|compute|work|figure|add|divide"
    r"|multiply|subtract)\b)"
    r"|tell me |do you know |calculate |compute |work out |figure out "
    r"|(?:what is|what's|whats|what are|what does|what|how much is|how much are|how much would) )")
_TRAIL = re.compile(r"[ ,]*(?:\b(?:please|thanks|thank you|vox|equals?|equal to|make|come to|is)|[?!.=,])$")

# Whole requests whose order is not the order of the arithmetic.
_SHAPES = tuple((re.compile(p), r) for p, r in (
    (r"^divide (.+) by (.+)$", r"(\1) / (\2)"),
    (r"^multiply (.+) (?:by|and) (.+)$", r"(\1) * (\2)"),
    (r"^add (.+) (?:and|to) (.+)$", r"(\1) + (\2)"),
    (r"^(?:subtract|take)(?: away)? (.+?)(?: away)? from (.+)$", r"(\2) - (\1)"),
    (r"^(?:the |an? )?(.+?) ?(?:percent|%) tip (?:on|for) (.+)$", r"(\1) % of (\2)"),
    (r"^(.+?) ?(?:percent|%) off (?:of )?(.+)$", r"(\2) - (\1) %"),
))
_PHRASES = tuple((re.compile(p), r) for p, r in (
    (r"\bper cent\b", "percent"),
    (r"\b(?:the )?square root of (\S+)", r"sqrt ( \1 )"),
    (r"\bto the power of\b", " ^ "),
    (r"\bsquared\b", " ^ 2 "), (r"\bcubed\b", " ^ 3 "),
    (r"\b(?:divided by|over)\b", " / "), (r"\b(?:multiplied by|times)\b", " * "),
    (r"(?<=[\d ])x(?=[\d ])", " * "),
    (r"\bplus\b", " + "), (r"\b(?:minus|negative)\b", " - "),
    (r"\bpercent\b", " % "),
    (r"\b(?:a )?half of\b", " 50 % of "),
    (r"\b(?:a |one )?quarter of\b", " 25 % of "), (r"\b3 quarters of\b", " 75 % of "),
    (r"\b(?:a |one )?third of\b", " (1 / 3) * "),
    (r"\$ ?(?=[\d.])", " "), (r"\b(?:dollars?|bucks)\b", " "),
))
# "9/11", "24/7", "7-11", "555-1234": written with no spaces these are names, dates and numbers
# to dial, not sums.
_NOT_A_SUM = re.compile(r"^\d+-\d+(?:-\d+)*$|^\d{1,2}/\d{1,2}(?:/\d+)?$")


def _number_word(words: list[str], i: int) -> tuple[str, int] | None:
    """The spoken number that starts at words[i], as digits, and where it ends. "and" belongs to
    a number only after hundred or a scale ("one hundred and five")."""
    total = group = Fraction(0)
    last = None                       # what the previous word was: small, tens, hundred, scale
    start = i
    while i < len(words):
        w = words[i]
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if last is None and _NUMBER.fullmatch(w):
            group, last = Fraction(w.replace(",", "")), "digits"
        elif last is None and w in ("a", "an") and (nxt == "hundred" or nxt in _SCALE_WORDS):
            group, last = Fraction(1), "small"
        elif w in _SMALL and last in (None, "hundred", "scale"):
            group, last = group + _SMALL[w], "small"
        elif w in _SMALL and last == "tens" and 0 < _SMALL[w] < 10:
            group, last = group + _SMALL[w], "small"
        elif w in _TENS and last in (None, "hundred", "scale"):
            group, last = group + _TENS[w], "tens"
        elif w == "hundred" and last in ("small", "tens", "digits") and group < 100:
            group, last = group * 100, "hundred"
        elif w in _SCALE_WORDS and last not in (None, "scale"):
            total, group, last = total + group * _SCALE_WORDS[w], Fraction(0), "scale"
        elif w == "and" and last in ("hundred", "scale") and (nxt in _SMALL or nxt in _TENS):
            pass
        elif w == "point" and nxt in _SMALL and _SMALL[nxt] < 10 and last != "digits":
            digits = ""
            i += 1
            while i < len(words) and _SMALL.get(words[i], 10) < 10:
                digits += str(_SMALL[words[i]])
                i += 1
            group += Fraction(int(digits), 10 ** len(digits))
            if i < len(words) and words[i] in _SCALE_WORDS:
                group *= _SCALE_WORDS[words[i]]
                i += 1
            last = "point"
            break
        else:
            break
        i += 1
    if last is None or i == start:
        return None
    text, exact = _digits(total + group, MAX_DECIMALS)
    return (text, i) if exact else None


def digits_for_words(text: str) -> str:
    """Every spoken number in `text` written as digits; other words are left as they are."""
    words = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", text)
    parts = re.findall(r"[a-z']+|\d[\d,]*(?:\.\d+)?|\.\d+|\S", words)
    out, i = [], 0
    while i < len(parts):
        found = _number_word(parts, i)
        if found is None:
            out.append(parts[i])
            i += 1
        else:
            out.append(found[0])
            i = found[1]
    return " ".join(out)


def match(text: str) -> str | None:
    """The expression a person asked for, or None when the request is not wholly arithmetic.

    A request that is arithmetic but has no answer (a division by zero) is still returned, so
    the tool says its scripted line and nothing else tries to answer."""
    if not text or len(text) > MAX_CHARS:
        return None
    said = " ".join(text.lower().replace("’", "'").split())
    before = None
    while said != before:
        before = said
        said = _TRAIL.sub("", _LEAD.sub("", said)).strip()
    if not said or _NOT_A_SUM.match(said):
        return None
    said = digits_for_words(said)
    for shape, form in _SHAPES:
        said, changed = shape.subn(form, said)
        if changed:
            break
    for phrase, form in _PHRASES:
        said = phrase.sub(form, said)
    expression = " ".join(said.split())
    try:
        operations = _parse(expression)[1]
    except CalcError as exc:
        return None if exc.code == INVALID else expression
    return expression if operations else None
