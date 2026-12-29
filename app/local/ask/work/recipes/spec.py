"""A technical build plan that somebody can code from (VOX-WRK-008): an agent, a service or a tool, with its steps, what it stores, how it is kept honest and how it is run.

    frame -> needs -> design --second look, once more when it is weak--> holds -> tools -> tests -> running -> fortnight -> show -> page
"""
from __future__ import annotations

import re
import uuid
from pathlib import Path

import yaml

from app.local.ask import cards
from app.local.ask.work import blocks as b
from app.local.ask.work import critic
from app.local.ask.work.forms import form, many, one_of, text
from app.local.ask.work.schema import WorkState
from app.local.graph_library import StateGraph

_TOLD = ("You write a technical build plan that one senior engineer can code from. Fixed steps where the way is known, a model only inside a step, code for sums and checks, a stop where a person decides. "
         "When you name a library, name one that you know exists, and give no version numbers. ")

_PATTERNS = yaml.safe_load((Path(__file__).parent / "patterns.yaml").read_text(encoding="utf-8"))


_CONCERNS = {"cost": "Cost", "time": "Time", "retries": "Retries", "limits": "Limits of providers", "watching": "Watching it", "secrets": "Secrets", "orders": "Orders hidden in text from outside", "addresses": "Private addresses", "deployment": "Deployment"}
_TYPES = {"string": "str", "text": "str", "number": "float", "integer": "int", "boolean": "bool", "enum": "str", "array": "list", "object": "dict", "json": "dict", "timestamp": "datetime", "date-time": "datetime"}
_SECRET = re.compile(r"webhook|connection_string|api_key|password|secret|credential", re.I)


def _typed(rows: list[dict]) -> list[dict]:
    """The types as Python has them, and no secret in what is stored after each step."""
    return [r | {"type": re.sub(r"[A-Za-z-]+", lambda m: _TYPES.get(m[0].casefold(), m[0]), r["type"])} for r in rows if not _SECRET.search(r["name"])]


def _proven(part: str) -> str:
    return "What has proven itself in agents that run in earnest. Use what fits this one, in its own words:\n" + "\n".join(f"- {x}" for x in _PATTERNS[part]) + "\n\n"


def _about(d) -> str:
    m = d.made
    lines = [f"They ask for: {d.made['request']}", f"About them, in their own words: {d.made['about'][:900]}" if d.made.get('about') else ""]
    # What was made before is told only when this is about it: a plan for another thing took over its alerts and approvals.
    if before := [p for p in m.get("before") or [] if p["title"].split(":")[0].casefold() in m["request"].casefold()]:
        lines.append("Made earlier in this conversation, as background and never as what it takes in: " + " | ".join(f"{p['title']}: {p['summary'][:240]}" for p in before))
    if f := m.get("frame"):
        lines.append(f"The name: {f['name']}. {f['line']} It takes in: {f['takes']}. It gives: {f['gives']}")
    if g := m.get("design"):
        lines.append("Its steps: " + "; ".join(f"{n['name']}: {n['does'][:90]}" for n in g["nodes"]))
    if m.get("advice"):
        lines.append(f"A second look at your last draft said: {m['advice']} Do it better this time.")
    return "\n".join(x for x in lines if x)


async def _fill(d, name: str, ask: str, shape: dict, *, most: int = 1_600) -> dict:
    return await d.fill(name, _TOLD, f"{_about(d)}\n\n{ask}", shape, most=most)


async def frame(d) -> None:
    d.made["frame"] = await _fill(d, "frame", "It is a product that works for everybody who has such a request, and not for the examples of this conversation. Name what is built: a name of one word, the one they gave or an invented one; one sentence that says what it does; two or three sentences on why it is worth building and for whom; what somebody who uses it types or hands in; what it gives back; and three to five things that it proves about whoever builds it, each with where that is seen.",
                                  form(name=text(30), line=text(220), why=text(480), takes=text(200), gives=text(260), proves=many(form(what=text(60), seen=text(200)), 3, 5)), most=1_000)


