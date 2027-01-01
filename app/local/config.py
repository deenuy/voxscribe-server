"""Configuration management for the engine.

Loads from environment variables, then from a dotenv file (if VOXSCRIBE_ENV_FILE is set),
then from built-in defaults. Environment variables take precedence.
"""

import dataclasses
import os
import re
from dataclasses import dataclass
from datetime import datetime
from datetime import time as dtime
from pathlib import Path
from typing import Literal

from app.local.config_read import (  # noqa: F401 - same_model is asked of here by others
    _fail,
    _parse_env_file,
    _parse_float,
    _parse_int,
    same_model,
)

# Turn detectors the live path can run: the two energy gates in core's LiveTranscriber, and the two real detectors
# of core's speech capability. Order is the order a person reads in an error message.
LIVE_VAD_MODES = ("adaptive", "fixed", "silero", "heuristic")
MAX_TICKET_TTL_S = 300  # a ticket is a one-shot credential, not a session: keep its lifetime short
# The voices VOXSCRIBE_VOICE_PROVIDER can name, and the voices of the Caramel-2 release core pins.
VOICE_PROVIDERS = ("kokoro", "caramel")
CARAMEL_VOICES = ("caramel-2-female", "caramel-2-male")


def live_vad_mode_unavailable(mode: str) -> str | None:
    """Why `mode` cannot run on this machine, or None when it can.

    The energy gates always run. "heuristic" needs numpy; "silero" also needs onnxruntime and the model that
    faster-whisper ships. The check is the detector's own (`SileroDetector.unavailable_reason`), so the message
    names the missing piece.
    """
    if mode in ("adaptive", "fixed"):
        return None
    try:
        import numpy  # noqa: F401
    except ImportError:
        return "numpy is not installed (uv sync)"
    if mode == "silero":
        from voxscribe.speech.silero import SileroDetector

        return SileroDetector.unavailable_reason()
    return None


_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _hhmm(value: str) -> dtime:
    match = _HHMM.match(value)
    if not match:
        raise ValueError(f"expected HH:MM in 24-hour local time, got {value!r}")
    return dtime(int(match.group(1)), int(match.group(2)))


@dataclass(frozen=True)
class QuietHours:
    """A daily window of local time in which the assistant stays silent (no sound, no session).

    The window may cross midnight ("22:00" to "07:00"). start equal to end is an empty window.
    """

    enabled: bool = False
    start: str = "22:00"
    end: str = "07:00"

    def __post_init__(self) -> None:
        _hhmm(self.start)
        _hhmm(self.end)

    def active(self, now: datetime | None = None) -> bool:
        if not self.enabled:
            return False
        t = (now or datetime.now()).time().replace(second=0, microsecond=0)
        start, end = _hhmm(self.start), _hhmm(self.end)
        if start == end:
            return False
        if start < end:
            return start <= t < end
        return t >= start or t < end


