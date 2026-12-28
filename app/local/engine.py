"""Entry point for the voxscribe-engine."""

import argparse
import asyncio
import ipaddress
import json
import logging
import os
import sys
import time
from datetime import UTC, datetime

import uvicorn

from app.local.app import create_app
from app.local.config import Config
from app.local.db import redact_password
from app.local.log_redaction import install as redact_secrets_in_logs
from app.local.log_redaction import trace_lines
from app.local.migrations import run_migrations
from app.local.version import engine_version

_MONOTONIC_START = time.monotonic()

# Where the engine listens. Loopback only for now; a configurable address belongs to the hosted deployment work,
# and whatever sets it must go through bind_host() below.
BIND_HOST = "127.0.0.1"
SHUTDOWN_GRACE_S = 3        # for requests under way when the engine is told to stop


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False  # a name other than localhost could resolve anywhere: not loopback


def bind_host(*, auth_disabled: bool, requested: str | None = None) -> str:
    """The address to listen on. Refuses, by exiting non-zero, to serve with authentication off on an address
    other than loopback: --no-auth is for a development engine that only this machine can reach."""
    host = requested if requested is not None else BIND_HOST
    if auth_disabled and not _is_loopback(host):
        print(f"refusing to start: authentication is off (--no-auth) and the bind address {host} is not loopback",
              file=sys.stderr)
        print(json.dumps({"error": "startup", "detail": "authentication off on a non-loopback address"}),
              file=sys.stderr)
        sys.exit(2)
    return host


class _AppHandler(logging.StreamHandler):
    """Marker class so the already-installed guard can find this handler."""


# Maps logger names to short component labels shown in [brackets].
_COMPONENT_LABELS: dict[str, str] = {
    "app.local.app":           "engine",
    "app.local.wake":          "wake",
    "app.local.reply_chain":   "reply",
    "app.local.llm_adapter":   "llm",
    "app.local.tts_engine":    "tts",
    "app.local.audio_engine":  "audio",
    "app.local.gate":          "gate",
    "app.local.finalize":      "finalize",
    "app.local.store_meetings":"store",
    "app.local.end_of_turn":   "eot",
}


def _install_app_local_handler(log_level: str) -> None:
    """Install a unified log handler that matches the app-console format exactly.

    Format: 2026-10-17T05:33:44Z  INFO   [wake]  message

    Also silences uvicorn's INFO startup chatter (Waiting for application
    startup, Started server process …) since that's already captured by the
    engine-start Makefile target.
    Already-installed guard prevents double-add on uvicorn hot-reload.
    """
    logger = logging.getLogger("app.local")
    if any(isinstance(h, _AppHandler) for h in logger.handlers):
        return

    class _Fmt(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            ts        = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            level     = record.levelname[:4]          # INFO→INFO  WARNING→WARN
            component = _COMPONENT_LABELS.get(record.name, record.name.split(".")[-1])
            line = f"{ts}  {level}   [{component}]  {record.getMessage()}"
            return f"{line}\n{trace_lines(record.exc_info)}" if record.exc_info else line

    level = getattr(logging, log_level.upper(), logging.INFO)
    handler = _AppHandler()
    handler.setFormatter(_Fmt())
    handler.setLevel(level)
    logger.setLevel(level)
    logger.addHandler(handler)

    # Silence uvicorn startup INFO lines — engine URL is already shown by the
    # Makefile health check; these lines just add noise to the shared log tail.
    for uv_logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_log = logging.getLogger(uv_logger_name)
        uv_log.setLevel(logging.WARNING)


def build_parser() -> argparse.ArgumentParser:
    """Return the engine CLI parser (separate so tests can inspect the flags)."""
    parser = argparse.ArgumentParser(description="VoxScribe local engine")
    parser.add_argument("--port", type=int, default=0, help="Port to bind to (0 = pick free)")
    parser.add_argument("--data-dir", type=str, default=None, help="Data directory")
    parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help="PostgreSQL database URL",
    )
    parser.add_argument(
        "--providers",
        type=str,
        default=None,
        help="Provider mode (fake or local)",
    )
    parser.add_argument(
        "--no-auth",
        action="store_true",
        help="Disable authentication (dev only)",
    )
    parser.add_argument(
        "--wake",
        action="store_true",
        help="Start the always-on wake word listener (requires wakeword extras in voxscribe-core)",
    )
    parser.add_argument(
        "--debug-trigger",
        action="store_true",
        help="Enable POST /v1/wake/trigger, which starts a wake session without the wake word "
             "(development and automated room tests only; independent of --no-auth)",
    )
    return parser


