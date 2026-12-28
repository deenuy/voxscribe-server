"""Pydantic models for the engine contract."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator

# ============================================================================
# Health and Status
# ============================================================================


class ProviderStatus(BaseModel):
    ok: bool
    name: str
    # The voice entry (providers.tts) also carries the provider asked for and, when another one
    # speaks, why.
    requested: str | None = None
    reason: str | None = None


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    profile: str
    capabilities: list[str]
    offline: bool
    database: ProviderStatus | None = None
    providers: dict[str, ProviderStatus]


# ============================================================================
# Meetings
# ============================================================================


class MeetingStatus(BaseModel):
    status: Literal["scheduled", "recording", "processing", "done", "interrupted"]


class Meeting(BaseModel):
    id: str
    title: str
    context: str | None = None
    status: Literal["scheduled", "recording", "processing", "done", "interrupted"]
    scheduledStart: str | None = None
    scheduledEnd: str | None = None
    startedAt: str | None = None
    endedAt: str | None = None
    calendarEventId: str | None = None
    reminderEnabled: bool = False
    enhanceStyle: Literal["standard", "concise"] = "standard"
    autoStopMinutes: int | None = None
    attachmentCount: int = 0
    hasTranscript: bool = False
    hasSummary: bool = False
    projectId: str | None = None
    origin: Literal["recorded", "text", "file", "youtube", "wake"] = "recorded"
    language: str | None = None
    segmentCount: int = 0
    wordCount: int = 0
    durationMs: int | None = None
    publishedAt: str | None = None
    transcriptRevision: int = 0
    summaryStale: bool = False
    revision: int = 0  # changes whenever the title, context or project changes: send it back as baseRevision to edit
    createdAt: str
    updatedAt: str


class ConversationTurn(BaseModel):
    turn: int
    heard: str      # what the person said
    reply: str      # what the assistant said, as the gate let it through; empty while it is being made
    at: str


class ConversationTurnsResponse(BaseModel):
    items: list[ConversationTurn]


class MeetingListResponse(BaseModel):
    items: list[Meeting]
    nextCursor: str | None = None


def _clean(value: str | None, *, blank_to: str | None = None, field: str = "text") -> str | None:
    """Trim a text field. A blank one becomes `blank_to` (a default) or is refused when there is no default."""
    if value is None:
        return None
    value = value.strip()
    if value:
        return value
    if blank_to is not None:
        return blank_to
    raise ValueError(f"{field} must not be blank")


IDEA_TYPE_KEYS = (
    "new_product", "new_feature", "feature_enhancement", "ai_capability", "workflow_automation", "data_product",
    "platform_capability", "governance_control", "experiment", "technical_enabler", "risk_compliance",
)
IdeaType = Literal[IDEA_TYPE_KEYS]  # type: ignore[valid-type]


class CreateMeetingRequest(BaseModel):
    title: str | None = Field("New meeting", max_length=300)
    context: str | None = Field(None, max_length=20000)

    @field_validator("title")
    @classmethod
    def _title(cls, v):
        return _clean(v, blank_to="New meeting")  # nothing is ever saved with an empty title
    projectId: str | None = None
    calendarEventId: str | None = None
    scheduledStart: str | None = None
    scheduledEnd: str | None = None
    clientRequestId: str | None = Field(None, max_length=200)


class UpdateMeetingRequest(BaseModel):
    title: str | None = Field(None, max_length=300)
    context: str | None = Field(None, max_length=20000)
    reminderEnabled: bool | None = None
    enhanceStyle: Literal["standard", "concise"] | None = None
    autoStopMinutes: int | None = Field(None, ge=1, le=1440)
    baseRevision: int | None = Field(None, ge=0)  # optional: when sent, a stale one is a 409 `revision_conflict`
    # Send null to take the scribe out of its project; leave it out to keep it where it is.
    projectId: str | None = Field(None, max_length=200)

    @field_validator("title")
    @classmethod
    def _title(cls, v):
        return _clean(v, field="title")  # a rename to nothing is refused, not saved


class StartMeetingRequest(BaseModel):
    consentAcknowledged: bool = False


class StartMeetingResponse(BaseModel):
    meeting: Meeting
    liveUrl: str


class ImportMeetingRequest(BaseModel):
    kind: Literal["text", "file", "audio", "youtube"]
    title: str | None = Field(default=None, max_length=300)
    text: str | None = Field(default=None, max_length=5_000_000)  # the transcript itself: pasted, or a file the browser read
    filename: str | None = Field(default=None, max_length=255)  # tells .srt / .vtt / .txt / .md apart when `text` is a file
    path: str | None = Field(default=None, max_length=4096)  # a file on this computer (the desktop app)
    url: str | None = Field(default=None, max_length=2000)
    projectId: str | None = Field(default=None, max_length=200)
    extractIdeas: bool = False


class ImportMeetingResponse(BaseModel):
    meetingId: str
    jobId: str


# ============================================================================
# Transcript
# ============================================================================


class Segment(BaseModel):
    id: str
    startMs: int
    endMs: int
    source: Literal["mic", "system"]
    speaker: str | None = None
    text: str
    state: Literal["provisional", "stable"]
    revision: int = 0
    edited: bool = False


class TranscriptResponse(BaseModel):
    segments: list[Segment]
    # True once the meeting is published (status "done"): only then may segments be edited.
    editable: bool = False
    revision: int = 0
    nextCursor: int | None = None


class EditSegmentRequest(BaseModel):
    """Change one segment's text and/or speaker. baseRevision is the revision the client last saw."""

    text: str | None = None
    speaker: str | None = None
    baseRevision: int