async def needs(d) -> None:
    d.made["needs"] = await _fill(d, "needs", "Give four or five goals, three or four things it does not do, seven or eight measures, each with a target that has a number and how it is measured (one is of cost for one run, one of time, one of going on after a restart); "
                                  "and four to six things that have to be proven before it may give its result, each with how much of it is needed and how fresh it has to be, such as \"two rivals with their last round of money, not older than 30 months\".",
                                  form(goals=many(text(200), 4, 5), not_goals=many(text(180), 3, 4), measures=many(form(what=text(60), target=text(90), how=text(110)), 6, 8), proofs=many(form(what=text(110), least=text(60), fresh=text(50)), 4, 6)), most=1_700)


async def design(d) -> None:
    made = await _fill(d, "design", _proven("steps") + "Design its steps as a graph: eight to eleven nodes in the order in which they run. For each: a name in small letters with underscores, what it does in one or two sentences, what kind it is (step, gate for a check in code or by a second model, person for a stop where somebody decides, store), "
                       "whether it needs a model (none, fast, strong), and its tools. Then the arrows between them by name. An arrow has a label of one or two words only where there is a condition. Where look-ups do not need each other, arrows without a label lead from one step to two or three that run side by side, and from each of those to the step where they meet. One arrow with a label leads back from a check to an earlier step. Then two sentences on why this is better here than an agent that decides its own way.",
                       form(nodes=many(form(name=text(30), does=text(260), kind=one_of("step", "gate", "person", "store"), model=one_of("none", "fast", "strong"), tools=text(90)), 8, 11),
                            arrows=many(form(**{"from": text(30), "to": text(30), "label": text(30)}), 7, 14), why=text(420)), most=2_600)
    made["arrows"] = whole(made["nodes"], made["arrows"])
    d.made["design"] = made
    d.note(f"The design has {len(made['nodes'])} steps, and {_stops(sum(n['kind'] == 'person' for n in made['nodes']))} for a person. Next come tools, tests and the plan for two weeks.")


_NO_CONDITION = ("always", "next", "then", "done", "continue", "none", "success", "after")


def _short(text_: str) -> str:
    """The first sentence, for a box of a picture: whole words only."""
    first = text_.split(". ")[0].rstrip(".")
    return first if len(first) <= 70 else first[:70].rsplit(" ", 1)[0].rstrip(" ,;")


def whole(nodes: list[dict], arrows: list[dict]) -> list[dict]:
    """Only arrows between steps that there are, each once, and no step without a way on: it leads to the next, or, when it runs beside others, to where they meet."""
    order = [n["name"] for n in nodes]
    arrows = [a | {"label": "" if a["label"].strip().casefold() in _NO_CONDITION else a["label"]} for a in arrows]
    out = list({(a["from"], a["to"]): a for a in arrows if a["from"] in order and a["to"] in order and a["from"] != a["to"]}.values())
    for at, name in enumerate(order[:-1]):
        if not any(a["from"] == name for a in out):
            beside = [a["to"] for before in {a["from"] for a in out if a["to"] == name and not a["label"]} for a in out if a["from"] == before and not a["label"]]
            after = max([at, *(order.index(x) for x in beside)]) + 1
            out.append({"from": name, "to": order[min(after, len(order) - 1)], "label": ""})
    for at, name in enumerate(order[1:], 1):
        if not any(a["to"] == name for a in out):               # nothing leads to it: it begins where the one beside it begins, and that is the one that ends where it ends
            ends = {a["to"] for a in out if a["from"] == name}
            beside = [a["from"] for other in {a["from"] for a in out if a["to"] in ends} - {name} for a in out if a["to"] == other and not a["label"] and order.index(a["from"]) < at]
            out.append({"from": beside[0] if beside else order[at - 1], "to": name, "label": ""})
    return out


def _stops(n: int) -> str:
    return "none of them waits" if not n else "one of them waits" if n == 1 else f"{n} of them wait"


async def holds(d) -> None:
    d.made["holds"] = await _fill(d, "holds", _proven("state") + "Say what it holds while it runs. First two or three records that steps hand on, such as a statement with its source, each with four to six fields and a type in the notation of Python. Then seven to nine fields of the state, with whole words as names, a type that uses those records, and what for, without any address, key or connection, which belong to the settings; which of them parallel steps write together and how they are joined; how a run is stored and goes on after a restart or days later; and how long what is kept.",
                                  form(records=many(form(name=text(30), why=text(140), fields=many(form(name=text(30), type=text(40)), 3, 6)), 2, 3), fields=many(form(name=text(40), type=text(60), why=text(140)), 7, 9), joined=text(260), resume=text(320), kept=text(200)), most=2_000)
    d.made["holds"] |= {"fields": _typed(d.made["holds"]["fields"]), "records": [r | {"fields": _typed(r["fields"])} for r in d.made["holds"]["records"]]}


