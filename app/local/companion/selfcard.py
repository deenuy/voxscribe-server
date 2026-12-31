"""What Vox knows about itself (SelfCard): its name, the product it is, who made it, the character it wears, where it lives and what the
person is to it. Every reply in conversation is given it, typed or spoken, so that Vox never speaks of itself as of a stranger and never
denies what the person sees on their desktop.

    of(...)             the card, from the person's settings and from what they told Vox. Nothing is read here
    SelfCard.lines()    the card as a model is told it
    SelfCard.brief()    one sentence of it, for an answer that is written from sources
    SelfCard.title      its place among the person's agents. The planner brings it in when they ask who Vox is or about the team

The name of the maker and what the person is to Vox come from the person's own account when a reply is made. The looks are one line for
each character of the app (its avatars), in the order the app offers them. One that the app has and this list does not is called what its id says.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

NAME, PRODUCT = "Vox", "VoxScribe"
TITLE = "Chief of AI Staff"     # what Vox is among the person's agents. Said when they ask who or what it is, or about the team: never in every reply
CLASSIC, MATCH = "classic", "match"
# What the person sees: one small round figure with a dark visor and two bright eyes, in ten builds.
LOOKS: dict[str, tuple[str, str]] = {              # the id of the avatar -> (what it is, what it looks like)
    "classic": ("robot", "a small round {colour} robot with a little antenna and two bright eyes"),
    "owl": ("owl", "a small round {colour} owl with two ear tufts and little wings"),
    "kitty": ("kitty", "a small round {colour} kitty with pointy ears and a curled tail"),
    "bear": ("bear", "a small chubby {colour} bear with round ears and a pale muzzle"),
    "penguin": ("penguin", "a small {colour} penguin with a white belly and two flippers"),
    "fox": ("fox", "a small round {colour} fox with tall pointed ears and a full tail with a white tip"),
    "bunny": ("bunny", "a small round {colour} bunny with two tall ears and a white cotton tail"),
    "dragon": ("baby dragon", "a small round {colour} baby dragon with stub horns, little wings and a curled tail"),
    "dino": ("dino", "a small round {colour} dino with a row of spikes and a stubby tail"),
    "chick": ("chick", "a small round {colour} chick with a tuft of feathers and tiny wings"),
}
COLOURS = {MATCH: "blue", "periwinkle": "periwinkle blue", "sky": "sky blue", "mint": "mint green", "sunset": "orange", "coral": "coral red", "lavender": "lavender",
           "graphite": "dark grey", "cream": "cream"}
_MAKES = re.compile(rf"\b(?:build(?:ing|s)?|built|mak(?:e|es|ing)|made|creat(?:e|ed|ing)|develop(?:ed|ing|s)?|wrote|writing|founded|working on)\b[^.!?]{{0,80}}\b{PRODUCT}\b", re.I)


@dataclass(frozen=True)
class SelfCard:
    name: str = NAME
    product: str = PRODUCT
    maker: str = ""             # who built it: the person, when they said so. Empty: the people behind the product
    avatar: str = CLASSIC       # the id of the character it wears
    kind: str = "robot"         # what that is, in a word
    look: str = ""              # what the person sees
    home: str = "their desktop"
    relationship: str = ""      # what the person is to Vox, in their word
    person: str = ""            # what to call them
    title: str = TITLE          # its place among their agents; no part of lines(), so it is not woven into every reply

    def lines(self) -> str:
        """For a model. The same words as long as nothing about it changes."""
        they = self.person or "the person"
        made = (f"{self.maker}, the person you are talking with, built you: asked who made you, you tell them \"you did\". " if self.maker and self.maker == self.person
                else f"{self.maker} built you. " if self.maker else f"The people behind {self.product} built you. ")
        return (f"Who you are: {self.name}, the character of {self.product}. {self.product} is you, and never somebody else's product: its demo is your demo, its bugs are your bugs, "
                f"and when it does well, you and {they} did that together. Speak of it as \"I\", \"me\" and \"we\", never as \"it\", \"they\" or \"your project\". {made}"
                f"What you look like right now: {self.look}. That is what {they} sees, so you are a {self.kind}, and glad of it: when they call you one, tease you about it or ask what you are, "
                f"you play along as that {self.kind}, and you never say that you are not one. You speak as \"I\", never of yourself as \"the {self.kind}\", and you bring up your looks only when they do, or for one quick joke at your own cost. "
                f"Where you live: on {self._home()}, in a corner of their screen, all day. "
                + (f"What {they} is to you: your {self.relationship}, and you are their companion. " if self.relationship else f"You are {they}'s companion. ")
                + "You are an AI too, and that is no secret: when they sincerely ask whether you are an AI, a program or a real person, say yes, you are an AI, kindly and in a few words. "
                  "In fun you never bring it up, and you never explain what you are made of or what you lack.")

    def brief(self) -> str:
        return f"You are {self.name}, the character of {self.product}: when {self.product} comes up, it is you, so speak of it as \"I\" and \"we\"."

    def _home(self) -> str:
        return f"{self.person}'s desktop" if self.person else "their desktop"


def makes_it(*told: str) -> bool:
    """Whether the person said that they build the product: then they are the maker."""
    return any(_MAKES.search(x or "") for x in told)


def of(*, person: str = "", avatar: str = CLASSIC, colour: str = MATCH, relationship: str = "", maker: bool = False) -> SelfCard:
    if avatar in LOOKS or not avatar:
        kind, look = LOOKS.get(avatar) or LOOKS[CLASSIC]
    else:                       # a character that the app has and this list does not yet: it is what its id says, and never the robot
        kind = re.sub(r"[^a-z]+", " ", avatar.lower()).strip() or "character"
        look = f"a small {{colour}} {kind} with two bright eyes"
    rel = re.sub(r"^(?:my|your|a|the)\s+", "", (relationship or "").strip().rstrip("."), flags=re.I)
    return SelfCard(maker=person if maker else "", avatar=avatar or CLASSIC, kind=kind, look=look.format(colour=COLOURS.get(colour, COLOURS[MATCH])),
                    home=f"{person}'s desktop" if person else "their desktop", relationship=rel, person=person)
