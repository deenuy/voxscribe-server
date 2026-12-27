"""Added Caramel voices: voice profiles beyond the two in the pinned release (VOX-SPK-007).

A Caramel voice is data, not a model: four tensors holding the attention memory of a short
reference and one summary vector. The pinned release ships two. The folder named by
VOXSCRIBE_CARAMEL_VOICES_DIR can add more. Each is one file, `<name>.safetensors`, listed in
the folder's `voices.json`:

    {"voices": {"<name>": {"file": "<name>.safetensors", "sha256": "<hex>", "kind": "designed"}}}

A profile is used only when it is listed, its checksum matches, its kind is "designed" and its
tensors have a voice profile's layout. Every other profile is refused by name with the reason,
and the provider's other voices still speak.

An entry may also carry "gain_db", a number from 0 to 30: a fixed gain on that voice's audio,
applied after the model and before the loudness step. A voice baked from a quiet reference
speaks quietly, and a clause under the loudness step's floor is played as it came; the gain
brings such a voice into the range the step works in. It changes no word the voice says.

"designed" means made from the model's own output with no recording of a person. A cloned voice
or one resembling a real person is not accepted. The manifest is the owner's statement of how a
profile was made: a file cannot prove its own origin, so the kind is checked, not detected.

Nothing here imports MLX except `install`, which runs on the Caramel worker at load.
"""
from __future__ import annotations

import hashlib
import json
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from app.local.config import CARAMEL_VOICES

MANIFEST = "voices.json"
DESIGNED = "designed"
_REFUSED_KINDS = ("cloned", "real_person")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_TENSORS = ("bk", "bv", "rk", "rv")
_FLOATS = ("F16", "BF16", "F32")
_MAX_FILE_BYTES = 64 << 20        # a profile is about a megabyte
_MAX_HEADER_BYTES = 1 << 20
_MAX_MANIFEST_BYTES = 1 << 20
_READ_BYTES = 1 << 20
_MIN_POSITIONS = 3                # start token, one audio patch, end token
MAX_GAIN_DB = 30.0                # a profile needing more than this is too quiet to use


@dataclass(frozen=True)
class Added:
    """What a voices folder offers: the usable profiles, and one line per refused profile."""

    usable: dict[str, Path]
    problems: tuple[str, ...] = ()
    gains: dict[str, float] = field(default_factory=dict)    # name -> gain_db, where it is not 0


_NONE = Added(usable={})
_digests: dict[tuple[str, int, int], str] = {}     # (path, mtime_ns, size) -> sha256


def _sha256(path: Path) -> str:
    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    found = _digests.get(key)
    if found is None:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while block := handle.read(_READ_BYTES):
                digest.update(block)
        found = _digests[key] = digest.hexdigest()
    return found


def _header(path: Path) -> dict:
    """The tensor table of a safetensors file: name -> {"dtype", "shape"}. Reads no tensor."""
    with path.open("rb") as handle:
        (length,) = struct.unpack("<Q", handle.read(8))
        if not 0 < length <= _MAX_HEADER_BYTES:
            raise ValueError("its header is not a safetensors header")
        table = json.loads(handle.read(length))
    if not isinstance(table, dict):
        raise ValueError("its header is not a safetensors header")
    return table


def _layout_problem(name: str, table: dict) -> str:
    """Why the tensors in `table` are not a voice profile for `name`, or ""."""
    shapes: dict[str, tuple[int, ...]] = {}
    for key in (*_TENSORS, "vec"):
        entry = table.get(f"{name}.{key}")
        if not isinstance(entry, dict):
            return f"it has no tensor {name}.{key}"
        if entry.get("dtype") not in _FLOATS:
            return f"tensor {key} is not a float tensor"
        shapes[key] = tuple(int(n) for n in entry.get("shape") or ())
    for key in _TENSORS:
        if len(shapes[key]) != 5 or shapes[key][1] != 1:
            return f"tensor {key} has shape {list(shapes[key])}, not a voice memory"
    if shapes["bk"] != shapes["bv"] or shapes["rk"] != shapes["rv"] \
            or shapes["bk"][1:] != shapes["rk"][1:]:
        return "its four memory tensors do not agree in shape"
    if shapes["bk"][3] < _MIN_POSITIONS:
        return "its memory is shorter than one audio patch"
    if len(shapes["vec"]) != 1:
        return "tensor vec is not a vector"
    return ""