async def tools(d) -> None:
    d.made["tools"] = await _fill(d, "tools", "Give five to seven tools with one or two choices for each and what to mind; and the core of the instructions for five or six of its steps, one or two sentences each, that make the model quote its sources, say what it does not know and treat text from outside as data.",
                                  form(tools=many(form(name=text(50), choice=text(120), mind=text(180)), 5, 7), prompts=many(form(step=text(40), says=text(260)), 5, 6)), most=1_700)


async def tests(d) -> None:
    d.made["tests"] = await _fill(d, "tests", _proven("tests") + "Plan its evaluation: what the set of test cases holds and how many; seven to nine evaluators, each decided by code or by a second model, with what it checks in a few words and the bar at which a change is stopped as a number, such as \"100 percent\" or \"4 of 5\"; how the second model is compared with a person; and four or five ways in which its answers are kept true, each a whole sentence.",
                                  form(cases=text(320), evaluators=many(form(name=text(40), kind=one_of("code", "second model", "trace"), checks=text(160), bar=text(40)), 6, 9), person=text(240), truth=many(text(200), 4, 5)), most=1_700)


async def running(d) -> None:
    made = await _fill(d, "running", _proven("running") + "Say how it runs in earnest: for each of these concerns one or two sentences on what is done about it here, with numbers where there are any; and the folders and files of the repository, one path in each line with a few words after a #.",
                       form(concerns=form(**{k: text(260) for k in _CONCERNS}), files=many(text(90), 12, 20)), most=2_100)
    d.made["running"] = made | {"concerns": [{"name": name, "done": made["concerns"][k]} for k, name in _CONCERNS.items()]}


async def fortnight(d) -> None:
    made = await _fill(d, "fortnight", "Plan 14 days for one builder. For every day a title of two to five words that says what is built, and one line of 12 to 30 words: what can be shown or run at its end, so that somebody else could check it, such as \"three test cases run to the end, and a killed run goes on\". "
                       "Never write the number of the day into it. The steps come first and in the order of the graph, the checks right after what they check, the tests before the last three days, and the readme, the demo and the post at the end.",
                       form(days=many(form(work=text(70), done=text(240)), 14, 14)), most=1_900)
    d.made["days"] = [x | {"work": re.sub(r"^Day \d+:?\s*", "", x["work"]), "done": "" if re.fullmatch(r"(?:the )?(?:end of )?day \d+(?: end)?\.?", x["done"].strip(), re.I) else x["done"]} for x in made["days"][:14]]


async def show(d) -> None:
    d.made["show"] = await _fill(d, "show", "Prepare how it is shown: the script of three minutes in six parts, with the minutes and what is said and shown; the outline of the readme in seven to nine points; a post for a network of colleagues of 90 to 140 words that begins with what was learned and invents nothing about the person; "
                                 "and four to six decisions that are open, each with its choices.",
                                 form(demo=many(form(when=text(16), title=text(50), shown=text(260)), 5, 6), readme=many(text(140), 7, 9), post=text(1_100), open=many(text(200), 4, 6)), most=1_900)


