"""The key that encrypts connector secrets, kept in the macOS login keychain (VOX-TLS-023).

The key is made here, stored in the keychain and read from it for each use. It is never written to the database,
a file, the environment, a log or a process's arguments (those are visible to every process on the machine), so it
is handed to the `security` tool on standard input.

Three answers matter and are kept apart, because mixing them up loses secrets: the key is there; there is no key yet;
the keychain cannot be reached (locked, or no desktop session). Only the second may ever lead to a new key.
"""

from __future__ import annotations

import base64
import binascii
import logging
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)

_TOOL = "/usr/bin/security"
_SERVICE = "com.voxscribe.engine"
_ACCOUNT = "connector-secrets-key"
_NOT_FOUND = 44          # errSecItemNotFound, as the tool's exit status. A missing keychain FILE gives the same.
_TIMEOUT_S = 5.0         # a locked keychain may wait on a prompt nobody is there to answer
_KEY_BYTES = 32


class KeychainUnavailable(Exception):
    """The keychain cannot be reached, so nothing can be said about the key. `reason` is a fixed code."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class KeyStore(Protocol):
    def load(self) -> bytes | None:
        """The key, or None when the keychain is reachable and holds none. Raises KeychainUnavailable."""

    def load_or_create(self) -> bytes:
        """The key, made and stored first when there is none. Raises KeychainUnavailable."""


class MacKeychain:
    """The login keychain, or the keychain file at `path` (tests, and an engine that must not touch the login one)."""

    def __init__(self, path: str = ""):
        self._path = path

    def _file(self) -> str:
        return self._path or str(Path.home() / "Library" / "Keychains" / "login.keychain-db")

    def _run(self, args: list[str], *, stdin: str | None = None) -> subprocess.CompletedProcess:
        if sys.platform != "darwin" or not Path(_TOOL).exists():
            raise KeychainUnavailable("no_keychain")
        try:
            return subprocess.run([_TOOL, *args], input=stdin, capture_output=True, text=True,
                                  timeout=_TIMEOUT_S, check=False)
        except (subprocess.TimeoutExpired, OSError):
            # The exception holds the command's output, which may be the key: it goes no further.
            raise KeychainUnavailable("keychain_unavailable") from None

    def load(self) -> bytes | None:
        found = self._run(["find-generic-password", "-s", _SERVICE, "-a", _ACCOUNT, "-w", self._file()])
        if found.returncode == 0:
            return _decode(found.stdout)
        if found.returncode == _NOT_FOUND and self._run(["show-keychain-info", self._file()]).returncode == 0:
            return None
        log.warning("connector secrets: the keychain cannot be reached (status %d)", found.returncode)
        raise KeychainUnavailable("keychain_unavailable")

    def load_or_create(self) -> bytes:
        key = self.load()
        if key is not None:
            return key
        fresh = base64.b64encode(secrets.token_bytes(_KEY_BYTES)).decode()
        # Without -U an existing item is never replaced: if another engine stored a key a moment ago, this fails and
        # the read below returns that key.
        self._run(["-i"], stdin=f'add-generic-password -s "{_SERVICE}" -a "{_ACCOUNT}" '
                                f'-D "encryption key" -w "{fresh}" "{self._file()}"\n')
        key = self.load()                # what the keychain really holds is the only key worth encrypting with
        if key is None:
            raise KeychainUnavailable("keychain_unavailable")
        log.info("connector secrets: a key was stored in the keychain")
        return key


def _decode(text: str) -> bytes:
    try:
        key = base64.b64decode(text.strip(), validate=True)
    except (binascii.Error, ValueError):
        key = b""
    if len(key) != _KEY_BYTES:
        raise KeychainUnavailable("key_unreadable")
    return key
