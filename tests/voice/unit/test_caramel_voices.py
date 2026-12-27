"""Added Caramel voices (VOX-SPK-007): a listed, checked voice profile joins the voice list; every
other profile is refused by name and the release's voices still speak.

The profiles here are made by hand (a safetensors header and zeros), so no model library loads.
Only the two `install` tests need MLX, and they skip without it.
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.local.config import CARAMEL_VOICES, Config
from app.local.routers.assistant import _valid_voice_ids
from app.local.voice import caramel_voices
from app.local.voice.adapters.tts_caramel import CaramelTalker
from app.local.voice.voice_provider import CARAMEL
from tests.voice.unit.fakes import FakeTalker
from tests.voice.unit.test_caramel_talker import FakeEngine, Loader

NAME = "designed-voice-a"
BASE, RES, POSITIONS, HEAD, VEC = 3, 2, 6, 8, 16      # a small profile with the real layout


def _shapes(positions: int = POSITIONS) -> dict[str, tuple[int, ...]]:
    return {"bk": (BASE, 1, 2, positions, HEAD), "bv": (BASE, 1, 2, positions, HEAD),
            "rk": (RES, 1, 2, positions, HEAD), "rv": (RES, 1, 2, positions, HEAD), "vec": (VEC,)}


def _profile_bytes(name: str = NAME, shapes: dict | None = None, dtype: str = "F32") -> bytes:
    table, offset = {}, 0
    for key, shape in (shapes or _shapes()).items():
        size = 4
        for n in shape:
            size *= n
        table[f"{name}.{key}"] = {"dtype": dtype, "shape": list(shape),
                                  "data_offsets": [offset, offset + size]}
        offset += size
    header = json.dumps(table).encode()
    return struct.pack("<Q", len(header)) + header + bytes(offset)


def _folder(tmp_path: Path, *, name: str = NAME, data: bytes | None = None, kind: str = "designed",
            sha256: str | None = None, file: str | None = None, write: bool = True,
            **more) -> Path:
    folder = tmp_path / "voices"
    folder.mkdir(parents=True, exist_ok=True)
    data = _profile_bytes(name) if data is None else data
    file_name = file or f"{name}.safetensors"
    if write:
        (folder / Path(file_name).name).write_bytes(data)
    entry = {"file": file_name, "sha256": sha256 or hashlib.sha256(data).hexdigest(), "kind": kind,
             **more}
    (folder / caramel_voices.MANIFEST).write_text(json.dumps({"voices": {name: entry}}))
    return folder


# ── the folder ───────────────────────────────────────────────────────────────


def test_no_folder_means_the_release_voices_only():
    assert caramel_voices.read("") == caramel_voices.Added(usable={})
    assert caramel_voices.names(SimpleNamespace(caramel_voices_dir="")) == CARAMEL_VOICES
    assert caramel_voices.names(None) == CARAMEL_VOICES


def test_a_listed_profile_that_matches_is_usable_and_listed_after_the_release_voices(tmp_path):
    folder = _folder(tmp_path)
    found = caramel_voices.read(folder)
    assert found.problems == ()
    assert found.usable == {NAME: folder / f"{NAME}.safetensors"}
    assert caramel_voices.names(SimpleNamespace(caramel_voices_dir=str(folder))) \
        == (*CARAMEL_VOICES, NAME)


def test_a_file_that_is_not_listed_is_not_a_voice(tmp_path):
    folder = _folder(tmp_path)
    (folder / "stray.safetensors").write_bytes(_profile_bytes("stray"))
    assert list(caramel_voices.read(folder).usable) == [NAME]


@pytest.mark.parametrize("change, said", [
    (dict(sha256="0" * 64), "checksum differs from the manifest"),
    (dict(sha256="abc"), "sha256 must be 64 hex digits"),
    (dict(kind="cloned"), "a cloned voice or one resembling a real person is not accepted"),
    (dict(kind="real_person"), "a cloned voice or one resembling a real person is not accepted"),
    (dict(kind=""), "kind must be 'designed'"),
    (dict(kind="open_source"), "kind must be 'designed'"),
    (dict(write=False), "is not in the folder"),
    (dict(file="../designed-voice-a.safetensors"), "file must be a .safetensors file name"),
    (dict(file="designed-voice-a.bin"), "file must be a .safetensors file name"),
    (dict(name="caramel-2-male"), "the name is a voice of the pinned release"),
    (dict(name="Bad Name"), "the name must be lower-case letters, digits and hyphens"),
    (dict(data=b"not a profile at all"), "cannot be read as safetensors"),
    (dict(data=_profile_bytes(NAME, {k: v for k, v in _shapes().items() if k != "vec"})),
     f"it has no tensor {NAME}.vec"),
    (dict(data=_profile_bytes("someone-else")), f"it has no tensor {NAME}.bk"),
    (dict(data=_profile_bytes(NAME, {**_shapes(), "rv": (RES, 1, 2, POSITIONS + 1, HEAD)})),
     "its four memory tensors do not agree in shape"),
    (dict(data=_profile_bytes(NAME, {**_shapes(), "bk": (BASE, 1, 2, POSITIONS),
                                     "bv": (BASE, 1, 2, POSITIONS)})),
     "not a voice memory"),
    (dict(data=_profile_bytes(NAME, _shapes(positions=2))),
     "its memory is shorter than one audio patch"),
    (dict(data=_profile_bytes(NAME, dtype="I64")), "is not a float tensor"),
])
def test_a_profile_that_fails_a_check_is_refused_by_name(tmp_path, change, said):
    folder = _folder(tmp_path, **change)
    found = caramel_voices.read(folder)
    name = change.get("name", NAME)
    assert found.usable == {}
    assert len(found.problems) == 1
    assert found.problems[0].startswith(f"{name}: ") and said in found.problems[0]
    assert caramel_voices.names(SimpleNamespace(caramel_voices_dir=str(folder))) == CARAMEL_VOICES


def test_one_refused_profile_does_not_take_the_others_with_it(tmp_path):
    folder = _folder(tmp_path)
    listed = json.loads((folder / caramel_voices.MANIFEST).read_text())
    listed["voices"]["designed-voice-b"] = {"file": "designed-voice-b.safetensors",
                                            "sha256": "1" * 64, "kind": "designed"}
    (folder / caramel_voices.MANIFEST).write_text(json.dumps(listed))
    found = caramel_voices.read(folder)
    assert list(found.usable) == [NAME]
    assert found.problems == ("designed-voice-b: designed-voice-b.safetensors is not in the folder",)


@pytest.mark.parametrize("manifest, said", [
    (None, "voices.json is missing"),
    ("{ not json", "cannot be read"),
    ("[]", "cannot be read"),
    ('{"voices": []}', 'has no "voices" object'),
])
def test_a_manifest_that_cannot_be_used_adds_no_voice_and_says_why(tmp_path, manifest, said):
    folder = tmp_path / "voices"
    folder.mkdir()
    (folder / f"{NAME}.safetensors").write_bytes(_profile_bytes())
    if manifest is not None:
        (folder / caramel_voices.MANIFEST).write_text(manifest)
    found = caramel_voices.read(folder)
    assert found.usable == {}
    assert len(found.problems) == 1 and said in found.problems[0]
    assert caramel_voices.refusal(folder, NAME) == found.problems[0]


def test_a_profile_changed_after_it_was_checked_is_refused_on_the_next_read(tmp_path):
    folder = _folder(tmp_path)
    assert list(caramel_voices.read(folder).usable) == [NAME]
    path = folder / f"{NAME}.safetensors"
    changed = bytearray(path.read_bytes())
    changed[-1] ^= 0xFF
    path.write_bytes(bytes(changed))
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1_000_000_000))
    assert "checksum differs" in caramel_voices.read(folder).problems[0]


# ── the settings ─────────────────────────────────────────────────────────────


def _config(monkeypatch, tmp_path, **env) -> Config:
    monkeypatch.chdir(tmp_path)
    for key in list(os.environ):
        if key.startswith("VOXSCRIBE_") or key == "OLLAMA_HOST":
            monkeypatch.delenv(key)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return Config.from_env()


def test_an_added_voice_can_be_the_default_voice(monkeypatch, tmp_path):
    folder = _folder(tmp_path)
    cfg = _config(monkeypatch, tmp_path, VOXSCRIBE_CARAMEL_VOICES_DIR=str(folder),
                  VOXSCRIBE_CARAMEL_VOICE=NAME)
    assert (cfg.caramel_voices_dir, cfg.caramel_voice) == (str(folder), NAME)


def test_the_voices_folder_is_empty_by_default(monkeypatch, tmp_path):
    assert _config(monkeypatch, tmp_path).caramel_voices_dir == ""


def test_an_added_voice_without_its_folder_fails_startup(monkeypatch, tmp_path, capsys):
    with pytest.raises(SystemExit) as exc_info:
        _config(monkeypatch, tmp_path, VOXSCRIBE_CARAMEL_VOICE=NAME)
    assert exc_info.value.code == 2
    assert "VOXSCRIBE_CARAMEL_VOICE" in capsys.readouterr().err


def test_a_refused_default_voice_fails_startup_with_the_reason(monkeypatch, tmp_path, capsys):
    folder = _folder(tmp_path, kind="cloned")
    with pytest.raises(SystemExit) as exc_info:
        _config(monkeypatch, tmp_path, VOXSCRIBE_CARAMEL_VOICES_DIR=str(folder),
                VOXSCRIBE_CARAMEL_VOICE=NAME)
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "VOXSCRIBE_CARAMEL_VOICE" in err and "cloned voice" in err


def test_a_refused_voice_that_is_not_the_default_does_not_stop_startup(monkeypatch, tmp_path):
    folder = _folder(tmp_path, sha256="0" * 64)
    cfg = _config(monkeypatch, tmp_path, VOXSCRIBE_CARAMEL_VOICES_DIR=str(folder))
    assert cfg.caramel_voice == "caramel-2-female"


def test_an_added_voice_can_be_stored_and_a_refused_one_cannot(tmp_path):
    good = SimpleNamespace(caramel_voices_dir=str(_folder(tmp_path / "good")))
    bad = SimpleNamespace(caramel_voices_dir=str(_folder(tmp_path / "bad", kind="cloned")))
    assert NAME in _valid_voice_ids(CARAMEL, good)
    assert NAME not in _valid_voice_ids(CARAMEL, bad)
    assert _valid_voice_ids(CARAMEL, None) == frozenset(CARAMEL_VOICES) | {""}


# ── a fixed gain for a quiet voice ───────────────────────────────────────────


def test_a_voice_has_no_gain_unless_its_entry_asks_for_one(tmp_path):
    assert caramel_voices.read(_folder(tmp_path / "none")).gains == {}
    assert caramel_voices.read(_folder(tmp_path / "zero", gain_db=0)).gains == {}
    assert caramel_voices.gains(_folder(tmp_path / "some", gain_db=18)) == {NAME: 18.0}
    assert caramel_voices.gains("") == {}


@pytest.mark.parametrize("value", ["loud", -3, 31, True, float("nan"), None])
def test_a_gain_that_is_not_a_number_in_range_refuses_the_profile(tmp_path, value):
    found = caramel_voices.read(_folder(tmp_path, gain_db=value))
    assert found.usable == {} and found.gains == {}
    assert found.problems == (f"{NAME}: gain_db must be a number from 0 to 30",)


# ── the talker ───────────────────────────────────────────────────────────────


class _Engine(FakeEngine):
    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.voices = dict(FakeEngine.voices)        # its own, so an added voice does not leak


@pytest.fixture
def talkers():
    made: list[tuple[CaramelTalker, FakeEngine]] = []
    yield made
    for talker, fake in made:
        fake.release.set()
        talker.close()


def _talker(talkers, *, voice: str, voices_dir=None, install=None, get_voice_speed=None,
            audio=None):
    fake = _Engine(audio=audio)
    seen: list = []

    def installer(engine, folder):
        seen.append(folder)
        return install(engine, folder) if install else []

    talker = CaramelTalker(weights_dir=Path("/nonexistent/caramel"), fallback=FakeTalker(),
                           voice=voice, memory_limit_gb=6.0, load_engine=Loader(fake),
                           check_weights=lambda folder: [], voices_dir=voices_dir,
                           install_voices=installer, get_voice_speed=get_voice_speed)
    talkers.append((talker, fake))
    return talker, fake, seen


async def _say(talker, text: str = "Hello.") -> None:
    async for _ in talker.stream(text):
        pass


def _adds(name: str):
    def install(engine, folder):
        engine.voices[name] = None
        return []
    return install


async def test_without_a_voices_folder_nothing_is_installed(talkers):
    talker, fake, seen = _talker(talkers, voice="caramel-2-female")
    await talker.warm()
    assert seen == [] and set(fake.voices) == set(CARAMEL_VOICES)


async def test_an_added_voice_speaks_as_the_default_and_as_a_stored_choice(talkers, tmp_path):
    talker, fake, seen = _talker(talkers, voice=NAME, voices_dir=tmp_path, install=_adds(NAME))
    await talker.warm()
    assert seen == [tmp_path]
    assert (talker.status.active, talker.status.voice, talker.status.reason) == (CARAMEL, NAME, "")
    await _say(talker)
    assert set(fake.voices_used) == {NAME}                    # the warm-up too: one voice

    stored = ["caramel-2-male", 1.0]
    other, fake2, _ = _talker(talkers, voice="caramel-2-female", voices_dir=tmp_path,
                              install=_adds(NAME), get_voice_speed=lambda: tuple(stored))
    await other.warm()
    stored[0] = NAME
    await _say(other)
    assert fake2.voices_used[-1] == NAME


async def test_a_refused_default_voice_leaves_caramel_speaking_in_a_release_voice(talkers, tmp_path):
    refused = [f"{NAME}: {NAME}.safetensors: checksum differs from the manifest"]
    talker, fake, _ = _talker(talkers, voice=NAME, voices_dir=tmp_path,
                              install=lambda engine, folder: refused)
    await talker.warm()
    status = talker.status
    assert (status.active, status.voice) == (CARAMEL, "caramel-2-female")
    assert NAME in status.reason and "checksum differs" in status.reason
    await _say(talker)
    assert set(fake.voices_used) == {"caramel-2-female"}


# ── loading a profile into an engine (needs MLX) ─────────────────────────────


def _mlx_engine():
    mx = pytest.importorskip("mlx.core")
    import numpy as np

    voice = {key: mx.zeros(shape, dtype=mx.bfloat16) for key, shape in _shapes(9).items()
             if key != "vec"}
    voice["vec"] = np.zeros(VEC, dtype=np.float32)
    return mx, SimpleNamespace(voices={CARAMEL_VOICES[0]: voice})


def _save(mx, tmp_path: Path, shapes: dict, *, bad_value: bool = False) -> Path:
    folder = tmp_path / "voices"
    folder.mkdir()
    tensors = {f"{NAME}.{key}": mx.ones(shape, dtype=mx.float32) * 0.5
               for key, shape in shapes.items()}
    if bad_value:
        tensors[f"{NAME}.rv"] = tensors[f"{NAME}.rv"] * float("nan")
    path = folder / f"{NAME}.safetensors"
    mx.save_safetensors(str(path), tensors)
    entry = {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
             "kind": "designed"}
    (folder / caramel_voices.MANIFEST).write_text(json.dumps({"voices": {NAME: entry}}))
    return folder


def test_install_adds_a_fitting_profile_to_the_engine(tmp_path):
    mx, engine = _mlx_engine()
    folder = _save(mx, tmp_path, _shapes())
    assert caramel_voices.install(engine, folder) == []
    added = engine.voices[NAME]
    assert added["bk"].shape == _shapes()["bk"] and added["bk"].dtype == mx.bfloat16
    assert added["vec"].shape == (VEC,) and added["vec"].dtype.name == "float32"


@pytest.mark.parametrize("shapes, bad_value, said", [
    ({**_shapes(), "bk": (BASE + 1, 1, 2, POSITIONS, HEAD),
      "bv": (BASE + 1, 1, 2, POSITIONS, HEAD)}, False, "tensor bk does not fit this engine"),
    ({**_shapes(), "vec": (VEC + 1,)}, False, "tensor vec does not fit this engine"),
    (_shapes(), True, "tensor rv holds a value that is not a number"),
])
def test_install_refuses_a_profile_that_does_not_fit_the_engine(tmp_path, shapes, bad_value, said):
    mx, engine = _mlx_engine()
    folder = _save(mx, tmp_path, shapes, bad_value=bad_value)
    assert caramel_voices.install(engine, folder) == [f"{NAME}: {said}"]
    assert list(engine.voices) == [CARAMEL_VOICES[0]]


# ── the gain reaches the audio ───────────────────────────────────────────────


def _quiet_clause(text: str):
    """One second of a steady tone at 48 kHz, about 53 dB under full scale: under the loudness
    step's floor, so a talker with no gain plays it as it came."""
    import numpy as np

    t = np.arange(48_000) / 48_000
    return (10 ** (-50 / 20) * np.sin(2 * np.pi * 200 * t)).astype(np.float32)