async def page(d) -> None:
    f, n, g, st, t, e, r, s = (d.made[k] for k in ("frame", "needs", "design", "holds", "tools", "tests", "running", "show"))
    ids = {x["name"]: f"n{k}" for k, x in enumerate(g["nodes"])}
    kinds = {"none": "none", "fast": "a fast one", "strong": "a strong one"}
    people = sum(x["kind"] == "person" for x in g["nodes"])
    fields = "\n".join(f"    {x['name']}: {x['type']:<34}# {x['why']}" for x in st["fields"])
    out = [b.section("What it is"), b.text(f["why"]), b.tiles(b.tile(str(len(g["nodes"])), "Steps"), b.tile(str(people), "Stops for a person"), b.tile(str(len(e["evaluators"])), "Evaluators"), b.tile("14 days", "One builder")),
           b.fact_rows(("Takes in", f["takes"]), ("Gives", f["gives"])), b.table(["What it proves", "Where that is seen"], [[x["what"], x["seen"]] for x in f["proves"]]),
           b.section("What it has to do"), b.lists(("Goals", "plus", n["goals"]), ("Not in it", "minus", n["not_goals"])), b.table(["Measure", "Target (assumed)", "How it is measured"], [[x["what"], x["target"], x["how"]] for x in n["measures"]]),
           b.sub("What has to be proven before it gives a result"), b.table(["What", "How much", "How fresh"], [[x["what"], x["least"], x["fresh"]] for x in n["proofs"]]),
           b.section("Its steps"), b.text(g["why"]), b.diagram([{"id": ids[x["name"]], "title": x["name"], "text": _short(x["does"]), "kind": x["kind"]} for x in g["nodes"]], [{"from": ids[a["from"]], "to": ids[a["to"]], "label": a["label"]} for a in g["arrows"]]),
           b.table(["Step", "What it does", "Model", "Tools"], [[x["name"], x["does"], kinds[x["model"]], x["tools"] or "none"] for x in g["nodes"]]),
           b.section("What it remembers"), b.code(f"{_records(st['records'])}\n\nclass {_class(f['name'])}State(TypedDict, total=False):\n{fields}", "python"), b.fact_rows(("Joined", st["joined"]), ("Going on later", st["resume"]), ("How long", st["kept"])),
           b.sub("The graph in code"), b.code(_wiring(f["name"], g), "python"), b.text("The names are those of the table above. Nodes that wait for a person run again from their start when they go on, so what stands before the stop must be safe to do twice."),
           b.section("Tools and instructions"), b.table(["Tool", "Choice", "What to mind"], [[x["name"], x["choice"], x["mind"]] for x in t["tools"]]), b.fact_rows(*((x["step"], x["says"]) for x in t["prompts"])),
           b.section("How it is kept honest"), b.text(b.bullets(e["truth"])), b.sub("Tests"), b.text(e["cases"], e["person"]), b.table(["Evaluator", "Decided by", "Checks", "Bar"], [[x["name"], x["kind"], x["checks"], x["bar"]] for x in e["evaluators"]]),
           b.section("How it is run"), b.table(["Concern", "What is done"], [[x["name"], x["done"]] for x in r["concerns"]]), b.sub("The repository"), b.code("\n".join(r["files"])),
           b.section("Two weeks"), b.plan([(f"Day {k}", x["work"], x["done"]) for k, x in enumerate(d.made["days"], 1)]),
           b.section("Showing it"), b.sub("Three minutes"), b.plan([(x["when"], x["title"], x["shown"]) for x in s["demo"]]), b.sub("The readme"), b.text(b.numbered(s["readme"])),
           b.sub("A post, for you to check"), b.text(s["post"]), b.section("Open decisions"), b.text(b.bullets(s["open"]))]
    d.caveat("Written from what you told me and from general knowledge of the AI on your engine. No documentation was opened, so check library names and prices before you code.")
    for line in critic.below(d):
        d.caveat(line)
    d.made["pages"] = [{"id": str(uuid.uuid4()), "kind": "spec", "title": f"{f['name']}: build plan", "summary": f["line"], "blocks": out, "sources": [], "checks": d.checks() | {"estimates": b.estimates(out)}, "related": [p["id"] for p in d.made.get("before", [])][:4], "data": {"frame": f, "nodes": g["nodes"], "arrows": g["arrows"], "evaluators": e["evaluators"], "plan": d.made["days"]}}]
    d.made["ending"] = ending(d)


def _class(name: str) -> str:
    return re.sub(r"\W", "", name.title()) or "Agent"


def _records(records: list[dict]) -> str:
    """The records that steps hand on, checked when they are made."""
    return "\n\n".join("\n".join([f"class {_class(r['name'].replace('_', ' '))}(BaseModel):", f"    \"\"\"{r['why']}\"\"\"", *(f"    {x['name']}: {x['type']}" for x in r["fields"])]) for r in records) + "\n"