# ============================================================================
# Notes (Shorthand blocks)
# ============================================================================


class Block(BaseModel):
    blockId: str = Field(min_length=1, max_length=200)
    text: str = Field(max_length=50000)
    offsetMs: int = Field(ge=0)


class NotesRequest(BaseModel):
    blocks: list[Block] = Field(max_length=5000)


class NotesResponse(BaseModel):
    blocks: list[Block]


# ============================================================================
# Enhanced Notes
# ============================================================================


class Citation(BaseModel):
    kind: Literal["transcript", "source"]
    segmentId: str | None = None
    startMs: int | None = None
    endMs: int | None = None
    sourceId: str | None = None
    chunkId: str | None = None
    title: str | None = None
    locator: str | None = None


class EnhancedBlock(BaseModel):
    blockId: str
    text: str
    status: Literal["pending", "stable", "edited"]
    citations: list[Citation] = []
    updatedAt: str


class EnhancedResponse(BaseModel):
    style: Literal["standard", "concise"]
    blocks: list[EnhancedBlock]


class EnhanceRequest(BaseModel):
    style: Literal["standard", "concise"] | None = None


class EnhanceJobResponse(BaseModel):
    jobId: str


class EditEnhancedRequest(BaseModel):
    text: str


# ============================================================================
# Summary
# ============================================================================


class SummaryDetail(BaseModel):
    title: str
    body: str


class Summary(BaseModel):
    # none     no summary record exists yet
    # pending  finalization is queued; status will move to running then ready/skipped/unavailable/failed
    # running  LLM call is in progress
    # ready    summary is available
    # skipped  transcript was too short (< MIN_WORDS_FOR_SUMMARY words)
    # unavailable  LLM provider was not reachable at the time of finalization
    # failed   LLM timed out or raised an unrecoverable error
    status: Literal["none", "pending", "running", "ready", "skipped", "unavailable", "failed"]
    overview: str | None = None
    details: list[SummaryDetail] = []
    generatedAt: str | None = None
    revision: int = 0
    edited: bool = False  # written or changed by a person: regenerating it needs an explicit overwrite
    promptVersion: str | None = None


class SummaryJobResponse(BaseModel):
    """POST /summary/regenerate: the run writing the summary (a new one, or the one already in progress)."""

    jobId: str


class PipelineStep(BaseModel):
    """One step after Stop. `reason` is a short code (app/local/pipeline.py REASONS), never model or transcript text:
    queued, recording, not_started, too_short, no_speech, model_unavailable, model_timeout, model_error,
    unusable_output, edited_by_hand, summary_failed, not_generated, interrupted. Null when there is nothing to add."""

    step: Literal["transcript", "summary", "tasks"]
    state: Literal["working", "ready", "failed", "skipped"]
    reason: str | None = None


