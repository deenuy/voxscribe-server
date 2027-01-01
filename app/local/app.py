"""FastAPI application setup."""

import asyncio
import hmac
import logging
import os
import sys
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout
from starlette.exceptions import HTTPException as StarletteHTTPException
from voxscribe.profile.loader import load_profile
from voxscribe.profile.schema import ProfileValidationError

from app.local import tenancy, tickets
from app.local.errors import EngineError
from app.local.identity import AccessDenied, IdentityError, caller_for
from app.local.observability import langfuse
from app.local.observability.tracer import tracer
from app.local.pg_index import PostgresKnowledgeIndex
from app.local.providers import select_providers
from app.local.store import Store
from app.local.version import engine_version

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan context manager."""
    log.info("engine startup: initializing components")
    from app.local.heartbeat import service as heartbeat
    await heartbeat.start_beat(app)

    # Start AudioEngine (single mic + speaker stream) when wake is enabled.
    if getattr(app.state, "wake_enabled", False):
        try:
            import os as _os

            from app.local.audio_engine import AudioDeviceError, AudioEngine
            _settings = getattr(app.state, "settings", None)
            engine = AudioEngine(
                capture_device=_os.environ.get("VOXSCRIBE_CAPTURE_DEVICE") or None,
                playback_device=_os.environ.get("VOXSCRIBE_PLAYBACK_DEVICE") or None,
                echo_cancellation=getattr(_settings, "aec_enabled", True),
                noise_suppression=getattr(_settings, "noise_suppress_enabled", False),
                echo_guard=getattr(_settings, "voice_echo_guard", True),
            )
            try:
                await engine.start()
                log.info("audio-engine: started (capture+playback)")
            except AudioDeviceError as exc:
                # Kept: the voice host starts it when a device appears, and says so until then.
                log.warning("audio-engine: %s; the voice host looks again until there is one", exc)
            app.state.audio_engine = engine
        except Exception as exc:
            log.warning("audio-engine: could not start -- voice host will use direct stream: %s", exc)

        # Voice host: the ports-and-adapters runtime for the wake word and conversations.
        from app.local.voice.host import VoiceHost

        voice_host = VoiceHost.from_app(app)
        app.state.voice_host = voice_host

        # Capture watchdog: reopens the mic stream after a stall, digital silence, a device change or a wake.
        if getattr(app.state, "audio_engine", None) is not None:
            try:
                from app.local.voice.capture_watchdog import CaptureWatchdog

                watchdog = CaptureWatchdog(app.state.audio_engine,
                                           on_event=voice_host.on_capture_health)
                watchdog.start()
                app.state.capture_watchdog = watchdog
                log.info("capture-watchdog: started")
            except Exception as exc:
                log.warning("capture-watchdog: could not start: %s", exc)

        try:
            from app.local.reply_chain import warm_phrase_cache
            from app.local.voice.adapters.gate_policy import session_policy
            await warm_phrase_cache((session_policy(app).engine.pack.fallback_line,))
            log.info("reply-chain: phrase cache warmed")
        except Exception as exc:
            log.warning("reply-chain: phrase cache warm failed: %s", exc)

        log.info("voice-host: initializing detector=%s", voice_host.config.detector)
        voice_host.start()
        log.info("voice-host: task created, adapters load off the event loop")

    # Start ingestion worker if available
    if hasattr(app.state, "ingestion_worker"):
        await app.state.ingestion_worker.start()
        log.info("ingestion-worker: started")

    # The models the person chose in an earlier run keep their roles.
    try:
        from app.local.model_service import restore_selected_roles

        pool = app.state.store.pool
        if getattr(pool, "enforced", False):
            for key in await pool.provisioner.known_tenants():
                with tenancy.tenant_scope(key):
                    await restore_selected_roles(pool)
        else:
            await restore_selected_roles(pool)
    except Exception as exc:
        log.warning("model-roles: restore failed, defaults apply: %s", exc)

    # What was deleted stays deleted, also after an older backup was restored.
    from app.local import forget_conversation
    await forget_conversation.again(app)

    # A crash during finalisation leaves a meeting 'processing': finish it now.
    try:
        from app.local.finalize import recover_unfinished

        await recover_unfinished(app)
    except Exception as exc:
        log.warning("recovery: unfinished meetings could not be recovered: %s", exc)

    # Everyone whose data is here is served from the first pass on, and not from their first request.
    try:
        await heartbeat.open_everyone(app)
    except Exception as exc:
        log.error("heartbeat: nobody's data could be opened error=%s", type(exc).__name__)

    # Reminders and timers fire on time with or without a session open (PL46). With a voice
    # host the device says them; without one the tenant's app is still sent the event.
    try:
        from datetime import timedelta

        from app.local.chief_of_staff.schedule import BriefSchedule
        from app.local.turns.due import ClientLines
        from app.local.voice.due_scheduler import DEFAULT_MISSED_WINDOW, DueScheduler

        window = getattr(getattr(app.state, "settings", None), "reminder_missed_window_s",
                         int(DEFAULT_MISSED_WINDOW.total_seconds()))
        scheduler = DueScheduler(app, speaker=getattr(app.state, "voice_host", None),
                                 clients=ClientLines(app),
                                 missed_window=timedelta(seconds=window),
                                 also=BriefSchedule(app, missed_window=timedelta(seconds=window)))
        from app.local.occasions.look import LookAhead
        from app.local.occasions.tell import Teller
        from app.local.responsibilities import service as responsibilities
        from app.local.responsibilities.tell import WatchTeller
        app.state.also_due = [LookAhead.of(app), Teller(app)]       # what is ahead in the calendar (VOX-JDG)
        app.state.also_due += [responsibilities.Keeper(app), responsibilities.timing(app), WatchTeller(app)]    # VOX-WCH
        from app.local.ask.routines import service as routines
        app.state.also_due += [routines.Keeper(app), routines.timing(app)]      # VOX-GOL-005
        from app.local.ask.routines.prompt import Prompter
        app.state.also_due += [Prompter(app)]                                   # the spoken word about a result: nothing with its switch off
        from app.local.ask.work import lane as work
        app.state.also_due += [work.Keeper(app)]                                # VOX-WRK-002
        from app.local.checkins.schedule import Keeper as CheckinKeeper
        app.state.also_due += [CheckinKeeper(app)]                              # VOX-RPL-018: nothing with its switch off
        from app.local.phone.keeper import Keeper as PhoneKeeper
        app.state.also_due += [PhoneKeeper(app)]                                # last: what the others put down is there. Nothing without an address
        app.state.due_scheduler = scheduler
        scheduler.start()
        log.info("due-scheduler: started")
    except Exception as exc:
        log.warning("due-scheduler: could not start: %s", exc)

    for keeper in ("tracer", "usage", "langfuse"):
        if hasattr(app.state, keeper):
            getattr(app.state, keeper).start()

    # Background runs (VOX-AGT-009): what was under way when the engine stopped goes on.
    if hasattr(app.state.agent_runner, "start"):
        app.state.agent_runner.start()
        log.info("run-lane: started")

    # The reply model is ready before a voice client's first words. The voice host keeps it warm
    # itself, and the fake providers have no model to load.
    if not getattr(app.state, "wake_enabled", False) and app.state.settings.providers != "fake":
        from app.local.turns.client_sessions import client_sessions

        client_sessions(app).stay_warm()

    # A configured model that is not there makes the assistant silent, so it is said at the start.
    from app.local import runtime_status as rt
    if app.state.settings.providers != "fake":
        missing = rt.missing_models(app.state.settings, await rt.probe_runtime(app.state.settings.ollama_host))
        if missing is None:
            log.error("models: the local model server does not answer; nothing that needs a model will work")
        for role, tag in missing or ():
            log.error("models: %s, the model for %s, is not installed. Install it with: ollama pull %s", tag, role, tag)

    # What a session of a project leaves in the project's memory, and what one outside leaves to ask the person about.
    from app.local.projects import conversation_notes, noticing
    from app.local.projects.learning import Learner
    app.state.project_learner = Learner(app, (noticing.round_for_tenant, conversation_notes.round_for_tenant))

    # One memory behind voice and writing: the profile held ready, and the work that memory owes. Nothing with its switch off.
    from app.local import memory_service
    memory_service.start(app)

    # What the person follows, fetched before they ask. Nothing with its switch off.
    from app.local.feeds import service as feeds
    feeds.start(app)

    # The AI staff on one board, and Vox who looks after it. Nothing with its switch off.
    from app.local.staff import chief
    await chief.start(app)

    # The agent for founding roles: its place among the agents, and the word to its worker that somebody is talking. Nothing with its switch off.
    from app.local.ask import scout
    await scout.start(app)

    # Memory upkeep, retention, learning and what else comes round, on rows that a restart does not reset.
    heartbeat.start_jobs(app)

    log.info("engine startup: ready")
    yield

    # Shutdown
    if getattr(app.state, "periodic", None) is not None:
        await app.state.periodic.stop()
    await scout.stop(app)
    chief.stop(app)
    await feeds.stop(app)
    await memory_service.stop(app)
    await app.state.project_learner.stop()
    memory_tasks = [*getattr(app.state, "memory_tasks", ())]
    for task in memory_tasks:
        task.cancel()
    await asyncio.gather(*memory_tasks, return_exceptions=True)
    log.info("engine shutdown: stopping components")
    from app.local import speed_test
    await speed_test.stop(app)
    if getattr(app.state, "due_scheduler", None) is not None:
        await app.state.due_scheduler.stop()
    if hasattr(app.state.agent_runner, "stop"):
        await app.state.agent_runner.stop()
    if getattr(app.state, "client_sessions", None) is not None:
        await app.state.client_sessions.stop()
    if getattr(app.state, "voice_host", None) is not None:
        log.info("voice-host: stopping")
        await app.state.voice_host.stop()
        log.info("voice-host: stopped")
    from app.local.ask.live import Answers
    from app.local.ask.work.lane import Lane
    await Lane.of(app).close()
    await Answers.of(app).close()
    from app.local.connectors import executor as connectors
    await connectors.close(app)
    if hasattr(app.state, "ingestion_worker"):
        await app.state.ingestion_worker.stop()
        log.info("ingestion-worker: stopped")
    if hasattr(app.state, "capture_watchdog"):
        await app.state.capture_watchdog.stop()
    if hasattr(app.state, "audio_engine"):
        await app.state.audio_engine.stop()
        log.info("audio-engine: stopped")
    for keeper in ("langfuse", "tracer", "usage"):          # last: what stopped above may have said something
        if hasattr(app.state, keeper):
            await getattr(app.state, keeper).stop()
    from app.local.egress import gate
    if (kept := gate.book()) is not None:
        await kept.settle()
    if hasattr(app.state, "store"):
        await app.state.beat.stopped()
        await app.state.store.close()
    log.info("engine shutdown: complete")


def _agent_runner(app: FastAPI, settings):
    """What executes background runs, in the personal product only (VOX-AGT-001 item 5)."""
    from app.local.agents.budgets import ENV_PREFIX, Limits
    from app.local.agents.lane import make_runner
    from app.local.agents.port import NoRunner
    from app.local.tools.network import RESTRICTED_MODES
    from app.local.voice.adapters.gate_policy import resolve_mode

    # The mode alone: the policy itself is loaded, and kept, when the gate first needs it.
    mode = resolve_mode(app.state.profile, settings)
    if settings.run_limits and mode in RESTRICTED_MODES:
        raise RuntimeError(f"run_limits ({ENV_PREFIX}...): background runs do not exist in {mode}; remove the setting")
    if mode != "personal" or settings.providers == "fake":      # pretend models do no work
        return NoRunner()
    return make_runner(app, Limits.from_settings(settings.run_limits))


async def create_app(
    settings,
    auth_disabled: bool = False,
    schema: str | None = None,
    wake: bool = False,
    debug_trigger: bool = False,
) -> FastAPI:
    """Create and configure the FastAPI application.

    Args:
        settings: Configuration object
        auth_disabled: If True, skip authentication
        schema: Optional database schema name for test isolation
        wake: If True, start the always-on wake word listener
        debug_trigger: If True, enable POST /v1/wake/trigger (development only)
    """
    from app.local.config import Config

    if not isinstance(settings, Config):
        raise RuntimeError("settings must be a Config object")

    # Load and validate the product profile.  VOXSCRIBE_PROFILE is an optional
    # path to a YAML file; if unset the default personal-mode profile is used.
    profile_path = os.environ.get("VOXSCRIBE_PROFILE") or None
    try:
        profile = load_profile(profile_path)
    except ProfileValidationError as exc:
        log.error("startup aborted: invalid profile -- %s", exc)
        sys.exit(1)

    log.info("profile: mode=%s delegate=%s", profile.mode, profile.reply.delegate)

    # Create data directory.
    # The durable per-user default follows XDG_DATA_HOME on Linux/macOS:
    # ~/.local/share/voxscribe.  We never default to a temporary directory because
    # recordings and downloaded models placed there would vanish on reboot.
    if settings.data_dir:
        data_dir = Path(settings.data_dir)
    else:
        data_dir = Path.home() / ".local" / "share" / "voxscribe"
        # Warn once if data exists under the old /tmp default so the owner knows
        # where to look and can move the files manually.
        old_tmp = Path("/tmp/voxscribe")
        if old_tmp.exists() and any(old_tmp.iterdir()):
            log.warning(
                "data directory: found data at the old temporary path %s but the new default "
                "is %s -- to keep your data, move the directory manually with: "
                "mv %s %s",
                old_tmp, data_dir, old_tmp, data_dir,
            )
    data_dir.mkdir(parents=True, exist_ok=True)

    # Connect to database
    try:
        store = await Store.create(settings.database_url, schema=schema, enforced=settings.tenancy_enforced)
    except Exception as e:
        raise RuntimeError(f"Failed to connect to database: {e}") from e

    from app.local import llm_adapter
    llm_adapter.configure(settings.ollama_host)

    # Initialize providers. Every model among them is metered (docs/usage.md).
    from app.local.usage import meter, rates
    providers = meter.metered(select_providers(settings.providers, settings))

    # Create knowledge index
    knowledge_index = PostgresKnowledgeIndex(store.pool)

    # Create ingestion worker
    try:
        from app.local.ingest_jobs import IngestionWorker
        ingestion_worker = IngestionWorker(
            store.pool,
            settings.database_url,
            providers["embedding_provider"],
            num_workers=2,
            data_dir=data_dir,
        )
    except Exception as e:
        print(f"Failed to initialize ingestion worker: {e}", file=sys.stderr, flush=True)
        ingestion_worker = None

    # Create FastAPI app
    app = FastAPI(
        title="VoxScribe Engine",
        version=engine_version(),
        lifespan=lifespan,
    )

    # Store objects in app state
    app.state.store = store
    app.state.data_dir = data_dir
    app.state.providers = providers
    app.state.knowledge_index = knowledge_index
    app.state.ingestion_worker = ingestion_worker
    app.state.auth_disabled = auth_disabled
    app.state.auth_token = os.environ.get("VOXSCRIBE_TOKEN", str(uuid.uuid4()))
    app.state.settings = settings
    from app.local import events as _events
    _events.configure(replay_buffer=settings.events_replay_buffer, max_streams=settings.events_max_streams)
    app.state.started_at = time.time()
    app.state.wake_enabled = wake
    app.state.debug_trigger = debug_trigger
    app.state.profile = profile
    # PL43: the tool registry, validated here: a tool record with a missing or bad field stops
    # the engine before it serves anything, naming the field.
    from app.local.tools.registry import default_registry
    app.state.tool_registry = default_registry()
    # The agents' role records, the same way (VOX-AGT-002).
    from app.local.agents.roles import load_roles
    app.state.agent_roles = load_roles()
    app.state.agent_runner = _agent_runner(app, settings)
    # Traces, in personal and IdeaScribe only (VOX-OBS-001). Without a tracer nothing is kept.
    from app.local.tools.network import RESTRICTED_MODES
    from app.local.voice.adapters.gate_policy import resolve_mode
    if resolve_mode(profile, settings) not in RESTRICTED_MODES:     # the mode alone, as in _agent_runner
        from app.local.observability.tracer import Tracer
        app.state.tracer = app.state.run_tracer = Tracer(app)
        langfuse.make(app)
        # What the models were used for, where traces are kept too. A rate that cannot be read stops the start.
        from app.local.usage.ledger import Ledger
        try:
            app.state.usage = Ledger(app, rates.read(settings.usage_rates_file))
        except rates.BadRates as exc:
            raise RuntimeError(f"VOXSCRIBE_USAGE_RATES_FILE: {exc}") from None
    meter.use(getattr(app.state, "usage", None))
    # What leaves this machine is written down first. Not in senior care and classroom, which are allowed no network.
    from app.local.egress import gate
    gate.use(app if settings.egress_log and resolve_mode(profile, settings) not in RESTRICTED_MODES else None)
    # What a run's model calls may be given of the shared memory (VOX-AGT-013).
    from app.local.memory_store.service import read_for_role
    app.state.run_memory = read_for_role

    # Build the runtime-mutable assistant profile store.
    # Defaults come from the loaded product profile (not from a bare Profile()).
    try:
        from app.local.voice.profile_store import AssistantProfileStore
        app.state.profile_store = AssistantProfileStore(profile)
        log.info("profile-store: initialised from loaded profile mode=%s", getattr(profile, "mode", "?"))
    except Exception as exc:
        log.warning("profile-store: could not initialise: %s", exc)


    # Tenant isolation: with an identity service configured, every request names a person and each person's data is
    # kept in a schema of their own. Without one, nothing changes (one person at a time).
    app.state.identity = None
    if settings.tenancy_enforced:
        from app.local.identity import IdentityVerifier

        app.state.identity = IdentityVerifier(
            issuer=settings.identity_issuer,
            audience=settings.identity_audience,
            jwks_url=settings.identity_jwks_url,
            jwks_file=settings.identity_jwks_file or None,
        )

    # Where the key that encrypts connector secrets is kept (VOX-TLS-023). Nothing is read from it here.
    from app.local.connector_secrets_keychain import MacKeychain
    app.state.secret_keys = MacKeychain(settings.keychain_path)

    # One-shot tickets for the live socket and the event stream (tickets.py), so no long-lived credential has to
    # travel in an address.
    app.state.tickets = tickets.TicketBook(settings.ticket_ttl_s)

    # Auth middleware
    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        path = request.url.path
        if path in ("/health", "/v1/health", "/v1/ready"):
            return await call_next(request)
        enforced = app.state.identity is not None

        # A ticket stands in for both the engine token and the identity token, once, on the route it names.
        ticket = request.query_params.get("ticket") if tickets.ticketable(path) else None
        if ticket is not None:
            grant = app.state.tickets.redeem(ticket, path)
            if grant is None or (enforced and grant.tenant is None):
                return JSONResponse(status_code=401, content={
                    "error": "ticket_invalid", "detail": "the ticket is not valid, was already used, or has expired"})
            request.state.identity = grant.identity
            if not enforced:
                return await call_next(request)
            request.state.tenant = grant.tenant
            with tenancy.tenant_scope(grant.tenant):
                return await call_next(request)

        if not app.state.auth_disabled:
            # Check Authorization header
            auth_header = request.headers.get("Authorization", "")
            token = None
            if auth_header.startswith("Bearer "):
                token = auth_header[7:]
            elif not enforced and tickets.ticketable(path):
                # Kept for the desktop app until its client asks for tickets: the engine token in the address of
                # the event stream, only with tenant isolation off. With isolation on, a ticket or headers only.
                token = request.query_params.get("token")

            if not token:
                return JSONResponse(
                    status_code=401,
                    content={"error": "unauthorized", "detail": "token required"},
                )

            # Check token (constant time comparison)
            if not _constant_time_compare(token, app.state.auth_token):
                return JSONResponse(
                    status_code=401,
                    content={"error": "unauthorized", "detail": "invalid token"},
                )

            request.state.token = token

        if request.headers.get(tenancy.TRIAL_HEADER):
            if enforced or not path.startswith(tenancy.TRIAL_PATHS):
                return JSONResponse(status_code=400, content={"error": "no_trial", "detail": "this cannot be tried apart from the person's data"})
            app.state.store.pool.trial_open = True
            request.state.tenant = tenancy.TRIAL
            with tenancy.tenant_scope(tenancy.TRIAL):
                return await call_next(request)

        if not enforced:
            return await call_next(request)  # tenant isolation is off: one shared scope

        # Tenant isolation is on. Facts about the machine (health, the AI runtime's state) touch no one's data;
        # everything else needs a verified person, and runs inside that person's scope. The identity token comes
        # from its header only: never from the address.
        if path == "/v1/health" or path.startswith("/v1/engine/"):
            with tenancy.system_scope():
                return await call_next(request)
        identity_token = request.headers.get("X-Identity-Token")
        try:
            identity = await caller_for(app, identity_token)
        except IdentityError as exc:
            code = "identity_required" if not identity_token else "identity_invalid"
            return JSONResponse(status_code=401, content={"error": code, "detail": exc.detail})
        except AccessDenied as exc:
            return JSONResponse(status_code=exc.status, content={"error": exc.code, "detail": exc.detail})
        scope = tenancy.tenant_key(identity.subject)
        request.state.identity = identity
        request.state.tenant = scope
        with tenancy.tenant_scope(scope):
            return await call_next(request)

    # With tenant isolation on, a browser page from an origin outside the configured list is refused outright,
    # on every route and on the live socket (CORS alone only hides answers from the page; it does not stop the
    # request, and it does not apply to WebSockets at all). Requests with no Origin (not a browser page) pass.
    allowed_origins = settings.allowed_origins.split(",") if settings.allowed_origins else []
    allowed_origins = [o.strip() for o in allowed_origins if o.strip()]
    app.add_middleware(OriginGuard, allowed=allowed_origins, enabled=lambda: app.state.identity is not None)

    # Request body size limit for upload and import routes.
    # Refused before the body is read into memory when Content-Length exceeds the limit.
    max_upload = settings.max_upload_bytes
    if max_upload > 0:
        _UPLOAD_PATHS = frozenset({"/v1/meetings/import", "/v1/sources"})      # /v1/sources/upload counts what arrives itself

        @app.middleware("http")
        async def size_limit_middleware(request: Request, call_next):
            path = request.url.path
            if path in _UPLOAD_PATHS or path.endswith("/notes"):
                cl = request.headers.get("content-length")
                if cl is not None:
                    try:
                        size = int(cl)
                    except ValueError:
                        size = 0
                    if size > max_upload:
                        return JSONResponse(
                            status_code=413,
                            content={
                                "error": "payload_too_large",
                                "detail": f"request body exceeds the {max_upload}-byte limit",
                            },
                        )
            return await call_next(request)

    # CORS is added after the auth middleware so it is the OUTERMOST layer: preflight requests
    # (which cannot carry a token) and 401 responses must still get CORS headers, or a browser
    # reports every auth failure as an opaque network error. With tenant isolation on, only the
    # configured origins are allowed (none when none are configured); with it off, the configured
    # list or any origin, as before.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins if settings.tenancy_enforced else (allowed_origins or ["*"]),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Exception handlers
    @app.exception_handler(EngineError)
    async def engine_error_handler(request: Request, exc: EngineError):
        return JSONResponse(
            status_code=exc.status,
            content={"error": exc.code, "detail": exc.detail, **exc.extra},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        # Same {error, detail} shape as every other failure, instead of FastAPI's default.
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
        return JSONResponse(
            status_code=400,
            content={"error": "invalid_request", "detail": f"{where}: {first.get('msg', 'invalid value')}".strip(": ")},
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        # Unknown addresses and wrong methods get the same {error, detail} shape as every other failure.
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        detail = {404: "no such address", 405: "this method is not allowed here"}.get(exc.status_code, str(exc.detail))
        return JSONResponse(status_code=exc.status_code, content={"error": code, "detail": detail}, headers=getattr(exc, "headers", None))

    @app.exception_handler(psycopg.errors.DataError)
    async def bad_value_handler(request: Request, exc: psycopg.errors.DataError):
        # A value PostgreSQL cannot store (a NUL byte, a number out of range) is the caller's mistake, not ours.
        return JSONResponse(status_code=400, content={"error": "invalid_request", "detail": "a value in the request is not acceptable"})

    @app.exception_handler(psycopg.errors.IntegrityError)
    async def integrity_handler(request: Request, exc: psycopg.errors.IntegrityError):
        # A constraint said no. Unique and foreign-key violations are conflicts with what is stored (it already
        # exists, it does not exist, or something still depends on it); anything else is a bad value.
        if isinstance(exc, (psycopg.errors.UniqueViolation, psycopg.errors.ForeignKeyViolation)):
            detail = "this already exists" if isinstance(exc, psycopg.errors.UniqueViolation) else "it refers to something that does not exist, or something still depends on it"
            return JSONResponse(status_code=409, content={"error": "conflict", "detail": detail})
        return JSONResponse(status_code=400, content={"error": "invalid_request", "detail": "a value in the request is not acceptable"})

    @app.exception_handler(psycopg.OperationalError)
    @app.exception_handler(PoolTimeout)
    async def database_down_handler(request: Request, exc: Exception):
        print(f"Database unavailable: {exc}", file=sys.stderr, flush=True)
        return JSONResponse(status_code=503, content={"error": "database_unavailable", "detail": "the database is not reachable, try again shortly"}, headers={"Retry-After": "5"})

    @app.exception_handler(Exception)
    async def general_exception_handler(request: Request, exc: Exception):
        print(f"Unhandled exception: {exc}", file=sys.stderr, flush=True)
        return JSONResponse(
            status_code=500,
            content={"error": "internal_error", "detail": "An unexpected error occurred"},
        )

    # Health endpoint
    @app.get("/v1/health")
    async def health():
        settings = app.state.settings

        # Database health. This route is public and carries no person, so with tenant isolation on there is no
        # tenant in scope: the check reads only the platform's own schema version, which is system work.
        try:
            if tenancy.current_tenant() is None:
                with tenancy.system_scope():
                    db_ok, schema_version, _ = await store.health_check()
            else:
                db_ok, schema_version, _ = await store.health_check()
            db_full_name = "postgresql"  # the kind of database, never its name: a name such as a dev database must not reach a screen
        except Exception as exc:
            print(f"health: database check failed: {exc}", file=sys.stderr, flush=True)
            db_ok = False
            db_full_name = "postgresql"
            schema_version = 0

        # ASR health
        asr_ok = False
        asr_name = "unavailable"
        if settings.providers == "fake":
            asr_ok = True
            asr_name = "fake:deterministic"
        else:
            # Check if faster-whisper can be imported
            try:
                import faster_whisper  # noqa: F401
                asr_ok = True
                asr_name = f"faster-whisper:{settings.asr_model}"
            except ImportError:
                pass

        # The local models, by role, in one question to their server. `reply` answers a person who talks to
        # the assistant; `reason` says why one is not ok: runtime_down or not_installed.
        from app.local import runtime_status as rt
        probe = None if settings.providers == "fake" else await rt.probe_runtime(settings.ollama_host)
        missing = rt.missing_models(settings, probe)

        def model_health(role: str, tag: str) -> dict:
            if settings.providers == "fake":
                return {"ok": True, "name": "fake:deterministic"}
            reason = "runtime_down" if missing is None else "not_installed" if (role, tag) in missing else None
            return {"ok": reason is None, "name": f"ollama:{tag}", **({"reason": reason} if reason else {})}

        models = {role: model_health(role, tag) for role, tag in rt.configured_models(settings)}

        # SearXNG health
        from app.local.tools.web_search import is_reachable as searxng_reachable
        try:
            searxng_ok = await searxng_reachable()
        except Exception:
            searxng_ok = False
        searxng_status = "reachable" if searxng_ok else "down"

        # Voice health: the voice asked for, the one speaking, and why they differ. Reported
        # beside the others; it does not change the top-level status.
        if settings.providers == "fake":
            tts_health = {"ok": True, "name": "fake:deterministic",
                          "requested": settings.voice_provider, "reason": ""}
        else:
            from app.local.voice import voice_provider
            tts_health = voice_provider.health(settings)

        needed = all(models[role]["ok"] for role in ("reply", "main", "embedding"))
        beat = getattr(app.state, "beat", None)         # none in an app that was made and not started
        status = "ok" if (db_ok and asr_ok and needed and (beat is None or beat.ok)) else "degraded"

        from app.local.connectors import executor as connectors
        from app.local.live_support import speech_activity_capability
        from app.local.usage.ledger import ledger

        result = {
            "status": status,
            "heartbeat": beat.state() if beat is not None else None,
            "version": engine_version(),
            "profile": getattr(getattr(app.state, "profile", None), "mode", "unknown"),
            # The list is what clients test with `includes`; the detail of a capability sits beside it under its own
            # name (the app reads `capabilities` as a list, so it cannot become an object).
            "capabilities": [
                "transcribe",
                "enhance",
                "summary",
                "knowledge",
                "chat",
                "assist",
                "models",
                "stats",
                "calendar",
                "google",
                "ideas",
                "speech_activity",
            ],
            "speech_activity": speech_activity_capability(settings),
            "offline": True,
            "database": {
                "ok": db_ok,
                "name": db_full_name,
                "schemaVersion": int(schema_version) if schema_version else 0,
            },
            "providers": {
                "asr": {
                    "ok": asr_ok,
                    "name": asr_name,
                },
                "reply": models["reply"],
                "llm": models["main"],
                "liveLlm": models["live-assist"],
                "embedding": models["embedding"],
                "tts": tts_health,
            },
            "searxng": searxng_status,
            "connectors": connectors.snapshot(app),
            "traces": {"state": tracer(app).state, "dropped": tracer(app).dropped},
            "usage": {"state": ledger(app).state, "dropped": ledger(app).dropped},
        }
        return result

    # Auto-discover and register routers from app/local/routers/
    import importlib
    import pkgutil

    from app.local import routers

    routers_module_path = routers.__path__
    for _importer, modname, _ispkg in pkgutil.iter_modules(routers_module_path):
        if modname.startswith("_"):
            continue
        full_module_name = f"app.local.routers.{modname}"
        try:
            module = importlib.import_module(full_module_name)
            if hasattr(module, "router"):
                app.include_router(module.router)
        except (ImportError, AttributeError) as exc:
            # A router that cannot load must stop the engine from starting. Skipping it would leave every one of
            # its addresses answering 404 while health still says ok.
            raise RuntimeError(f"router {full_module_name} failed to load: {exc}") from exc

    return app


class OriginGuard:
    """Refuses a request or a socket whose Origin header is not in the allowed list, while enabled() is true."""

    def __init__(self, app, *, allowed: list[str], enabled):
        self.app = app
        self.allowed = frozenset(allowed)
        self.enabled = enabled

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and self.enabled():
            origin = next((v.decode("latin-1") for k, v in scope.get("headers", ()) if k == b"origin"), None)
            if origin is not None and origin not in self.allowed:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008, "reason": "origin_not_allowed"})
                    return
                response = JSONResponse(status_code=403, content={
                    "error": "origin_not_allowed", "detail": "this origin may not call the engine"})
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _constant_time_compare(a: str, b: str) -> bool:
    """Constant-time string comparison to prevent timing attacks."""
    return hmac.compare_digest(a.encode(), b.encode())
