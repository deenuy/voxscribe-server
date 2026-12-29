"""A text for the person to check and copy (VOX-GOL-006): a profile, a letter, a pitch. From what they said here and what they told
VoxScribe about themselves, on this machine. No source is looked at and nothing is sent. What they did not say is a placeholder
in the text, never an invention: that is in the instructions, and the line under the text says to check it."""
from __future__ import annotations

from collections.abc import Callable

from app.local.ask import prompts
from app.local.ask.models import TASK, Models

ACK = "On it. I'll write a first version for you to check."
END = "This is a first version from what you told me. Nothing was sent. Check the facts, and fill in what is in square brackets."
SECONDS = 90


async def write(models: Models, request: str, talk: str, about: str, say: Callable[[str], None]) -> str:
    if models.offline:
        text = f"[A first version of: {request[:200]}]"
        say(text)
        return text
    task = "\n\n".join(filter(None, (f"About the person, in their own words:\n{about}" if about else "", f"Earlier in this conversation:\n{talk}" if talk else "", f"They ask for:\n{request}")))
    text = ""
    async for word in models.stream("draft", f"{prompts.get('draft')}{TASK}{task}", timeout_s=SECONDS):
        text += word
        say(word)
    return text.strip()