def _gain_db(entry: dict) -> float | None:
    """The entry's gain in dB (0 when it names none), or None when it is not a usable number."""
    value = entry.get("gain_db", 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0.0 <= float(value) <= MAX_GAIN_DB else None     # NaN fails both


def _profile_problem(folder: Path, name: str, entry: object) -> tuple[Path | None, str]:
    if not _NAME_RE.match(name):
        return None, "the name must be lower-case letters, digits and hyphens"
    if name in CARAMEL_VOICES:
        return None, "the name is a voice of the pinned release"
    if not isinstance(entry, dict):
        return None, "its manifest entry is not an object"
    kind = str(entry.get("kind", "") or "").strip().lower()
    if kind in _REFUSED_KINDS:
        return None, f"kind {kind}: a cloned voice or one resembling a real person is not accepted"
    if kind != DESIGNED:
        return None, f"kind must be {DESIGNED!r}, got {kind!r}"
    if _gain_db(entry) is None:
        return None, f"gain_db must be a number from 0 to {MAX_GAIN_DB:g}"
    file_name = str(entry.get("file", "") or "")
    if not file_name or Path(file_name).name != file_name or not file_name.endswith(".safetensors"):
        return None, "file must be a .safetensors file name inside the folder"
    expected = str(entry.get("sha256", "") or "").strip().lower()
    if not _SHA_RE.match(expected):
        return None, "sha256 must be 64 hex digits"
    path = folder / file_name
    if not path.is_file() or path.resolve().parent != folder.resolve():
        return None, f"{file_name} is not in the folder"
    if path.stat().st_size > _MAX_FILE_BYTES:
        return None, f"{file_name} is too large to be a voice profile"
    if _sha256(path) != expected:
        return None, f"{file_name}: checksum differs from the manifest"
    try:
        problem = _layout_problem(name, _header(path))
    except (OSError, ValueError, struct.error) as exc:
        problem = f"{file_name} cannot be read as safetensors ({type(exc).__name__})"
    return (None, problem) if problem else (path, "")


def read(folder: str | Path | None) -> Added:
    """The usable added voices in `folder` and why each other listed profile is refused.

    An empty setting means no added voices. Reads the manifest, each listed file once for its
    checksum (remembered until the file changes) and each file's header. Never raises."""
    if not folder:
        return _NONE
    root = Path(folder).expanduser()
    manifest = root / MANIFEST
    try:
        if manifest.stat().st_size > _MAX_MANIFEST_BYTES:
            return Added({}, (f"{MANIFEST} in {root} is too large",))
        listed = json.loads(manifest.read_text(encoding="utf-8")).get("voices")
    except FileNotFoundError:
        return Added({}, (f"{MANIFEST} is missing in {root}",))
    except (OSError, ValueError, AttributeError) as exc:
        return Added({}, (f"{MANIFEST} in {root} cannot be read ({type(exc).__name__})",))
    if not isinstance(listed, dict):
        return Added({}, (f"{MANIFEST} in {root} has no \"voices\" object",))
    usable: dict[str, Path] = {}
    gains: dict[str, float] = {}
    problems: list[str] = []
    for name in sorted(listed):
        try:
            path, problem = _profile_problem(root, str(name), listed[name])
        except OSError as exc:
            path, problem = None, f"it cannot be read ({type(exc).__name__})"
        if path is None:
            problems.append(f"{name}: {problem}")
        else:
            usable[str(name)] = path
            if gain := _gain_db(listed[name]):
                gains[str(name)] = gain
    return Added(usable, tuple(problems), gains)


def names(settings) -> tuple[str, ...]:
    """Every Caramel voice this engine can be asked for: the release's, then the usable added."""
    return CARAMEL_VOICES + tuple(read(getattr(settings, "caramel_voices_dir", "")).usable)


def gains(folder: str | Path | None) -> dict[str, float]:
    """name -> gain in dB for each usable added voice that asks for one."""
    return dict(read(folder).gains)


def why(problems, name: str) -> str:
    """The line in `problems` that explains `name`: its own, or one about the manifest itself."""
    for line in problems:
        if line.startswith((f"{name}: ", MANIFEST)):
            return line
    return ""


def refusal(folder: str | Path | None, name: str) -> str:
    """Why the added voice `name` cannot be used, for a message that names it."""
    if not folder:
        return ""
    return why(read(folder).problems, name) or f"{name}: not listed in {MANIFEST}"


def install(engine, folder: str | Path | None) -> list[str]:
    """Load each usable added voice into `engine.voices`. Returns one line per refused profile.

    Runs on the Caramel worker at load, never in a turn. A profile whose tensors do not fit this
    engine (layer count, head size, summary length) or hold a value that is not a number is
    refused here: the header check cannot know the engine."""
    import mlx.core as mx
    import numpy as np

    found = read(folder)
    problems = list(found.problems)
    like = engine.voices[CARAMEL_VOICES[0]]
    for name, path in found.usable.items():
        raw = mx.load(str(path))
        voice: dict[str, object] = {}
        problem = ""
        for key in _TENSORS:
            tensor = raw[f"{name}.{key}"]
            want = like[key].shape
            if tuple(tensor.shape[:3]) != tuple(want[:3]) or tensor.shape[4] != want[4]:
                problem = f"tensor {key} does not fit this engine"
            elif not bool(mx.all(mx.isfinite(tensor.astype(mx.float32))).item()):
                problem = f"tensor {key} holds a value that is not a number"
            if problem:
                break
            voice[key] = tensor.astype(mx.bfloat16)
        if not problem:
            vec = np.array(raw[f"{name}.vec"], dtype=np.float32)
            if vec.shape != np.asarray(like["vec"]).shape or not np.isfinite(vec).all():
                problem = "tensor vec does not fit this engine"
            voice["vec"] = vec
        if problem:
            problems.append(f"{name}: {problem}")
        else:
            engine.voices[name] = voice
    return problems
