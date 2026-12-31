"""The usual form of what a routine found (VOX-GOL-005): a word before, one readable line for each find, and what was left out. A routine
with a form of its own keeps that (facts.render).

    line(fields, tn)        "$220K to $290K plus equity, scheduling software for clinics, Series A, on-site in Palo Alto, will sponsor a visa"
    before(...), after(...) the sentences around the lines, from counts
    again(summary)          the same, told again later: its first sentences no longer speak of then as of now
    block(...)              the same for the chat (answer_blocks.Roundup)

Code writes all of it from the finds as they were read. What a page does not state is left out, or said in two words where the person counts
on it ("no visa details"). No model, no network, no row.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence

from app.local import answer_blocks
from app.local.ask.routines.facts import NOT_STATED

BUILDS_WORDS = 16
_NUMBERS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_AMOUNT = re.compile(r"(?P<mark>US\$|CA\$|C\$|A\$|\$|£|€|USD|CAD|GBP|EUR)?\s?(?P<n>\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s?(?P<k>[kKmM])?\b")
_MARKS = {"USD": "$", "US$": "$", "GBP": "£", "EUR": "€", "CAD": "CA$", "C$": "CA$"}
_SITES = (("ycombinator", "ycombinator.com"), ("ashby", "ashbyhq.com"), ("greenhouse", "greenhouse.io"), ("lever", "lever.co"))
_TAIL = re.compile(r"\s*(?:\(([^()]+)\)|\s[-–|]\s+([^-–|()]+))$")
_COUNTRY = re.compile(r",?\s*\b(?:CA|NY|WA|MA|TX|California|US|USA|United States)\b(?=\s*(?:,|/|;|\(|$))")

_BEFORE = re.compile(r"Here (?:is|are) [^.\n]+ for this (?:morning|afternoon|evening)\. I opened (?P<which>the|each) posting and it is still up(?:, though (?P<late>[^.\n]+))?\.")       # what `before` writes
_THEN = {"is": "was", "are": "were", "show": "showed", "shows": "showed"}


def number(n: int) -> str:
    return _NUMBERS[n] if n < len(_NUMBERS) else str(n)


def _stated(value: object) -> str:
    said = " ".join(str(value or "").split())
    return "" if NOT_STATED in said else said


def pay(said: str) -> str:
    """"pay $300,000 - $400,000" is "$300K to $400K". An hourly rate says so."""
    said, found, mark = _stated(said), [], "$"
    hourly = re.search(r"\bhour", said, re.I) is not None
    for m in _AMOUNT.finditer(said):
        n = float(m["n"].replace(",", "")) * {"k": 1e3, "m": 1e6}.get((m["k"] or "").lower(), 1)
        mark = _MARKS.get(m["mark"], m["mark"]) if m["mark"] else mark
        if n >= 10_000 or hourly and n >= 10:
            found.append(f"{n / 1e6:g}M" if n >= 1e6 else f"{n / 1e3:.0f}K" if n >= 1e4 else f"{n:g}")
    span = " to ".join(f"{mark}{x}" for x in dict.fromkeys(found[:2]))
    return f"{span} an hour" if span and hourly else span


def equity(said: str) -> str:
    """"0.50% - 1.50%" is "0.5 to 1.5% equity"."""
    said = _stated(said.replace("share not stated", "")).removeprefix("equity").strip(" ,")
    shares = [f"{float(x):g}" for x in re.findall(r"(\d+(?:\.\d+)?)\s?%", said)][:2]
    return f"{' to '.join(dict.fromkeys(shares))}% equity" if shares else "equity" if said else ""


def place(said: str) -> str:
    """"San Francisco, CA, US (on site)" is "on-site in San Francisco"."""
    said = _stated(said)
    how = m[1].lower() if (m := re.search(r"\((hybrid|on site|remote possible|remote)\)\s*$", said, re.I)) else ""
    towns = [t for x in re.split(r"\s*[;/]\s*", re.sub(r"\s*\([^)]*\)\s*$", "", said)) if (t := _COUNTRY.sub("", x).strip(" ,"))]
    where = " or ".join(dict.fromkeys(towns[:2]))
    if not where:
        return "remote" if "remote" in said.lower() else ""
    return {"hybrid": f"hybrid in {where}", "on site": f"on-site in {where}", "remote": f"{where}, remote", "remote possible": f"{where}, remote possible"}.get(how, where)


def visa(said: str, tn: bool) -> str:
    """What the page says of visas, and what that means for somebody who counts on a TN visa."""
    sure = ", so confirm a TN visa would work" if tn else ""
    return {"visa sponsorship offered": "will sponsor a visa", "no US work authorization needed": "no US work authorization needed", "no visa sponsorship": f"no visa sponsorship{sure}",
            "US work authorization asked, sponsorship not stated": f"asks for US work authorization{sure}"}.get(" ".join(said.split()), "no visa details")


def builds(said: str) -> str:
    words = _stated(said).rstrip(".").split()
    if not words:
        return ""
    text = " ".join(words[:BUILDS_WORDS]).rstrip(",;") + (" ..." if len(words) > BUILDS_WORDS else "")
    return text[0].lower() + text[1:] if re.match(r"[A-Z][a-z]", text) and not re.match(r"[A-Z][a-z]+[A-Z]", text) else text


def stage(said: str) -> str:
    return re.sub(r"^(Seed|Early|Growth|Stealth|Bootstrapped|Pre)", lambda m: m[1].lower(), _stated(said))


def line(fields: Mapping[str, str], *, tn: bool = False, jobs: bool = True) -> str:
    money, share = pay(fields.get("pay", "")), equity(fields.get("equity", ""))
    first = f"{money} plus {share}" if money and share else money or (f"{share} offered" if share == "equity" else share)
    new_grads = "welcomes new grads, so likely more hands-on than senior" if re.search(r"new grad", fields.get("experience") or "", re.I) else ""
    parts = [first, builds(fields.get("builds", "")), stage(fields.get("stage", "")), place(fields.get("location", "")), new_grads, visa(fields.get("visa", ""), tn) if jobs else ""]
    return ", ".join(x for x in parts if x)


def site(url: str) -> str:
    host = re.sub(r"^https?://", "", url).split("/", 1)[0]
    return next((name for name, end in _SITES if host.endswith(end)), "web")


def before(n: int, word: str, when: str, *, old: int, undated: int, days: int) -> str:
    """`old` and `undated` of the `n` finds: older than the `days` that count as fresh, and without a date."""
    things = word or "finds"
    things = things[:-1] if n == 1 and things.endswith("s") else things
    opened = "I opened the posting and it is still up" if n == 1 else "I opened each posting and it is still up"
    late = [x for x, k in ((f"{'it is' if n == 1 else 'all are' if old == n else f'{number(old)} {_is(old)}'} more than {number(days)} days old", old),
                           ("it shows no date" if n == 1 else "none shows a date" if undated == n else f"{number(undated)} show{'s' if undated == 1 else ''} no date", undated)) if k]
    return f"Here {'is' if n == 1 else 'are'} {number(n)} new {things} for {when}. {opened}{', though ' + ' and '.join(late) if late else ''}."


def again(summary: str) -> str:
    """"This morning" and "is still up" were true when it was found. Whoever tells it again says when that was. A form of the routine's own stays."""
    if (m := _BEFORE.match(summary)) is None:
        return summary
    late = re.sub(r"\b(?:is|are|shows?)\b", lambda x: _THEN[x[0]], m["late"] or "")
    return f"{m['which'].capitalize()} posting was open when I read it{f', though {late}' if late else ''}.{summary[m.end():]}"


