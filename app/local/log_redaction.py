"""Keeps credentials out of log lines.

A browser cannot set headers on a WebSocket, so the live socket and the event stream carry a credential in their
address (a one-shot ticket, or with tenant isolation off the engine token), and the server's connection log line
prints that address. This filter rewrites `ticket=`, `token=` and `identity=` values (and similar query
parameters) to `[redacted]` before any handler sees them.
"""

import logging
import re
import traceback

_SECRET_PARAM = re.compile(r"\b((?:ticket|token|identity|access_token|id_token)=)[^&\s\"']+", re.IGNORECASE)


def redact(text: str) -> str:
    """The text with secret query parameter values replaced."""
    return _SECRET_PARAM.sub(r"\1[redacted]", text)


def trace_lines(exc_info) -> str:
    """An exception for the log: each exception's type and where it was raised, oldest first.

    Its message is left out and the reader is told so: a message can hold what a person said, a
    prompt or a value from a row, and none of those belong in a log."""
    exc = exc_info[1] if isinstance(exc_info, tuple) else exc_info
    blocks: list[str] = []
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        frames = [f"    {f.filename}:{f.lineno} in {f.name}"
                  for f in traceback.extract_tb(exc.__traceback__)]
        blocks.append("\n".join([*frames, f"    {type(exc).__name__} (message not logged)"]))
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return "\n    then:\n".join(reversed(blocks))


class RedactSecretsFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        cleaned = redact(message)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        return True


def install(*logger_names: str) -> None:
    """Attach the filter to the named loggers (records are filtered where they are created)."""
    for name in logger_names or ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, RedactSecretsFilter) for f in logger.filters):
            logger.addFilter(RedactSecretsFilter())