class PipelineResponse(BaseModel):
    """GET /v1/meetings/{id}/pipeline: every step, in order (transcript, summary, tasks)."""

    meetingId: str
    steps: list[PipelineStep]


# ============================================================================
# Sources (Knowledge)
# ============================================================================


class Label(BaseModel):
    id: str
    name: str
    color: str | None = None


class Source(BaseModel):
    id: str
    kind: Literal["file", "folder", "url", "drive"]
    uri: str
    name: str
    mime: str | None = None
    parentId: str | None = None
    status: Literal["queued", "indexing", "ready", "error"]
    error: str | None = None
    importedAt: str | None = None
    chunkCount: int = 0
    labels: list[Label] = []


class SourceListResponse(BaseModel):
    items: list[Source]
    nextCursor: str | None = None
    total: int
    countsByKind: dict[str, int]


class CreateSourceRequest(BaseModel):
    kind: Literal["file", "folder", "url", "drive"]
    uri: str
    labelIds: list[str] | None = None


class UpdateSourceRequest(BaseModel):
    labelIds: list[str]


class SourceChunk(BaseModel):
    id: str
    ordinal: int
    text: str
    locator: str | None = None


class SourceChunkListResponse(BaseModel):
    items: list[SourceChunk]
    nextCursor: str | None = None


class GraphNode(BaseModel):
    id: str
    type: Literal["source", "label", "meeting"]
    name: str


class GraphEdge(BaseModel):
    from_: str = Field(alias="from")
    to: str
    kind: Literal["labelled", "attached", "child"]


class GraphResponse(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]

    class Config:
        populate_by_name = True


# ============================================================================
# Chat
# ============================================================================


class ChatScope(BaseModel):
    labelIds: list[str] | None = None
    meetingId: str | None = None
    sourceIds: list[str] | None = None


class Thread(BaseModel):
    id: str
    scope: ChatScope
    createdAt: str


class Message(BaseModel):
    id: str
    role: Literal["user", "assistant"]
    text: str
    citations: list[Citation] = []
    createdAt: str


class ThreadResponse(BaseModel):
    thread: Thread
    messages: list[Message] = []


class CreateThreadRequest(BaseModel):
    scope: ChatScope | None = None


class SendMessageRequest(BaseModel):
    text: str = Field(max_length=20000)

    @field_validator("text")
    @classmethod
    def _text(cls, v):
        return _clean(v, field="text")


# ============================================================================
# Models (for selection and download)
# ============================================================================


class Model(BaseModel):
    id: str
    kind: Literal["expert", "generative"]
    name: str
    description: str
    sizeBytes: int | None = None
    required: bool
    selected: bool
    selectedRoles: list[Literal["main", "live"]] = []
    status: Literal["available", "downloading", "ready", "failed"]
    downloadedBytes: int = 0
    error: str | None = None


class ModelsListResponse(BaseModel):
    models: list[Model]


# (ModelProgressEvent removed; use event_schema.STREAM_EVENTS["model.progress"])


# ============================================================================
# Stats
# ============================================================================


class WeeklyStat(BaseModel):
    weekStart: str
    tokens: int


class Stats(BaseModel):
    tokensSaved: int
    weekly: list[WeeklyStat]
    meetingsTranscribed: int
    conversations: int = 0
    sourcesAdded: int
    assistsProvided: int
    cloudCalls: int = 0


# ============================================================================
# Calendar
# ============================================================================


class CalendarEvent(BaseModel):
    id: str
    title: str
    start: str
    end: str
    attendees: list[str] = []


class CalendarEventsResponse(BaseModel):
    items: list[CalendarEvent]


class CalendarImportRequest(BaseModel):
    kind: Literal["ics", "google"]
    path: str | None = None
    calendarId: str | None = None


class CalendarImportResponse(BaseModel):
    imported: int
    lastImportedAt: str


class CalendarStatusResponse(BaseModel):
    lastImportedAt: str | None = None
    connectedAccounts: list[str] = []


