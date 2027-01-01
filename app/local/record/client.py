"""What a program of the person tells of itself with a turn or a question, for the record of the conversation. All of it may be left out."""
from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.local.machine import Kind

Word = Annotated[str, Field(max_length=80, pattern=r"^[\w .:/@+()-]*$")]


class ClientModels(BaseModel):
    """The model of each job that the client does itself, with its version."""

    speechToText: Word | None = None
    textToSpeech: Word | None = None
    turnDetector: Word | None = None        # that notices when somebody begins and stops talking
    wakeWord: Word | None = None


class ClientInfo(BaseModel):
    """Which program this is and where it runs. `computer` is its kind, and never the name that somebody gave it."""

    model_config = ConfigDict(extra="ignore")

    app: Word | None = None
    version: Word | None = None
    commit: Word | None = None
    computer: Kind | None = None
    models: ClientModels | None = None
    testRun: Word | None = None             # the run of a test that this belongs to
    travelMode: bool | None = None          # of such a run: speed is measured and decides nothing

    def told(self) -> dict:
        return self.model_dump(exclude_none=True)