async def main():
    """Main entry point."""
    args = build_parser().parse_args()

    # Load config from CLI > env > dotenv > defaults
    # This validates the config BEFORE we do anything else
    settings = _load_and_validate_config(args)

    # Decide where to listen before touching the database, so a refused start changes nothing.
    host = bind_host(auth_disabled=args.no_auth)

    # Run migrations
    try:
        print(f"Running migrations on {redact_password(settings.database_url)}...", file=sys.stderr)
        schema_version = await run_migrations(settings.database_url)
        print(f"Migrations complete. Schema version: {schema_version}", file=sys.stderr)
    except Exception as e:
        print(f"Migration failed: {e}", file=sys.stderr)
        print(json.dumps({"error": "database", "detail": str(e)}), file=sys.stderr)
        sys.exit(1)

    # Create app
    try:
        app = await create_app(
            settings=settings,
            auth_disabled=args.no_auth,
            wake=args.wake,
            debug_trigger=args.debug_trigger,
        )
    except Exception as e:
        print(f"Failed to create app: {e}", file=sys.stderr)
        print(json.dumps({"error": "startup", "detail": str(e)}), file=sys.stderr)
        sys.exit(1)

    # Create and configure uvicorn. The ready line is printed once the socket is
    # bound, so the port is the real one even with --port 0.
    uvicorn_config = uvicorn.Config(
        app,
        host=host,
        port=args.port,
        lifespan="on",
        access_log=False,
        log_level=settings.log_level.lower(),
        # Disable server-side WS keepalive pings so audio-streaming connections
        # are not killed by ping-timeout on long recordings (the browser responds
        # to pings automatically, but the Python websockets client does not always
        # respond in time when sending large audio frames).
        ws_ping_interval=None,
        ws_ping_timeout=None,
        # An app keeps its event stream open for as long as it runs. Without a limit the engine waits for it
        # for ever, and goes on working on the database beside the engine that was started in its place.
        timeout_graceful_shutdown=SHUTDOWN_GRACE_S,
    )
    # app.local.* handler: writes wake + session lines with monotonic offset so they are sortable
    # even when the wall clock jumps (NTP, sleep). Handler is added once here before the server starts.
    _install_app_local_handler(settings.log_level)

    # uvicorn sets up its loggers in Config; the live socket's address carries tokens, so redact them in log lines.
    redact_secrets_in_logs()

    class ReadyServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started and self.servers:
                port = self.servers[0].sockets[0].getsockname()[1]
                # stdout carries exactly this one line; everything else goes to stderr.
                print(json.dumps({"event": "ready", "port": port, "version": engine_version()}), flush=True)

    # uvicorn installs its own SIGINT and SIGTERM handlers and shuts down cleanly.
    await ReadyServer(uvicorn_config).serve()


def _load_and_validate_config(args) -> Config:
    """Load configuration with precedence: CLI > env > dotenv > defaults.

    Validates config BEFORE returning. Invalid values exit with code 2.
    """
    # Build an env dict with CLI overrides
    cli_overrides = {}
    if args.database_url:
        cli_overrides["VOXSCRIBE_DATABASE_URL"] = args.database_url
    if args.data_dir:
        cli_overrides["VOXSCRIBE_DATA_DIR"] = args.data_dir
    if args.providers:
        cli_overrides["VOXSCRIBE_PROVIDERS"] = args.providers

    # Temporarily set overrides in os.environ so Config.from_env() sees them
    saved_env = {}
    for key, value in cli_overrides.items():
        saved_env[key] = os.environ.get(key)
        os.environ[key] = value

    try:
        config = Config.from_env()
    finally:
        # Restore original environment
        for key, original_value in saved_env.items():
            if original_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = original_value

    return config


def run():
    """Entry point for the console script."""
    asyncio.run(main())


if __name__ == "__main__":
    run()