# ============================================================================
# Settings
# ============================================================================


class HotkeysSettings(BaseModel):
    toggleTranscribing: str | None = None
    showApp: str | None = None


class Settings(BaseModel):
    openAtLogin: bool = False
    reminders: bool = False
    enhanceStyle: Literal["standard", "concise"] = "standard"
    autoStopMinutes: int | None = None
    generativeModelId: str | None = None
    privacyMode: Literal["offline", "connectors"] = "offline"
    hotkeys: HotkeysSettings = HotkeysSettings()


# ============================================================================
# Live WebSocket events (server-to-client frames)
# These match the frames sent by routers/live.py _to_frame and direct sends.
# ============================================================================


class LiveFrameStatus(BaseModel):
    type: Literal["status"]
    state: Literal["recording", "processing", "done"]


class LiveFrameTranscriptPartial(BaseModel):
    type: Literal["transcript.partial"]
    segment: Segment


class LiveFrameTranscriptStable(BaseModel):
    type: Literal["transcript.stable"]
    segment: Segment


class LiveFrameEnhancedUpdate(BaseModel):
    type: Literal["enhanced.update"]
    block: EnhancedBlock


class LiveFrameAssistSuggestion(BaseModel):
    type: Literal["assist.suggestion"]
    id: str
    offsetMs: int
    question: str
    answer: str
    citations: list[Citation]


class LiveFrameSummaryReady(BaseModel):
    type: Literal["summary.ready"]


class LiveFrameError(BaseModel):
    type: Literal["error"]
    code: str
    detail: str


class LiveFramePong(BaseModel):
    type: Literal["pong"]


# Client-to-server text frames
class LiveClientNote(BaseModel):
    type: Literal["note"]
    blockId: str
    text: str
    offsetMs: int


class LiveClientAssist(BaseModel):
    type: Literal["assist"]
    enabled: bool


class LiveClientEnhance(BaseModel):
    type: Literal["enhance"]
    live: bool
    style: Literal["standard", "concise"]


class LiveClientPing(BaseModel):
    type: Literal["ping"]


# ============================================================================
# Google Connector
# ============================================================================


class GoogleAccount(BaseModel):
    sub: str
    email: str
    name: str
    picture: str | None = None


class GoogleConnector(BaseModel):
    connected: bool
    account: GoogleAccount | None = None
    scopes: list[str] = []
    tokenExpiresAt: str | None = None
    lastSyncAt: str | None = None


class GoogleConnectorPutRequest(BaseModel):
    account: GoogleAccount
    accessToken: str
    expiresAt: str
    scopes: list[str]


# (ConnectorTokenNeededEvent removed; use event_schema.STREAM_EVENTS["connector.token_needed"])


# ============================================================================
# Auth Events
# ============================================================================


class AuthEvent(BaseModel):
    id: str
    at: str
    kind: str
    detail: dict = {}


# ============================================================================
# Ideas
# ============================================================================


class CreateIdeaRequest(BaseModel):
    title: str = Field(max_length=300)
    summary: str | None = Field(None, max_length=20000)
    type: IdeaType | None = None
    projectId: str | None = None


class UpdateIdeaRequest(BaseModel):
    title: str | None = Field(None, max_length=300)
    summary: str | None = Field(None, max_length=20000)
    type: IdeaType | None = None
    projectId: str | None = None
    featureId: str | None = None
    owner: str | None = None
    rubric: dict | None = None


class CreateProjectRequest(BaseModel):
    name: str = Field(max_length=120)
    description: str | None = Field(None, max_length=5000)
    parentId: str | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return _clean(v, field="name")


class UpdateProjectRequest(BaseModel):
    name: str | None = Field(None, max_length=120)
    description: str | None = Field(None, max_length=5000)

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return _clean(v, field="name")


class CreateFeatureRequest(BaseModel):
    name: str = Field(max_length=120)

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return _clean(v, field="name")


class ExtractIdeasRequest(BaseModel):
    projectId: str | None = None


class ResscoreIdeaRequest(BaseModel):
    pass


class HandoffIdeaRequest(BaseModel):
    target: str


