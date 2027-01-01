"""`voxscribe-voice-client`: the voice client as a process.

The engine's address and token come from the environment (VOXSCRIBE_ENGINE_URL and
VOXSCRIBE_ENGINE_TOKEN), never as an argument, which every program on the machine could read. The
voice settings are the engine's own (VOXSCRIBE_CARAMEL_VOICE, VOXSCRIBE_END_OF_TURN_PAUSE_S, ...).

The app talks to it over the pipes it started it with, one JSON object a line. No port is opened.

  stdin    {"id": 1, "cmd": "arm"}, and disarm, start, stop, mute {"muted"}, state,
           power {"event"}, identity {"token"}, may_speak, dictate_start {"ref"}, dictate_stop,
           dictate_cancel, quit
  stdout   {"event": "state", ...}, {"event": "wake.transcript", ...}, {"event": "wake.reply", ...}
           and {"event": "answer", "id": 1, "result": {...}} or {..., "error": "<code>"}
  stderr   the log: states, counts and times. Never words, the address or the token

No microphone is left open behind the app (VOX-WAK-013): the client ends when stdin closes and when
the process that started it is gone, whichever is first, and `Ending` makes sure of it even when
something in here hangs. It starts with the microphone closed and opens it when it is told to arm.
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import logging
import os
import signal
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from app.local.log_redaction import trace_lines

log = logging.getLogger("app.local.voice_client")

EXIT_SETTINGS = 2
EXIT_ALREADY_RUNNING = 3
# The microphone is closed within two seconds of the app's end (VOX-WAK-013): the time to notice and
# the time to stop in order, together.
STOP_LIMIT_S = 1.4
PARENT_POLL_S = 0.4
# How long a pause ends a turn when nothing sets it. The product profile's own pause is six
# seconds, made for a companion that never cuts anyone off; in a conversation with an assistant
# nobody waits that long, they ask again (end_of_turn.PATIENT_PAUSE_S).
CONVERSATION_PAUSE_S = 0.9
_MAX_LINE = 1 << 20


class _LogFormat(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
        line = f"{at}Z  {record.levelname[:4]}  [{record.name.rsplit('.', 1)[-1]}]  " \
               f"{record.getMessage()}"
        return f"{line}\n{trace_lines(record.exc_info)}" if record.exc_info else line


def install_log(level: str = "info") -> None:
    """Everything goes to stderr through one format. Libraries are heard from a warning up:
    httpx writes each request's address at info."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_LogFormat())
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    logging.getLogger("app.local").setLevel(level.upper())


def take_stdout() -> int:
    """The pipe to the app, for this protocol alone. Anything a library prints goes to stderr."""
    pipe = os.dup(1)
    os.dup2(2, 1)
    return pipe


def only_one(path: Path | None = None):
    """Hold the lock that says a voice client runs on this Mac, or None when another holds it.
    Two would answer the same person at once."""
    path = path or Path.home() / ".voxscribe" / "voice-client.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    held = path.open("w")
    try:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        held.close()
        return None
    return held


class Ending:
    """The end of this process, for certain. Once it is asked for, or the app that started this
    process is gone, `on_end` asks for an orderly stop and STOP_LIMIT_S later the process is over,
    whatever it is doing.

    It is a thread of its own because the event loop cannot be trusted with this: a call into the
    audio system that never returns blocks the loop, and with it every timeout that lives there. That
    left a microphone open after the app had quit. It logs nothing and takes no lock."""

    def __init__(self) -> None:
        self._asked = threading.Event()

    def ask(self) -> None:
        self._asked.set()

    def watch(self, on_end) -> None:
        parent = os.getppid()

        def run() -> None:
            while not self._asked.wait(PARENT_POLL_S):
                if os.getppid() != parent:
                    break
            with contextlib.suppress(RuntimeError):      # the loop has ended already
                on_end()
            time.sleep(STOP_LIMIT_S)
            os._exit(0)

        threading.Thread(target=run, name="ending", daemon=True).start()


def read_lines(fd: int, on_line, on_end) -> threading.Thread:
    """Call `on_line(bytes)` for each line from `fd`, then `on_end()`. A thread of its own, with
    its own buffer: a blocked read of sys.stdin would hold a lock the interpreter needs to exit."""
    def run() -> None:
        held = b""
        while True:
            try:
                got = os.read(fd, 65536)
            except OSError:
                got = b""
            if not got:
                break
            *lines, held = (held + got).split(b"\n")
            for line in lines:
                on_line(line)
            if len(held) > _MAX_LINE:
                break
        on_end()

    thread = threading.Thread(target=run, name="app-commands", daemon=True)
    thread.start()
    return thread


class AppPipe:
    """The app's side of the process: messages out, commands in."""

    def __init__(self, fd: int) -> None:
        self._fd = fd

    def send(self, message: dict) -> None:
        data = json.dumps(message, ensure_ascii=False).encode() + b"\n"
        try:
            while data:
                data = data[os.write(self._fd, data):]
        except OSError:
            pass                    # the app is gone; the end of stdin stops the client

    async def answer(self, client, line: bytes) -> None:
        from app.local.voice_client.client import CommandRefused

        try:
            asked = json.loads(line)
            name, ref = asked["cmd"], asked.get("id")
        except (ValueError, KeyError, TypeError, AttributeError):
            log.warning("app: a line that is not a command")
            return
        try:
            reply = {"result": await client.command(str(name), asked)}
        except CommandRefused as exc:
            reply = {"error": exc.code}
        except Exception:
            log.exception("app: the command %s failed", str(name)[:20])
            reply = {"error": "failed"}
        self.send({"event": "answer", "id": ref} | reply)