def _wiring(name: str, g: dict) -> str:
    """The graph as LangGraph builds it. Made by code from the table, so both say the same."""
    names = [n["name"] for n in g["nodes"]]
    ways: dict[str, list[str]] = {}
    chosen = {a["from"] for a in g["arrows"] if a["label"]}         # an arrow with a label is taken on a condition; without one all are taken, side by side
    for a in g["arrows"]:
        ways.setdefault(a["from"], []).append(a["to"])
    lines = ["from langgraph.graph import END, START, StateGraph", "", f"graph = StateGraph({_class(name)}State)", *(f'graph.add_node("{n}", {n})' for n in names), f'graph.add_edge(START, "{names[0]}")']
    for n in names:
        to = list(dict.fromkeys(ways.get(n, [])))
        if len(to) > 1 and n not in chosen:
            lines += [f'graph.add_edge("{n}", "{x}")' for x in to]
        elif len(to) > 1:
            lines.append(f'graph.add_conditional_edges("{n}", after_{n}, [{", ".join(chr(34) + x + chr(34) for x in to)}])')
        else:
            lines.append(f'graph.add_edge("{n}", {chr(34) + to[0] + chr(34) if to else "END"})')
    return "\n".join([*lines, "app = graph.compile(checkpointer=checkpointer)      # rows in PostgreSQL, so that a run goes on after a restart"])


def ending(d) -> dict:
    f, g = d.made["frame"], d.made["design"]
    people = sum(x["kind"] == "person" for x in g["nodes"])
    said = (f"The build plan for **{f['name']}** is ready. {f['line']}\n\n"
            f"- **{len(g['nodes'])} steps** in a fixed graph, {people} of them wait for a person, with the wiring in code\n- **What it remembers**, its tools and the core of its instructions\n"
            f"- **{len(d.made['tests']['evaluators'])} evaluators** with the bar for each, and what happens in earnest: cost, retries, safety\n- **Fourteen days**, a script of three minutes, the readme and a post for you to check\n\n"
            f"Open for you: {' '.join(d.made['show']['open'][:2])}")
    return {"text": said, "card": cards.make("What should I prepare next?", [("The launch kit: readme, posts and who to show it to", {"kind": "work", "recipe": "launch", "page": d.made["pages"][0]["id"], "ask": f"Prepare the launch kit for {f['name']}"})])}


DESIGN = {"fixed": "is the way fixed where it is known, with a model only inside a step", "stops": "does it stop where a person has to decide, and check before it goes on", "real": "would it work with the tools it names", "asked": "does it do everything that was asked for", "honest": "does it check its statements against their sources before a person sees them"}


def _shown(d) -> str:
    g = d.made["design"]
    return f"Asked for: {d.made['request']}\nThe design:\n" + "\n".join(f"- {n['name']} ({n['kind']}, model: {n['model']}): {n['does']}" for n in g["nodes"]) + "\nArrows: " + "; ".join(f"{a['from']} to {a['to']} {a['label']}" for a in g["arrows"])


LABELS = ["Working out what it is for", "Writing what it has to do", "Designing its steps", "Looking at the design a second time", "Deciding what it remembers", "Choosing tools and instructions", "Planning how it is tested", "Planning how it is run", "Planning two weeks",
          "Preparing how to show it", "Writing the build plan"]


def graph(desk, saver):
    from app.local.ask.work.graphs import chain, node

    g = StateGraph(WorkState)
    chain(g, desk, [("intake", frame, LABELS[0]), ("write_needs", needs, LABELS[1]), ("design_graph", design, LABELS[2])], start=True)
    g.add_node("look_at_design", node(desk, critic.second_look("the design", DESIGN, _shown, again="design_graph", onward="write_state"), LABELS[3]), destinations=("design_graph", "write_state"))
    g.add_edge("design_graph", "look_at_design")
    chain(g, desk, [("write_state", holds, LABELS[4]), ("choose_tools", tools, LABELS[5]), ("plan_tests", tests, LABELS[6]), ("plan_running", running, LABELS[7]), ("fortnight", fortnight, LABELS[8]), ("prepare_show", show, LABELS[9]), ("write_spec", page, LABELS[10])], end=True)
    return g.compile(checkpointer=saver)