async def _level_db(talker) -> float:
    import numpy as np

    await talker.warm()
    parts = [np.asarray(chunk, dtype=np.float32) async for chunk in talker.stream("Hello.")]
    pcm = np.concatenate(parts)
    return float(10 * np.log10(np.mean(pcm.astype(np.float64) ** 2)))


async def test_a_quiet_added_voice_is_raised_by_its_gain(talkers, tmp_path):
    plain, _, _ = _talker(talkers, voice=NAME, voices_dir=_folder(tmp_path / "plain"),
                          install=_adds(NAME), audio=_quiet_clause)
    raised, _, _ = _talker(talkers, voice=NAME, voices_dir=_folder(tmp_path / "raised", gain_db=24),
                           install=_adds(NAME), audio=_quiet_clause)
    assert await _level_db(plain) < -45         # under the floor: played as it came
    assert await _level_db(raised) > -30        # raised into the range the loudness step works in


async def test_a_gain_is_for_its_own_voice_only(talkers, tmp_path):
    folder = _folder(tmp_path, gain_db=24)
    talker, _, _ = _talker(talkers, voice="caramel-2-male", voices_dir=folder,
                           install=_adds(NAME), audio=_quiet_clause)
    assert await _level_db(talker) < -45        # a release voice takes no gain from the folder


async def test_a_refused_voice_gets_no_gain(talkers, tmp_path):
    folder = _folder(tmp_path, gain_db=24)
    refuse = lambda engine, where: [f"{NAME}: tensor bk does not fit this engine"]    # noqa: E731
    talker, _, _ = _talker(talkers, voice=NAME, voices_dir=folder, install=refuse,
                           audio=_quiet_clause)
    assert await _level_db(talker) < -45        # a release voice speaks, at no gain
    assert talker.status.voice == CARAMEL_VOICES[0]