def voice_settings(env=os.environ):
    """(settings, voice configuration) for this machine: the engine's own names and defaults,
    except that the voice is always Caramel and the pace is a conversation's."""
    from dataclasses import replace

    from voxscribe.profile.loader import load_profile

    from app.local.config import Config
    from app.local.voice.host import VoiceConfig
    from app.local.voice_client.ports import default_voices_dir

    settings = Config.from_env()
    settings = replace(
        settings, voice_provider="caramel",
        caramel_voices_dir=settings.caramel_voices_dir or default_voices_dir(),
        end_of_turn_pause_s=settings.end_of_turn_pause_s or CONVERSATION_PAUSE_S)
    profile = load_profile(env.get("VOXSCRIBE_PROFILE") or None)
    config = VoiceConfig.from_profile(profile, settings=settings)
    # The person's own assistant has no limit of turns: a talk ends by their word or by silence (turns/client_sessions.py).
    return settings, replace(config, max_turns=0) if profile.mode == "personal" else config


def sound_device() -> str | None:
    """The microphone that macOS has chosen, as the sound library saw it last. Its name stays in this process: a digest of it is kept."""
    try:
        import sounddevice

        return sounddevice.query_devices(kind="input")["name"]
    except Exception:  # noqa: BLE001 - no sound library, or no microphone
        return None


async def serve(address, pipe: AppPipe, *, commands_fd: int = 0) -> None:
    from app.local.health.watch import MACBOOK, Watch
    from app.local.voice.capture_watchdog import CaptureWatchdog
    from app.local.voice_client.around import this_machine
    from app.local.voice_client.client import VoiceClient
    from app.local.voice_client.link import EngineLink, end_task
    from app.local.voice_client.ports import build_ports

    settings, config = voice_settings()
    link = EngineLink(address)
    alone = None
    if settings.answer_alone:
        from voxscribe.profile.loader import load_profile

        from app.local.voice_client.alone import Alone

        alone = Alone(settings, load_profile(os.environ.get("VOXSCRIBE_PROFILE") or None))
    client = VoiceClient(link, pipe.send, config=config, build=lambda: build_ports(settings, link, alone), around=this_machine(),
                         watchdog=lambda ports, heard: CaptureWatchdog(ports.audio_in.engine,
                                                                       on_event=heard))
    loop = asyncio.get_running_loop()
    ended = asyncio.Event()
    commands: asyncio.Queue[bytes] = asyncio.Queue()
    ending = Ending()
    ending.watch(lambda: loop.call_soon_threadsafe(ended.set))
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, ending.ask)
    read_lines(commands_fd, lambda line: loop.call_soon_threadsafe(commands.put_nowait, line), ending.ask)

    async def obey() -> None:
        while True:                 # one at a time, in the order they were sent
            line = await commands.get()
            if line.strip():
                await pipe.answer(client, line)

    def meanwhile() -> dict:
        """The conversation that is open, for the lines about this computer."""
        ports = client.host.ports if client.host is not None else None
        talk = getattr(ports.delegate, "conversation", None) if ports is not None else None
        return {"audio_name": sound_device()} | ({"conversation_id": talk, "mode": "voice"} if talk else {})

    health = Watch(MACBOOK, Path.home() / ".voxscribe", link.health, beside=meanwhile, peer=link.peer)
    work = [asyncio.create_task(health.run(), name="client-health"),
            asyncio.create_task(client.start(), name="client-start"),
            asyncio.create_task(obey(), name="client-commands")]
    await ended.wait()
    log.info("client: stopping")
    for task in work:               # `ending` ends the process if any of this takes too long
        await end_task(task)
    await client.stop()


def run() -> None:
    from app.local.voice_client.link import TOKEN_ENV, EngineSettingsError, read_address

    pipe = AppPipe(take_stdout())
    install_log(os.environ.get("VOXSCRIBE_LOG_LEVEL", "").strip() or "info")
    try:
        address = read_address(os.environ)
    except EngineSettingsError as exc:
        log.error("client: %s", exc)
        pipe.send({"event": "exit", "reason": "settings"})
        sys.exit(EXIT_SETTINGS)
    os.environ.pop(TOKEN_ENV, None)         # nothing this process starts needs it
    lock = only_one()
    if lock is None:
        log.error("client: another voice client is running on this Mac")
        pipe.send({"event": "exit", "reason": "already_running"})
        sys.exit(EXIT_ALREADY_RUNNING)
    # The recognizers are used as they are installed: no look at a model hub, no download.
    os.environ.setdefault("HF_HUB_OFFLINE", "1")

    async def main() -> None:
        code = 0
        try:
            await serve(address, pipe)
        except Exception:
            log.exception("client: ended by a failure")
            code = 1
        logging.shutdown()
        os._exit(code)              # a model still loading must not keep a closed client alive

    asyncio.run(main())


if __name__ == "__main__":
    run()
