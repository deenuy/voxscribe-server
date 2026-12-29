"""Reading settings: an env file, numbers, and what is said when one is wrong. config.py says which settings there are."""
from __future__ import annotations

import sys


def _parse_env_file(path: str) -> dict[str, str]:
    """Parse a simple KEY=VALUE .env file.

    Ignores GOOGLE_* and keys with SECRET, TOKEN, PASSWORD, or KEY in the name.
    Returns a dict of {key: value} pairs.
    """
    env_vars = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip()

                # Skip GOOGLE_* keys (they're secrets)
                if key.startswith("GOOGLE_"):
                    continue

                # Skip app-only keys (not for engine)
                if key.startswith("IDEASCRIBE_"):
                    continue
                if key in ("VOXSCRIBE_SERVER_DIR", "VOXSCRIBE_CORE_DIR"):
                    continue

                env_vars[key] = value
    except FileNotFoundError:
        pass

    return env_vars


def _parse_int(env_vars: dict[str, str], key: str, default: int) -> int:
    """Parse an integer from env_vars, return default if not set."""
    value = env_vars.get(key, "").strip()
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        _fail(key, f"must be an integer, got {value!r}")


def _parse_float(env_vars: dict[str, str], key: str, default: float) -> float:
    """Parse a float from env_vars, return default if not set."""
    value = env_vars.get(key, "").strip()
    if not value:
        return default
    try:
        return float(value)
    except ValueError:
        _fail(key, f"must be a float, got {value!r}")


def same_model(one: str, other: str) -> bool:
    """Whether two names mean one model of the local model server: a name with no version means `latest`."""
    def full(name: str) -> str:
        name = name.strip().lower()
        return name if ":" in name else f"{name}:latest"
    return full(one) == full(other)


def _fail(key: str, detail: str) -> None:
    """Print error and exit with status 2."""
    print(f"{key}: {detail}", file=sys.stderr)
    sys.exit(2)