def _is(n: int) -> str:
    return "is" if n == 1 else "are"


def _about(n: int) -> str:
    return number(n) if n <= 10 else f"about {round(n / 10) * 10 if n < 100 else round(n / 50) * 50}"


def after(counts: Counter | Mapping[str, int], *, no: str = "") -> str:
    """One or two sentences on what was left out, the most telling first. `no`: a kind that was asked for and that none of the finds is."""
    gone = counts.get("closed", 0) + counts.get("stale", 0)
    kinds = [said for key, said in (("junior", "too junior"), ("citizens_only", "only for US citizens"), ("other_place", "in another place"), ("ruled_out", "ruled out by you"), ("did_not_fit", "not what you asked for")) if counts.get(key)]
    parts = [f"{_about(gone)} posting{'' if gone == 1 else 's'} that {_is(gone)} closed or older than three months"] if gone else []
    if kinds:
        what = f"{', '.join(kinds[:-1])} or {kinds[-1]}" if len(kinds) > 1 else kinds[0]
        parts.append(f"roles that were {what}")
    said = [f"None of these is {no}."] if no else []
    said += [f"I skipped {', along with '.join(parts)}."] if parts else []
    more = [x for x in ((f"{_about(counts['already_sent'])} that I had looked at before" if counts.get("already_sent") else ""), (f"{_about(counts['behind_login'])} behind a sign-in" if counts.get("behind_login") else ""),
                        (f"{_about(counts['unread'])} that did not open" if counts.get("unread") else "")) if x]
    if more:
        said.append(f"I also left out {', '.join(more[:-1])}{' and ' if len(more) > 1 else ''}{more[-1]}.")
    return " ".join(said) or "Nothing was left out."


def block(summary: str, items: Sequence[Mapping]) -> answer_blocks.Roundup | None:
    """The result for the chat, when it has the usual form: every find has its line."""
    if not items or any(not (x.get("fields") or {}).get("line") for x in items):
        return None
    lines = summary.splitlines()
    at = [i for i, x in enumerate(lines) if x.startswith("- ")]
    return answer_blocks.Roundup(
        intro=" ".join(lines[: at[0]]) if at else "", closing=" ".join(lines[at[-1] + 1:]) if at else "",
        items=[answer_blocks.RoundupItem(title=titled(x), url=x["url"], site=site(x["url"]), text=x["fields"]["line"]) for x in items])


def titled(item: Mapping) -> str:
    fields = item.get("fields") or {}
    company, title = " ".join(str(fields.get("company") or "").split()), item["title"]
    if (m := _TAIL.search(title)) and set(re.findall(r"\w+", (m[1] or m[2]).lower())) <= set(re.findall(r"\w+", f"{fields.get('location', '')} sf ca onsite".lower())):
        title = title[:m.start()]           # "(San Francisco, CA)": the line says where it is
    return f"{title} at {company}" if company and company.casefold() not in title.casefold() else title
