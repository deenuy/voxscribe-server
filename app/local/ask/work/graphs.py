"""Putting steps together to a graph: a chain of them, and the one graph that goes from a goal to clickable screens (VOX-WRK-006, 007, 013).

    START --by what is asked for--> intake .. report -> choose (interrupt: the person picks an idea)
                                                             `-> why .. page -> screens -> review (interrupt: the person may ask for a change)
                                                                  ^------------------------------------'

An interrupt ends the walk. The state lies in the database, and a card, or a sentence days later, goes on with it.
"""
from __future__ import annotations

from collections.abc import Sequence

from app.local.ask.work import critic, research
from app.local.ask.work.recipes import ideas, prd
from app.local.ask.work.research import node
from app.local.ask.work.schema import WorkState
from app.local.graph_library import END, START, Command, StateGraph, interrupt

__all__ = ["LABELS", "chain", "founder", "node"]


def chain(g: StateGraph, desk, steps: Sequence[tuple], *, start: bool = False, end: bool = False) -> None:
    """Steps one after the other. (name, step, what the person reads meanwhile)"""
    for name, step, label in steps:
        g.add_node(name, node(desk, step, label))
    names = [s[0] for s in steps]
    for a, b in zip(names, names[1:], strict=False):
        g.add_edge(a, b)
    if start:
        g.add_edge(START, names[0])
    if end:
        g.add_edge(names[-1], END)


LABELS = {
    "ideas": ["Working out what fits you", "Reading what investors ask for and where money goes", "Finding an idea in each job you know", "Comparing the ideas with each other", "Checking what is still missing", "Reading the web", "Holding every fact against its page", "Weighing each idea", "Looking at each idea a second time",
              "Putting them in order", "Writing the report"],
    "found": ["Working out what the product is", "Checking what is still missing", "Reading the web", "Holding every fact against its page", "Weighing each idea"],
    "prd": ["Writing what it is and why", "Describing who uses it", "Setting goals and what stays out", "Writing the user stories", "Looking at the stories a second time", "Splitting it into parts", "Designing how it is built", "Planning fourteen days", "Looking at the plan a second time",
            "Preparing the launch", "Naming risks and open questions", "Putting the requirements together"],
    "screens": ["Planning the screens", "Drawing the screens", "Making the prototype clickable"],
    "only_screens": ["Writing what it is and why", "Describing who uses it", "Writing the user stories", "Looking at the stories a second time"],
}


def _enter(state: dict) -> str:
    """Where the graph is entered: by what was asked for, and by what is known already."""
    if state["begin"] == "ideas":
        return "intake"
    if not state.get("idea"):
        return "brief"
    return "screen_map" if state["begin"] == "prototype" and state.get("stories") else "write_why"


def _only_screens(state: dict) -> bool:
    return state["begin"] == "prototype"


def choose(_state: dict) -> Command:
    """The person picks. Nothing stands before the interrupt, because this step runs again from its top when it goes on."""
    answer = interrupt({"asks": "pick"})
    chosen = _state["ideas"][min(int(answer["pick"]), len(_state["ideas"]) - 1)]
    return Command(update={"idea": chosen, "pages": [], "caveats": [], "unresolved": [], "critiques": {k: None for k in _state.get("critiques", {})}, "log": [f"You chose {chosen['name']}."]}, goto="write_why")


def review(_state: dict) -> Command:
    """The person has both pages. What they want changed goes in with its words, and new versions take the place of the old ones."""
    answer = interrupt({"asks": "review"})
    return Command(update={"change": answer["change"], "advice": "", "pages": [], "critiques": {k: None for k in _state.get("critiques", {})}, "drawn": {k: None for k in _state.get("drawn", {})}}, goto="write_why")


def _stories(d) -> str:
    return f"The product: {d.made['idea']['line']}\n" + "\n".join(f"{s['id']} ({s['priority']}) {s['who']}: {s['story']} It works when: {s['acceptance']}" for s in d.made["stories"])


def _plan(d) -> str:
    return "Must be built: " + "; ".join(s["story"] for s in d.made["stories"] if s["priority"] == "must") + "\nThe plan:\n" + "\n".join(f"Day {n}: {x['title']}. {x['done']}" for n, x in enumerate(d.made["plan"], 1))


def founder(desk, saver):
    L, P, S = LABELS["ideas"], LABELS["prd"], LABELS["screens"]
    g = StateGraph(WorkState)
    g.add_conditional_edges(START, _enter, ["intake", "brief", "write_why", "screen_map"])
    # from what a person said to checked ideas
    chain(g, desk, [("intake", ideas.intake, L[0]), ("signals", ideas.signals, L[1]), ("generate", ideas.generate, L[2]), ("compare", ideas.compare, L[3])])
    chain(g, desk, [("brief", prd.brief, LABELS["found"][0])])
    g.add_node("research", research.graph(desk))
    g.add_edge("compare", "research")
    g.add_edge("brief", "research")
    g.add_node("assess", node(desk, ideas.assess, L[7]))
    g.add_conditional_edges("research", ideas.to_assess, ["assess"])
    g.add_node("size", node(desk, ideas.size))
    g.add_edge("assess", "size")
    g.add_conditional_edges("size", lambda s: "second_look" if s["begin"] == "ideas" else "write_why", ["second_look", "write_why"])
    g.add_node("second_look", node(desk, ideas.second_look, L[8]), destinations=("research", "rank"))
    chain(g, desk, [("rank", ideas.rank, L[9]), ("report", ideas.report, L[10])])
    g.add_node("choose", choose, destinations=("write_why",))
    g.add_edge("report", "choose")
    # from an idea to requirements
    chain(g, desk, [("write_why", prd.why, P[0]), ("write_people", prd.people, P[1])])
    chain(g, desk, [("write_goals", prd.goals, P[2])])
    chain(g, desk, [("write_stories", prd.stories, P[3])])
    g.add_conditional_edges("write_people", lambda s: "write_stories" if _only_screens(s) else "write_goals", ["write_stories", "write_goals"])
    g.add_edge("write_goals", "write_stories")
    g.add_node("look_at_stories", node(desk, critic.second_look("the stories", critic.STORIES, _stories, again="write_stories", onward="onward"), P[4]), destinations=("write_stories", "onward"))
    g.add_edge("write_stories", "look_at_stories")
    g.add_node("onward", lambda _s: {})
    g.add_conditional_edges("onward", lambda s: "screen_map" if _only_screens(s) else "split_parts", ["screen_map", "split_parts"])
    chain(g, desk, [("split_parts", prd.parts, P[5]), ("design_build", prd.build, P[6]), ("plan_days", prd.plan, P[7])])
    g.add_node("look_at_plan", node(desk, critic.second_look("the plan", critic.PLAN, _plan, again="plan_days", onward="plan_launch"), P[8]), destinations=("plan_days", "plan_launch"))
    g.add_edge("plan_days", "look_at_plan")
    chain(g, desk, [("plan_launch", prd.launch, P[9]), ("name_risks", prd.risks, P[10]), ("write_prd", prd.page, P[11]), ("screen_map", prd.screen_map, S[0])])
    # and to screens, drawn side by side
    g.add_node("draw", node(desk, prd.draw, S[1]))
    g.add_conditional_edges("screen_map", prd.to_draw, ["draw"])
    chain(g, desk, [("prototype", prd.prototype, S[2])])
    g.add_edge("draw", "prototype")
    g.add_node("review", review, destinations=("write_why",))
    g.add_conditional_edges("prototype", lambda s: END if _only_screens(s) else "review", [END, "review"])
    return g.compile(checkpointer=saver)