# ============================================================================
# Wake route responses
# ============================================================================


class WakeStateResponse(BaseModel):
    state: Literal["armed", "listening", "off", "error"]
    model: str | None = None
    phrase: str | None = None
    trigger: str | None = None
    meeting_id: str | None = None
    bound_to_caller: bool = False
    muted: bool = False         # the running session is muted (POST /v1/wake/mute); false for anyone else
    problem: str | None = None  # why nothing hears the person: no_microphone | no_speaker | no_sound


class WakeArmResponse(BaseModel):
    state: Literal["armed", "listening", "off", "error"]
    changed: bool


class WakeProfileResponse(BaseModel):
    mode: str
    delegate: str
    quiet_hours_enabled: bool


class WakeTriggerResponse(BaseModel):
    triggered: bool
    state: str
    meeting_id: str | None = None


class WakeStartResponse(BaseModel):
    started: bool
    state: str
    meeting_id: str | None = None


class WakeStopResponse(BaseModel):
    """POST /v1/wake/stop. `stopped` is false when no session was running; `state` is the wake listener's after."""

    stopped: bool
    state: str


class WakeMuteRequest(BaseModel):
    muted: bool


class WakeMuteResponse(BaseModel):
    """POST /v1/wake/mute. `muted` is whether the running session is muted now: false when none is running."""

    muted: bool
    state: str


class WakePowerResponse(BaseModel):
    event: Literal["sleep", "wake", "lock", "unlock"]
    handled: bool
    sleeping: bool | None = None


# ============================================================================
# Assistant route responses
# ============================================================================


class AssistantConfigView(BaseModel):
    name: str
    wake_phrase: str
    end_phrases: list[str]
    voice_id: str
    speed: float
    speed_fixed: bool = False   # True when the active voice has one pace and the speed setting is ignored
    system_prompt: str
    persona_label: str


class AssistantFieldState(BaseModel):
    """Whether a saved field changes what the assistant does, so a client can show a fixed one
    as read-only. in_effect: a change applies to the tenant's next voice session (`applies`).
    fixed: PATCH refuses a change with 400 assistant_field_fixed; `reason` says why
    (wake_detector: the wake detector is tuned for one phrase; product_mode: this product
    mode allows no change)."""

    state: Literal["in_effect", "fixed"]
    applies: Literal["next_session"] | None = None
    reason: Literal["wake_detector", "product_mode"] | None = None


class AssistantFieldStates(BaseModel):
    name: AssistantFieldState
    wake_phrase: AssistantFieldState
    end_phrases: AssistantFieldState
    voice_id: AssistantFieldState
    speed: AssistantFieldState
    system_prompt: AssistantFieldState
    persona_label: AssistantFieldState


class AssistantFieldLimits(BaseModel):
    """Bounds PATCH enforces, for a client to show beside the fields."""

    name_max_chars: int
    persona_label_max_chars: int
    system_prompt_max_chars: int
    end_phrases_max: int
    end_phrase_max_chars: int
    end_phrase_max_words: int


class AssistantProfileResponse(BaseModel):
    assistant: AssistantConfigView
    fields: AssistantFieldStates
    limits: AssistantFieldLimits


class AssistantProfileChange(BaseModel):
    """What a PATCH changed and when it takes effect. Settings are read once as a voice session
    opens, so a change applies to the tenant's next session; a session already running for the
    tenant keeps the values it opened with (session_in_progress)."""

    changed: list[str]
    applies: Literal["next_session"]
    device_armed: bool          # the audio device is armed for the caller's tenant
    session_in_progress: bool   # a voice session is running for the caller's tenant now


class AssistantProfilePatchResponse(AssistantProfileResponse):
    change: AssistantProfileChange


class AssistantVoicesResponse(BaseModel):
    voices: list[str]
    speed_fixed: bool = False   # True when the listed voices have no speed control


# ============================================================================
# Ticket route response
# ============================================================================


class TicketResponse(BaseModel):
    ticket: str
    path: str
    expiresInSeconds: int


# ============================================================================
# Data route responses
# ============================================================================


class NotesAcceptedResponse(BaseModel):
    accepted: int