@dataclass
class Config:
    """Typed configuration for the voxscribe engine."""

    # Database
    # Development, in a schema of its own beside the tests. The live database is `voxscribe`, and only its service names it.
    database_url: str = "postgresql://localhost:5432/voxscribe_dev?options=-c%20search_path%3Ddev,public"

    # Providers
    providers: Literal["fake", "local"] = "local"
    backups_dir: str = ""  # where the backup job notes its last good backup; empty when there is none

    # Data directory
    data_dir: str = ""

    # CORS
    allowed_origins: str = ""

    # Privacy mode
    privacy_mode: Literal["offline", "connectors"] = "offline"

    # Logging
    log_level: Literal["debug", "info", "warning", "error"] = "info"

    # Ollama
    ollama_host: str = "http://127.0.0.1:11434"

    # LLM (main model for enrichment, summaries, Ask)
    llm_model: str = "gemma4:12b"
    llm_temperature: float = 0.2
    llm_num_ctx: int = 8192
    llm_max_tokens: int = 1024
    llm_timeout_s: int = 120
    llm_keep_alive: str = "30m"

    # Ask VoxScribe: empty is the main model. The one that checks an answer may be another than the one that wrote it
    ask_model: str = ""
    ask_check_model: str = ""
    # How an answer of Ask is given: in blocks where code can make them, or as text only (VOX-ANS). For the comparison of both
    answer_mode: Literal["blocks", "prose"] = "blocks"

    # Live LLM (for live voice and live assistance)
    live_model: str = "gemma4:e4b"
    live_temperature: float = 0.3
    live_max_tokens: int = 256
    live_timeout_s: int = 20

    # Embedding model
    embed_model: str = "nomic-embed-text"
    embed_dim: int = 768

    # ASR (speech recognition)
    asr_backend: str = "faster_whisper"
    asr_model: str = "small.en"
    asr_language: str = "en"
    asr_device: str = "cpu"
    asr_compute_type: str = "int8"

    # VAD (voice activity detection)
    vad_endpoint_ms: int = 700
    # Live transcription turn detection (VOXSCRIBE_LIVE_VAD_MODE): "adaptive" follows the room's noise floor so
    # quiet or far-field audio is still heard; "fixed" is the original absolute RMS gate; "silero" and "heuristic"
    # segment with core's shared speech capability (voxscribe.speech, ADR 0001) under the SEGMENTATION policy.
    # The default stays "adaptive" until the evaluation (docs/eval-live-vad.md) wins a change. Long continuous
    # speech is cut into a stable line every live_max_segment_ms (0 turns the cut off).
    live_vad_mode: str = "adaptive"
    live_max_segment_ms: int = 15000

    # Retrieval
    retrieval_top_k: int = 6

    # Event stream (/v1/events): how many recent events each tenant's stream keeps for a client that
    # reconnects (VOXSCRIBE_EVENTS_REPLAY_BUFFER), and how many streams are kept at once
    # (VOXSCRIBE_EVENTS_MAX_STREAMS). In memory only; a gap older than the buffer gets a stream.reset.
    events_replay_buffer: int = 1024
    events_max_streams: int = 256

    # Identity: when all three are set, every request must carry a verified person and each person's data is kept
    # apart. With none set, one person uses the engine at a time (the local single-user mode).
    identity_issuer: str = ""
    identity_audience: str = ""
    identity_jwks_url: str = ""
    identity_jwks_file: str = ""

    # The keychain file that holds the key for connector secrets (VOXSCRIBE_KEYCHAIN_PATH). Empty: the login keychain.
    keychain_path: str = ""

    @property
    def tenancy_enforced(self) -> bool:
        return bool(self.identity_issuer and self.identity_audience and self.identity_jwks_url)

    # How long a ticket for the live socket or the event stream stays valid, in seconds (VOXSCRIBE_TICKET_TTL_S).
    # A ticket is used within moments of being issued; the lifetime only covers the round trip.
    ticket_ttl_s: int = 30

    # What this engine's own audio devices are called on a voice session's row (VOXSCRIBE_DEVICE_ID).
    # Empty: the voice scope adapter's name for an unnamed device.
    device_id: str = ""

    # Voice
    voice_enabled: bool = False
    tts_engine: str = "piper"
    tts_voice: str = ""
    voice_barge_in: bool = True
    voice_echo_guard: bool = True
    # Capture clean-up on the engine microphone (T12): echo cancellation against the playback
    # reference (VOXSCRIBE_AEC_ENABLED) and noise suppression (VOXSCRIBE_NOISE_SUPPRESS_ENABLED).
    # voice_echo_guard keeps the time-based mute behind them. Noise suppression is off by
    # default: on the fan-noise fixture at 10 dB SNR it raised recognizer word error
    # (tools/voice_bench/capture_wer.py, results/t12-capture/capture_wer.json).
    aec_enabled: bool = True
    noise_suppress_enabled: bool = False
    voice_max_reply_seconds: int = 20
    voice_mode: str = "default"          # default | classroom | seniorcare
    voice_reply_model: str = "llama3.2"  # 3B-4B class for spoken replies
    voice_spare_model: str | None = None  # answers when that one does not (VOXSCRIBE_VOICE_SPARE_MODEL); has to be installed
    turn_hint: str = "off"              # an audio model's opinion on whether the person is finished (VOXSCRIBE_TURN_HINT): off, watch or on
    # A voice client sends the words so far in the last pause (VOXSCRIBE_HEAD_START). Unset: this one sends none, and an engine takes
    head_start: bool | None = None      # them from a client that does. off on the engine: it takes none, whatever a client has set
    quick_words: bool = False           # a voice client writes the last words down during the pause and waits for them, and a "mm-hm" only holds a reply (VOXSCRIBE_QUICK_WORDS)
    early_clause: bool = False          # the first clause of an answer may be said before its sentence is whole (VOXSCRIBE_EARLY_CLAUSE)
    # The opener and closer of Ask and voice are off until they pass their tests (VOXSCRIBE_WARMTH; VOX-PSN-006). With it off, nothing is said that
    # was not said before, and no model instruction changes.
    warmth: bool = False
    sound_source: str = "microphone"    # what this client hears: microphone | replay | synthetic, for reports (VOXSCRIBE_SOUND_SOURCE)
    answer_alone: bool = False          # a voice client tells the time and does sums while its engine is away (VOXSCRIBE_ANSWER_ALONE)
    turn_hint_model: str = ""           # its file (VOXSCRIBE_TURN_HINT_MODEL). Empty: ~/.voxscribe/turn/ (voice/turn_hint.py)
    voice_lookup_wait_s: float = 8.0  # how long a turn waits for the web search it asked for; 0: never
    # How long a person may pause before the assistant takes its turn (VOXSCRIBE_END_OF_TURN_PAUSE_S). Unset: the profile's value.
    end_of_turn_pause_s: float | None = None
    # How the assistant talks (VOXSCRIBE_VOICE_EXPRESSIVENESS, PL66): "plain" (the engine's replies
    # as before) or "natural" (a spoken register). Unset: the product mode's default, natural for
    # personal and IdeaScribe, plain for senior care and classroom (app/local/voice/expression.py).
    voice_expressiveness: str | None = None
    # In natural, a reply whose speech has not started this long after the turn closed is
    # preceded by one short thinking line (VOXSCRIBE_VOICE_THINKING_AFTER_S, PL67).
    voice_thinking_after_s: float = 1.5
    # While the device waits for the wake phrase, the recognizer, the reply model and the voice
    # each do a moment of work this often, so none of them has been unloaded or pushed out of
    # memory when a person speaks (VOXSCRIBE_VOICE_KEEP_WARM_S; 0 turns it off).
    voice_keep_warm_s: float = 60.0
    # A voice session ends after this long listening with no usable speech, however loud the
    # room (VOXSCRIBE_VOICE_NO_SPEECH_LIMIT_S, PL61). Only recognised speech extends a wait.
    voice_no_speech_limit_s: float = 120.0
    # Which voice speaks (VOXSCRIBE_VOICE_PROVIDER): "kokoro" or "caramel" (Caramel-2, Apple Silicon,
    # the `caramel` extra and provisioned weights). A Caramel voice that cannot run speaks with
    # Kokoro and health gives the reason (app/local/voice/voice_provider.py).
    voice_provider: str = "kokoro"
    # The Caramel weights folder (VOXSCRIBE_CARAMEL_WEIGHTS_DIR). Empty: core's default folder for
    # the pinned revision, ~/.voxscribe/caramel/<revision>/.
    caramel_weights_dir: str = ""
    # A folder of added Caramel voice profiles with their voices.json (VOXSCRIBE_CARAMEL_VOICES_DIR).
    # Empty: only the pinned release's voices (app/local/voice/caramel_voices.py).
    caramel_voices_dir: str = ""
    # The Caramel voice when the session's stored voice is not one of its own (VOXSCRIBE_CARAMEL_VOICE).
    caramel_voice: str = "caramel-2-female"
    # The GPU memory limit the Caramel engine runs under, in GB (VOXSCRIBE_CARAMEL_MEMORY_LIMIT_GB).
    caramel_memory_limit_gb: float = 6.0

    # Wake word — any phrase, no model training required (VOXSCRIBE_WAKE_PHRASE)
    wake_phrase: str = "hey vox"

    # Quiet hours (VOXSCRIBE_QUIET_HOURS_ENABLED, _START, _END; local time, HH:MM): a wake inside the
    # window is recorded as rejected and nothing is played.
    quiet_hours: QuietHours = dataclasses.field(default_factory=QuietHours)

    # Context header injected into every reply turn. vox_timezone (VOX_TIMEZONE) is the device's
    # IANA zone; empty means the operating system's (reminders and timers, voice/reminder_store.py
    # device_zone), and UTC where nothing else can be read.
    vox_timezone: str = ""
    vox_location: str = ""
    vox_user_name: str = ""

    # Retention: how many days to keep wake candidate rows and tool-call records before the
    # periodic sweep deletes them. 0 (the default) means keep forever; set to a positive integer
    # to enable deletion.
    wake_candidate_retention_days: int = 0
    tool_call_retention_days: int = 0

    # Reminders and timers that came due while the engine was not running are delivered once as
    # missed at the next start when they are at most this old, in seconds; older ones are only
    # listed as missed (VOXSCRIBE_REMINDER_MISSED_WINDOW_S). Also how long a line owed to the
    # next session stays owed.
    reminder_missed_window_s: int = 12 * 3600

    # A watch of the news (app/local/responsibilities/sources.py). Which of the sources it knows are looked at
    # (VOXSCRIBE_WATCH_SOURCES: names with commas, or "none"), feeds that the operator adds (VOXSCRIBE_WATCH_FEEDS:
    # "name|address" or "name|address|record" for a source of record, with semicolons between them), and how often it
    # looks unless the person says otherwise (VOXSCRIBE_WATCH_EVERY_S). A source outside this machine is never asked
    # more often than every five minutes. "none" as VOXSCRIBE_WATCH_JUDGE: no model reads what was found.
    watch_sources: tuple[str, ...] = ("gdelt", "npr")
    watch_feeds: tuple[tuple[str, str, bool], ...] = ()
    watch_every_s: int = 600
    watch_judge: str = ""

    # What the tool servers need, by variable name (app/local/connectors/catalog.py lists them). Each
    # value is given only to the process of the connector that names it. Left out of repr(): one may
    # be a secret.
    connector_env: dict[str, str] = dataclasses.field(default_factory=dict, repr=False)
    # Where Bookhound's own connector listens (VOXSCRIBE_BOOKHOUND_URL). Loopback only. Its credential
    # is not a setting: the person enters it, and it is kept encrypted (app/local/connector_secrets.py).
    bookhound_url: str = "http://127.0.0.1:8600/mcp"

    # Apple calendars and reminders on this Mac (app/local/tools/apple.py). With identity configured,
    # the one tenant whose calendars the helper holds, as its schema name (VOXSCRIBE_APPLE_HELPER_TENANT);
    # empty means nobody. Calendars never read out, by name (VOXSCRIBE_APPLE_CALENDARS_EXCLUDE, commas).
    apple_helper_tenant: str = ""
    apple_calendars_exclude: tuple[str, ...] = ()

    # The limits of a background run (VOXSCRIBE_RUN_MAX_<NAME>; app/local/agents/budgets.py lists them
    # with their defaults and maximums). Here are only those the operator set.
    run_limits: dict[str, int] = dataclasses.field(default_factory=dict)

    # Traces (app/local/observability). They are kept this long and to this size for each person
    # (VOXSCRIBE_TRACE_RETENTION_DAYS, VOXSCRIBE_TRACE_MAX_MB); neither bound can be switched off.
    trace_retention_days: int = 30
    trace_max_mb: int = 1024
    # The Quality page (VOX-OBS-011): the conversations of Ask with their figures. Off until switched on (VOXSCRIBE_QUALITY_DASHBOARD).
    quality_dashboard: bool = False
    # The choice of an avatar (VOX-PSN). Off until switched on (VOXSCRIBE_AVATARS).
    avatars: bool = False
    # One Vox behind voice and writing (app/local/assembled.py, turns/one.py): the same picture of the person, one conversation, and the
    # answer graph of Ask behind a spoken request. Off until switched on (VOXSCRIBE_ONE_VOX). With it off nothing is said or kept that was not before.
    one_vox: bool = False
    # One memory behind voice and writing (app/local/memory_service.py): the profile held ready, recall within its time, work kept in a table.
    # Off until switched on (VOXSCRIBE_SHARED_MEMORY), and only with one Vox.
    shared_memory: bool = False
    # What the person follows, fetched before they ask, and what Vox says while a lookup runs (app/local/feeds/, app/local/turns/bridge.py).
    # Off until switched on (VOXSCRIBE_FEEDS). Films and series come from TMDB with the operator's own key (VOXSCRIBE_TMDB_KEY, never logged),
    # and without one from a web search.
    feeds: bool = False
    tmdb_key: str = dataclasses.field(default="", repr=False)       # never in a log or a repr
    # A warm word about once an hour (app/local/checkins/). Off until switched on (VOXSCRIBE_CHECKINS), and then only when the person turned it on.
    checkins: bool = False
    # How Vox speaks follows the person's day (app/local/moods/). Off until switched on (VOXSCRIBE_MOODS), and then the timetable only when the person turned it on.
    moods: bool = False
    # Places near the person from OpenStreetMap before the web is asked (app/local/places/). Off until switched on (VOXSCRIBE_PLACES).
    places: bool = False
    # Routines that research: job boards, each find opened and checked, a result in a fixed form (app/local/ask/routines/research.py). Off until
    # switched on (VOXSCRIBE_RESEARCH_ROUTINES). Off, a routine of that kind keeps its rows and its rhythm and looks for nothing.
    research_routines: bool = False
    # Career Scout, an agent with a memory and a process of its own (app/local/ask/scout/, docs/career-scout.md). Off until switched on
    # (VOXSCRIBE_SCOUT_AGENT_ENABLED). Off, its routine is Vox's again and works as before.
    scout_agent_enabled: bool = False
    # The AI staff on one board, with Vox as the chief (app/local/staff/). Off until switched on (VOXSCRIBE_STAFF_BOARD). Off, there is no board, no end
    # is set for a watch that the person gave none, and nothing is looked after that was not before.
    staff_board: bool = False
    # The key for Google Maps, asked before that map (app/local/places/maps.py, VOXSCRIBE_GOOGLE_MAPS_KEY). Empty: it is not asked.
    google_maps_key: str = dataclasses.field(default="", repr=False)
    # What Vox has to tell goes to the phone while no app is connected (app/local/phone/). Off without an address and a topic: VOXSCRIBE_NTFY_URL,
    # VOXSCRIBE_NTFY_TOPIC and, for a server that asks for one, VOXSCRIBE_NTFY_TOKEN. Whoever knows the topic reads the messages: never in a log.
    ntfy_url: str = dataclasses.field(default="", repr=False)
    ntfy_topic: str = dataclasses.field(default="", repr=False)
    ntfy_token: str = dataclasses.field(default="", repr=False)

    # Every call to somebody else's computer is written down before it is made, with the exact text that goes (app/local/egress/,
    # VOXSCRIBE_EGRESS_LOG). Off in code. On, a call whose row cannot be written is not made. Rows are kept this long (VOXSCRIBE_EGRESS_RETENTION_DAYS).
    egress_log: bool = False
    egress_retention_days: int = 365

    # A record of each conversation while it goes on: its setup, how each turn went and how it ended (app/local/record/,
    # VOXSCRIBE_CONVERSATION_RECORD). No words, which stay where they are. Off until switched on.
    conversation_record: bool = False
    conversation_tone: bool = False     # a few words on the tone of a talk in its summary (VOXSCRIBE_CONVERSATION_TONE). Never on health, and no judgement
    # What the AI models were used for (docs/usage.md). Single calls are kept this long, then only the sums of their
    # days (VOXSCRIBE_USAGE_RETENTION_DAYS, VOXSCRIBE_USAGE_SUMS_RETENTION_DAYS). The first is at least 62: this month
    # is compared with the one before. usage_rates_file names the operator's prices for models outside this machine
    # (VOXSCRIBE_USAGE_RATES_FILE); empty means that none is known.
    usage_retention_days: int = 90
    usage_sums_retention_days: int = 1095
    usage_rates_file: str = ""

    # Maximum request body size for uploads and imports, in bytes (VOXSCRIBE_MAX_UPLOAD_BYTES).
    # Requests that declare a larger Content-Length are refused before the body is read into memory.
    # Default 50 MiB. 0 means no limit (not recommended in production).
    max_upload_bytes: int = 50 * 1024 * 1024

    @classmethod
    def from_env(cls, env_file: str | None = None) -> "Config":
        """Load configuration from environment.

        Precedence:
        1. Environment variables
        2. Dotenv file (if env_file or VOXSCRIBE_ENV_FILE points to one)
        3. Built-in defaults (in the dataclass)
        """
        # Load dotenv file: explicit arg > VOXSCRIBE_ENV_FILE env var > .env in CWD
        env_vars = {}
        if env_file is None:
            env_file = os.environ.get("VOXSCRIBE_ENV_FILE")
        if env_file is None:
            candidate = Path.cwd() / ".env"
            if candidate.exists():
                env_file = str(candidate)

        if env_file and Path(env_file).exists():
            env_vars = _parse_env_file(env_file)

        # Merge with OS environment (OS env takes precedence)
        for key, value in os.environ.items():
            if key.startswith("VOXSCRIBE_") or key in ("OLLAMA_HOST",):
                env_vars[key] = value

        # Build config with validated values
        config_dict = {}

        # Database URL
        db_url = env_vars.get("VOXSCRIBE_DATABASE_URL")
        if db_url:
            config_dict["database_url"] = db_url

        # Identity
        for env_name, field in (
            ("VOXSCRIBE_IDENTITY_ISSUER", "identity_issuer"),
            ("VOXSCRIBE_IDENTITY_AUDIENCE", "identity_audience"),
            ("VOXSCRIBE_IDENTITY_JWKS_URL", "identity_jwks_url"),
            ("VOXSCRIBE_IDENTITY_JWKS_FILE", "identity_jwks_file"),
            ("VOXSCRIBE_KEYCHAIN_PATH", "keychain_path"),
        ):
            value = env_vars.get(env_name, "").strip()
            if value:
                config_dict[field] = value
        configured = [bool(config_dict.get(f)) for f in ("identity_issuer", "identity_audience", "identity_jwks_url")]
        if any(configured) and not all(configured):
            _fail("VOXSCRIBE_IDENTITY_*", "set all of ISSUER, AUDIENCE and JWKS_URL, or none of them")

        # Tickets
        config_dict["ticket_ttl_s"] = _parse_int(env_vars, "VOXSCRIBE_TICKET_TTL_S", cls.ticket_ttl_s)
        if not 1 <= config_dict["ticket_ttl_s"] <= MAX_TICKET_TTL_S:
            _fail("VOXSCRIBE_TICKET_TTL_S", f"must be between 1 and {MAX_TICKET_TTL_S} seconds")

        # Device
        device_id = env_vars.get("VOXSCRIBE_DEVICE_ID", "").strip()
        if device_id:
            config_dict["device_id"] = device_id

        config_dict["backups_dir"] = env_vars.get("VOXSCRIBE_BACKUPS_DIR", "").strip()

        # Providers
        providers = env_vars.get("VOXSCRIBE_PROVIDERS", "").strip()
        if providers:
            if providers not in ("fake", "local"):
                _fail("VOXSCRIBE_PROVIDERS", f"must be 'fake' or 'local', got {providers!r}")
            config_dict["providers"] = providers

        # Data directory
        data_dir = env_vars.get("VOXSCRIBE_DATA_DIR", "").strip()
        if data_dir:
            config_dict["data_dir"] = data_dir

        # Allowed origins
        allowed_origins = env_vars.get("VOXSCRIBE_ALLOWED_ORIGINS", "").strip()
        if allowed_origins:
            config_dict["allowed_origins"] = allowed_origins

        # Privacy mode
        privacy_mode = env_vars.get("VOXSCRIBE_PRIVACY_MODE", "").strip()
        if privacy_mode:
            if privacy_mode not in ("offline", "connectors"):
                _fail("VOXSCRIBE_PRIVACY_MODE", f"must be 'offline' or 'connectors', got {privacy_mode!r}")
            config_dict["privacy_mode"] = privacy_mode

        # Log level
        log_level = env_vars.get("VOXSCRIBE_LOG_LEVEL", "").strip().lower()
        if log_level:
            if log_level not in ("debug", "info", "warning", "error"):
                _fail("VOXSCRIBE_LOG_LEVEL", f"must be debug|info|warning|error, got {log_level!r}")
            config_dict["log_level"] = log_level

        # Ollama host
        ollama_host = env_vars.get("OLLAMA_HOST", "").strip()
        if ollama_host:
            config_dict["ollama_host"] = ollama_host

        # LLM (main model)
        llm_model = env_vars.get("VOXSCRIBE_LLM_MODEL", "").strip()
        if llm_model:
            config_dict["llm_model"] = llm_model

        config_dict["llm_temperature"] = _parse_float(env_vars, "VOXSCRIBE_LLM_TEMPERATURE", 0.2)
        config_dict["llm_num_ctx"] = _parse_int(env_vars, "VOXSCRIBE_LLM_NUM_CTX", 8192)
        config_dict["llm_max_tokens"] = _parse_int(env_vars, "VOXSCRIBE_LLM_MAX_TOKENS", 1024)
        config_dict["llm_timeout_s"] = _parse_int(env_vars, "VOXSCRIBE_LLM_TIMEOUT_S", 120)

        llm_keep_alive = env_vars.get("VOXSCRIBE_LLM_KEEP_ALIVE", "").strip()
        if llm_keep_alive:
            config_dict["llm_keep_alive"] = llm_keep_alive

        config_dict["ask_model"] = env_vars.get("VOXSCRIBE_ASK_MODEL", "").strip()
        config_dict["ask_check_model"] = env_vars.get("VOXSCRIBE_ASK_CHECK_MODEL", "").strip()

        # Live LLM
        live_model = env_vars.get("VOXSCRIBE_LIVE_MODEL", "").strip()
        if live_model:
            config_dict["live_model"] = live_model

        config_dict["live_temperature"] = _parse_float(env_vars, "VOXSCRIBE_LIVE_TEMPERATURE", 0.3)
        config_dict["live_max_tokens"] = _parse_int(env_vars, "VOXSCRIBE_LIVE_MAX_TOKENS", 256)
        config_dict["live_timeout_s"] = _parse_int(env_vars, "VOXSCRIBE_LIVE_TIMEOUT_S", 20)

        # Embedding model
        embed_model = env_vars.get("VOXSCRIBE_EMBED_MODEL", "").strip()
        if embed_model:
            config_dict["embed_model"] = embed_model

        config_dict["embed_dim"] = _parse_int(env_vars, "VOXSCRIBE_EMBED_DIM", 768)

        # Validate embed_dim
        if config_dict["embed_dim"] <= 0:
            _fail("VOXSCRIBE_EMBED_DIM", "must be positive")

        # ASR
        asr_backend = env_vars.get("VOXSCRIBE_ASR_BACKEND", "").strip()
        if asr_backend:
            if asr_backend not in ("faster_whisper",):
                _fail("VOXSCRIBE_ASR_BACKEND", f"must be 'faster_whisper', got {asr_backend!r}")
            config_dict["asr_backend"] = asr_backend

        asr_model = env_vars.get("VOXSCRIBE_ASR_MODEL", "").strip()
        if asr_model:
            config_dict["asr_model"] = asr_model

        asr_language = env_vars.get("VOXSCRIBE_ASR_LANGUAGE", "").strip()
        if asr_language:
            config_dict["asr_language"] = asr_language

        asr_device = env_vars.get("VOXSCRIBE_ASR_DEVICE", "").strip()
        if asr_device:
            config_dict["asr_device"] = asr_device

        asr_compute_type = env_vars.get("VOXSCRIBE_ASR_COMPUTE_TYPE", "").strip()
        if asr_compute_type:
            config_dict["asr_compute_type"] = asr_compute_type

        # VAD
        config_dict["vad_endpoint_ms"] = _parse_int(env_vars, "VOXSCRIBE_VAD_ENDPOINT_MS", 700)
        live_vad_mode = env_vars.get("VOXSCRIBE_LIVE_VAD_MODE", "").strip().lower()
        if live_vad_mode:
            if live_vad_mode not in LIVE_VAD_MODES:
                _fail("VOXSCRIBE_LIVE_VAD_MODE", f"must be one of {', '.join(LIVE_VAD_MODES)}, got {live_vad_mode!r}")
            reason = live_vad_mode_unavailable(live_vad_mode)
            if reason:
                # No silent fallback: a detector that cannot run is a startup error, not a quiet switch to energy.
                _fail("VOXSCRIBE_LIVE_VAD_MODE", f"{live_vad_mode!r} is not available here: {reason}")
            config_dict["live_vad_mode"] = live_vad_mode
        config_dict["live_max_segment_ms"] = _parse_int(env_vars, "VOXSCRIBE_LIVE_MAX_SEGMENT_MS", 15000)

        # Retrieval
        config_dict["retrieval_top_k"] = _parse_int(env_vars, "VOXSCRIBE_RETRIEVAL_TOP_K", 6)

        # A watch of the news
        config_dict["watch_every_s"] = max(1, _parse_int(env_vars, "VOXSCRIBE_WATCH_EVERY_S", cls.watch_every_s))
        config_dict["watch_judge"] = env_vars.get("VOXSCRIBE_WATCH_JUDGE", "").strip()
        if (named := env_vars.get("VOXSCRIBE_WATCH_SOURCES", "").strip()):
            config_dict["watch_sources"] = tuple(x.strip() for x in named.split(",") if x.strip() and x.strip() != "none")
        feeds = [[y.strip() for y in x.split("|")] for x in env_vars.get("VOXSCRIBE_WATCH_FEEDS", "").split(";") if x.strip()]
        if any(len(x) not in (2, 3) or not x[1].startswith(("http://", "https://")) for x in feeds):
            _fail("VOXSCRIBE_WATCH_FEEDS", "each feed is name|address or name|address|record")
        config_dict["watch_feeds"] = tuple((x[0], x[1], x[2:] == ["record"]) for x in feeds)

        # Event stream bounds
        for env_name, field in (
            ("VOXSCRIBE_EVENTS_REPLAY_BUFFER", "events_replay_buffer"),
            ("VOXSCRIBE_EVENTS_MAX_STREAMS", "events_max_streams"),
        ):
            value = _parse_int(env_vars, env_name, getattr(cls, field))
            if value < 1:
                _fail(env_name, f"must be at least 1, got {value}")
            config_dict[field] = value

        # Voice (planned, accepted but unused)
        voice_enabled = env_vars.get("VOXSCRIBE_VOICE_ENABLED", "").strip().lower()
        if voice_enabled:
            config_dict["voice_enabled"] = voice_enabled in ("true", "1", "yes")

        tts_engine = env_vars.get("VOXSCRIBE_TTS_ENGINE", "").strip()
        if tts_engine:
            config_dict["tts_engine"] = tts_engine

        tts_voice = env_vars.get("VOXSCRIBE_TTS_VOICE", "").strip()
        if tts_voice:
            config_dict["tts_voice"] = tts_voice

        voice_barge_in = env_vars.get("VOXSCRIBE_VOICE_BARGE_IN", "").strip().lower()
        if voice_barge_in:
            config_dict["voice_barge_in"] = voice_barge_in in ("true", "1", "yes")

        voice_echo_guard = env_vars.get("VOXSCRIBE_VOICE_ECHO_GUARD", "").strip().lower()
        if voice_echo_guard:
            config_dict["voice_echo_guard"] = voice_echo_guard in ("true", "1", "yes")

        for env_name, field in (("VOXSCRIBE_AEC_ENABLED", "aec_enabled"),
                                ("VOXSCRIBE_NOISE_SUPPRESS_ENABLED", "noise_suppress_enabled")):
            value = env_vars.get(env_name, "").strip().lower()
            if value:
                config_dict[field] = value in ("true", "1", "yes")

        config_dict["voice_max_reply_seconds"] = _parse_int(
            env_vars, "VOXSCRIBE_VOICE_MAX_REPLY_SECONDS", 20
        )

        voice_mode = env_vars.get("VOXSCRIBE_VOICE_MODE", "").strip().lower()
        if voice_mode:
            if voice_mode not in ("default", "classroom", "seniorcare"):
                _fail("VOXSCRIBE_VOICE_MODE", f"must be default|classroom|seniorcare, got {voice_mode!r}")
            config_dict["voice_mode"] = voice_mode

        pause_raw = env_vars.get("VOXSCRIBE_END_OF_TURN_PAUSE_S", "").strip()
        if pause_raw:
            try:
                pause_value = float(pause_raw)
            except ValueError:
                _fail("VOXSCRIBE_END_OF_TURN_PAUSE_S", f"must be a number of seconds, got {pause_raw!r}")
            if not 0.3 <= pause_value <= 60.0:
                _fail("VOXSCRIBE_END_OF_TURN_PAUSE_S", f"must be between 0.3 and 60, got {pause_raw!r}")
            config_dict["end_of_turn_pause_s"] = pause_value

        expressiveness = env_vars.get("VOXSCRIBE_VOICE_EXPRESSIVENESS", "").strip().lower()
        if expressiveness:
            if expressiveness not in ("plain", "natural"):
                _fail("VOXSCRIBE_VOICE_EXPRESSIVENESS",
                      f"must be plain|natural, got {expressiveness!r}")
            config_dict["voice_expressiveness"] = expressiveness

        thinking_raw = env_vars.get("VOXSCRIBE_VOICE_THINKING_AFTER_S", "").strip()
        if thinking_raw:
            try:
                thinking_after = float(thinking_raw)
            except ValueError:
                _fail("VOXSCRIBE_VOICE_THINKING_AFTER_S",
                      f"must be a number of seconds, got {thinking_raw!r}")
            if not 0.5 <= thinking_after <= 10.0:
                _fail("VOXSCRIBE_VOICE_THINKING_AFTER_S",
                      f"must be between 0.5 and 10, got {thinking_raw!r}")
            config_dict["voice_thinking_after_s"] = thinking_after

        warm_raw = env_vars.get("VOXSCRIBE_VOICE_KEEP_WARM_S", "").strip()
        if warm_raw:
            try:
                keep_warm = float(warm_raw)
            except ValueError:
                _fail("VOXSCRIBE_VOICE_KEEP_WARM_S",
                      f"must be a number of seconds, got {warm_raw!r}")
            if keep_warm != 0 and not 15.0 <= keep_warm <= 600.0:
                _fail("VOXSCRIBE_VOICE_KEEP_WARM_S",
                      f"must be 0 (off) or between 15 and 600, got {warm_raw!r}")
            config_dict["voice_keep_warm_s"] = keep_warm

        limit_raw = env_vars.get("VOXSCRIBE_VOICE_NO_SPEECH_LIMIT_S", "").strip()
        if limit_raw:
            try:
                limit_value = float(limit_raw)
            except ValueError:
                _fail("VOXSCRIBE_VOICE_NO_SPEECH_LIMIT_S",
                      f"must be a number of seconds, got {limit_raw!r}")
            if not 30.0 <= limit_value <= 3600.0:
                _fail("VOXSCRIBE_VOICE_NO_SPEECH_LIMIT_S",
                      f"must be between 30 and 3600, got {limit_raw!r}")
            config_dict["voice_no_speech_limit_s"] = limit_value

        config_dict["voice_lookup_wait_s"] = _parse_float(env_vars, "VOXSCRIBE_LOOKUP_WAIT_S", cls.voice_lookup_wait_s)
        voice_reply_model = env_vars.get("VOXSCRIBE_VOICE_REPLY_MODEL", "").strip()
        if voice_reply_model:
            config_dict["voice_reply_model"] = voice_reply_model
        for env_name, field in (("VOXSCRIBE_VOICE_SPARE_MODEL", "voice_spare_model"), ("VOXSCRIBE_TURN_HINT_MODEL", "turn_hint_model")):
            if given := env_vars.get(env_name, "").strip():
                config_dict[field] = given
        for env_name, field in (("VOXSCRIBE_HEAD_START", "head_start"), ("VOXSCRIBE_ANSWER_ALONE", "answer_alone"), ("VOXSCRIBE_EARLY_CLAUSE", "early_clause"), ("VOXSCRIBE_QUICK_WORDS", "quick_words"),
                                ("VOXSCRIBE_QUALITY_DASHBOARD", "quality_dashboard"), ("VOXSCRIBE_WARMTH", "warmth"),
                                ("VOXSCRIBE_AVATARS", "avatars"), ("VOXSCRIBE_ONE_VOX", "one_vox"), ("VOXSCRIBE_SHARED_MEMORY", "shared_memory"), ("VOXSCRIBE_FEEDS", "feeds"), ("VOXSCRIBE_CHECKINS", "checkins"), ("VOXSCRIBE_MOODS", "moods"), ("VOXSCRIBE_PLACES", "places"),
                                ("VOXSCRIBE_RESEARCH_ROUTINES", "research_routines"), ("VOXSCRIBE_SCOUT_AGENT_ENABLED", "scout_agent_enabled"), ("VOXSCRIBE_STAFF_BOARD", "staff_board"), ("VOXSCRIBE_EGRESS_LOG", "egress_log"), ("VOXSCRIBE_CONVERSATION_RECORD", "conversation_record"), ("VOXSCRIBE_CONVERSATION_TONE", "conversation_tone")):
            if given := env_vars.get(env_name, "").strip().lower():
                config_dict[field] = given in ("on", "true", "1", "yes")
        for env_name, field in (("VOXSCRIBE_TMDB_KEY", "tmdb_key"), ("VOXSCRIBE_NTFY_URL", "ntfy_url"), ("VOXSCRIBE_NTFY_TOPIC", "ntfy_topic"), ("VOXSCRIBE_NTFY_TOKEN", "ntfy_token"),
                                ("VOXSCRIBE_GOOGLE_MAPS_KEY", "google_maps_key")):
            if given := env_vars.get(env_name, "").strip():
                config_dict[field] = given
        for env_name, field, choices in (("VOXSCRIBE_TURN_HINT", "turn_hint", ("off", "watch", "on")), ("VOXSCRIBE_ANSWER_MODE", "answer_mode", ("blocks", "prose")),
                                         ("VOXSCRIBE_SOUND_SOURCE", "sound_source", ("microphone", "replay", "synthetic"))):
            if given := env_vars.get(env_name, "").strip().lower():
                if given not in choices:
                    _fail(env_name, f"must be {'|'.join(choices)}, got {given!r}")
                config_dict[field] = given
        if config_dict.get("providers", cls.providers) != "fake":
            reply = config_dict.get("voice_reply_model", cls.voice_reply_model)
            for env_name, field in (("VOXSCRIBE_LLM_MODEL", "llm_model"), ("VOXSCRIBE_LIVE_MODEL", "live_model"),
                                    ("VOXSCRIBE_ASK_MODEL", "ask_model"), ("VOXSCRIBE_ASK_CHECK_MODEL", "ask_check_model")):
                model = config_dict.get(field, getattr(cls, field))
                if model and same_model(model, reply):
                    _fail(env_name, f"{reply} answers the person and is reserved for that "
                                    "(VOXSCRIBE_VOICE_REPLY_MODEL). Other work on it would make every answer wait")

        voice_provider = env_vars.get("VOXSCRIBE_VOICE_PROVIDER", "").strip().lower()
        if voice_provider:
            if voice_provider not in VOICE_PROVIDERS:
                _fail("VOXSCRIBE_VOICE_PROVIDER",
                      f"must be {'|'.join(VOICE_PROVIDERS)}, got {voice_provider!r}")
            config_dict["voice_provider"] = voice_provider

        caramel_weights_dir = env_vars.get("VOXSCRIBE_CARAMEL_WEIGHTS_DIR", "").strip()
        if caramel_weights_dir:
            config_dict["caramel_weights_dir"] = caramel_weights_dir

        caramel_voices_dir = env_vars.get("VOXSCRIBE_CARAMEL_VOICES_DIR", "").strip()
        if caramel_voices_dir:
            config_dict["caramel_voices_dir"] = caramel_voices_dir

        caramel_voice = env_vars.get("VOXSCRIBE_CARAMEL_VOICE", "").strip().lower()
        if caramel_voice:
            if caramel_voice not in CARAMEL_VOICES:
                from app.local.voice import caramel_voices

                added = caramel_voices.read(caramel_voices_dir)
                if caramel_voice not in added.usable:
                    known = "|".join(CARAMEL_VOICES + tuple(added.usable))
                    why = caramel_voices.refusal(caramel_voices_dir, caramel_voice)
                    _fail("VOXSCRIBE_CARAMEL_VOICE",
                          f"must be {known}, got {caramel_voice!r}" + (f" ({why})" if why else ""))
            config_dict["caramel_voice"] = caramel_voice

        memory_raw = env_vars.get("VOXSCRIBE_CARAMEL_MEMORY_LIMIT_GB", "").strip()
        if memory_raw:
            try:
                memory_gb = float(memory_raw)
            except ValueError:
                _fail("VOXSCRIBE_CARAMEL_MEMORY_LIMIT_GB", f"must be a number of GB, got {memory_raw!r}")
            if not memory_gb > 0:
                _fail("VOXSCRIBE_CARAMEL_MEMORY_LIMIT_GB", f"must be above 0, got {memory_raw!r}")
            config_dict["caramel_memory_limit_gb"] = memory_gb

        wake_phrase = env_vars.get("VOXSCRIBE_WAKE_PHRASE", "").strip().lower()
        if wake_phrase:
            config_dict["wake_phrase"] = wake_phrase

        quiet_kw: dict = {}
        quiet_enabled = env_vars.get("VOXSCRIBE_QUIET_HOURS_ENABLED", "").strip().lower()
        if quiet_enabled:
            quiet_kw["enabled"] = quiet_enabled in ("true", "1", "yes")
        for env_name, key in (("VOXSCRIBE_QUIET_HOURS_START", "start"),
                              ("VOXSCRIBE_QUIET_HOURS_END", "end")):
            value = env_vars.get(env_name, "").strip()
            if value:
                try:
                    _hhmm(value)
                except ValueError as exc:
                    _fail(env_name, str(exc))
                quiet_kw[key] = value
        if quiet_kw:
            config_dict["quiet_hours"] = QuietHours(**quiet_kw)

        # Context header — read VOX_* from .env or os.environ
        for env_key, field in (
            ("VOX_TIMEZONE", "vox_timezone"),
            ("VOX_LOCATION", "vox_location"),
            ("VOX_USER_NAME", "vox_user_name"),
        ):
            val = env_vars.get(env_key, "") or os.environ.get(env_key, "")
            if val.strip():
                config_dict[field] = val.strip()

        # Retention
        config_dict["wake_candidate_retention_days"] = _parse_int(
            env_vars, "VOXSCRIBE_WAKE_CANDIDATE_RETENTION_DAYS", 0
        )
        config_dict["tool_call_retention_days"] = _parse_int(
            env_vars, "VOXSCRIBE_TOOL_CALL_RETENTION_DAYS", 0
        )
        config_dict["reminder_missed_window_s"] = _parse_int(
            env_vars, "VOXSCRIBE_REMINDER_MISSED_WINDOW_S", cls.reminder_missed_window_s
        )

        from app.local.agents import budgets
        from app.local.connectors.catalog import ENV_NAMES

        config_dict["bookhound_url"] = (env_vars.get("VOXSCRIBE_BOOKHOUND_URL", "").strip()
                                        or cls.bookhound_url)
        config_dict["connector_env"] = {
            name: env_vars[name].strip() for name in ENV_NAMES if env_vars.get(name, "").strip()}
        config_dict["run_limits"] = {
            name: _parse_int(env_vars, key, 0) for name in budgets.MAXIMA
            if env_vars.get(key := budgets.ENV_PREFIX + name.upper(), "").strip()}
        try:
            budgets.Limits.from_settings(config_dict["run_limits"])
        except ValueError as exc:
            _fail("run limits", str(exc))

        config_dict["apple_helper_tenant"] = env_vars.get("VOXSCRIBE_APPLE_HELPER_TENANT", "").strip()
        config_dict["apple_calendars_exclude"] = tuple(
            name.strip().casefold() for name in env_vars.get("VOXSCRIBE_APPLE_CALENDARS_EXCLUDE", "").split(",")
            if name.strip())

        for env_name, field, most in (("VOXSCRIBE_TRACE_RETENTION_DAYS", "trace_retention_days", 365),
                                      ("VOXSCRIBE_TRACE_MAX_MB", "trace_max_mb", 100_000)):
            value = _parse_int(env_vars, env_name, getattr(cls, field))
            if not 1 <= value <= most:
                _fail(env_name, f"must be between 1 and {most}: traces are always bounded, got {value}")
            config_dict[field] = value

        for env_name, field, least in (("VOXSCRIBE_USAGE_RETENTION_DAYS", "usage_retention_days", 62),
                                       ("VOXSCRIBE_USAGE_SUMS_RETENTION_DAYS", "usage_sums_retention_days", 90)):
            value = _parse_int(env_vars, env_name, getattr(cls, field))
            if not least <= value <= 3650:
                _fail(env_name, f"must be between {least} and 3650, got {value}")
            config_dict[field] = value
        config_dict["usage_rates_file"] = env_vars.get("VOXSCRIBE_USAGE_RATES_FILE", "").strip()

        config_dict["max_upload_bytes"] = _parse_int(
            env_vars, "VOXSCRIBE_MAX_UPLOAD_BYTES", cls.max_upload_bytes
        )

        return cls(**config_dict)
