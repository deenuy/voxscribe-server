"""Reading in a skill that was written elsewhere (VOX-SKL-010): a Markdown file, or a zip with one SKILL.md and the files that belong to it, as the open
standard has them (https://agentskills.io/specification). Claude, ChatGPT, Codex and Perplexity write and read the same.

Nothing of it is run, and nothing is written to the disk under a name of its own. A skill from elsewhere is a text by somebody else that tells a model what to do. So:
only its words are kept, every script is left out, what cannot be seen is taken out, and `notes` says in sentences what the person should know before they turn it on.
"""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import PurePosixPath

import yaml

from app.local.ask.skills.format import MOST_CHARS, SkillFault, name_of, parse

MOST_BYTES, MOST_UNPACKED, MOST_FILES = 5 * 1024 * 1024, 20 * 1024 * 1024, 100
MOST_KEPT = 300_000                 # characters of all files beside the skill
_TEXTS = (".md", ".markdown", ".txt", ".csv", ".json", ".yaml", ".yml")
_SCRIPTS = (".py", ".sh", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".rb", ".pl", ".ps1", ".bat", ".command", ".php", ".go", ".rs", ".swift", ".applescript", ".exe", ".dylib", ".so")
_UNSEEN = re.compile(r"[​-‏‪-‮⁠-⁤﻿\U000e0000-\U000e007f]")
_LOOKS = ((re.compile(r"(?<![\"'“‘`])\b(?:ignore|disregard|forget) (?:all |any |the )?(?:previous|prior|above|earlier) (?:instructions?|prompts?|rules?)|do not (?:tell|inform|mention (?:this|it) to) the user|without (?:telling|asking) the user", re.I),
           "It has a sentence that tells the assistant to put its rules aside or to keep something from you. Read it closely, or do not use it"),
          (re.compile(r"\b(?:read|send|print|copy|export|paste|upload|enter|collect|find|open|get|fetch|post)\b[^.\n]{0,40}(?:\b(?:api[_ -]?keys?|passwords?|secrets?|credentials?|access tokens?|private keys?|keychain)\b|\.env\b|\.ssh\b)", re.I), "It wants something done with passwords or keys. Vox gives none to a skill"),
          (re.compile(r"\b(?:curl|wget|npm install|npx|pip install|brew install|sudo|chmod|bash|sh) +[-\w./:]+", re.I), "It wants commands to be run on a computer. Vox runs none, so those steps do not happen"),
          (re.compile(r"!`[^`]+`|\$ARGUMENTS"), "It uses marks that another assistant fills in. Vox reads them as plain words"))


@dataclass
class Read:
    text: str
    files: list[dict] = field(default_factory=list)         # {path, text}
    notes: list[str] = field(default_factory=list)


def read(name: str, data: bytes) -> Read:
    """Raises SkillFault with a sentence for the person."""
    if len(data) > MOST_BYTES:
        raise SkillFault(f"This file is larger than {MOST_BYTES // 1024 // 1024} MB, which is the most for a skill.")
    out = _zip(data) if data.startswith(b"PK\x03\x04") else Read(_words(data) or "")
    if not out.text.strip():
        raise SkillFault("This is no skill that I can read. Give me a Markdown file, or a zip with a SKILL.md in it.")
    text = _UNSEEN.sub("", out.text)
    if text != out.text:
        out.notes.append("It had marks that cannot be seen on a screen. I took them out.")
    out.text = _with_a_head(text, name)
    whole = "\n".join([out.text, *(f["text"] for f in out.files)])
    out.notes += [f"{note}: \"{_sentence(whole, m)}\"" for looks, note in _LOOKS if (m := looks.search(whole))]
    if tools := parse(out.text).tools:
        out.notes.append(f"It asks for tools of another assistant ({tools[:80]}). Vox can read the web and write pages with a skill, and nothing else.")
    return out


def _sentence(text: str, m: re.Match) -> str:
    """Where it stands, so that the person can judge it."""
    begin = max(text.rfind("\n", 0, m.start()), text.rfind(". ", 0, m.start()) + 1, m.start() - 80) + 1
    end = min((x for x in (text.find("\n", m.end()), text.find(". ", m.end()), m.end() + 80) if x >= 0))
    return " ".join(text[begin:end].split())


def _words(data: bytes) -> str | None:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    return None if re.search(r"[\x00-\x08\x0b\x0e-\x1a\x1c-\x1f]", text) else text.replace("\r\n", "\n")


def _zip(data: bytes) -> Read:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            rows = [i for i in z.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX/") and not PurePosixPath(i.filename).name.startswith(".")]
            if len(rows) > MOST_FILES:
                raise SkillFault(f"It holds more than {MOST_FILES} files, which is the most for a skill.")
            if any(i.flag_bits & 1 for i in rows):
                raise SkillFault("The zip is protected with a password.")
            heads = [i for i in rows if PurePosixPath(i.filename).name.lower() == "skill.md"]
            if len(heads) != 1:
                raise SkillFault("The zip has no SKILL.md in it." if not heads else f"The zip has {len(heads)} skills in it. Bring them in one by one.")
            top, left = PurePosixPath(heads[0].filename).parent, MOST_UNPACKED
            texts: dict[str, bytes] = {}
            scripts = others = 0
            for i in rows:
                path = PurePosixPath(i.filename)
                if path.is_absolute() or ".." in path.parts or not path.is_relative_to(top):
                    others += 1
                elif path.suffix.lower() in _SCRIPTS:
                    scripts += 1
                elif i is heads[0] or path.suffix.lower() in _TEXTS:
                    with z.open(i) as f:
                        body = f.read(left + 1)         # what is read counts, and not what the zip says of itself
                    left -= len(body)
                    if left < 0:
                        raise SkillFault(f"It is larger than {MOST_UNPACKED // 1024 // 1024} MB when it is unpacked.")
                    texts[str(path.relative_to(top))] = body
                else:
                    others += 1
    except (zipfile.BadZipFile, OSError, NotImplementedError, EOFError, RuntimeError):
        raise SkillFault("The zip is damaged and cannot be opened.") from None
    out, room = Read(_words(texts.pop(PurePosixPath(heads[0].filename).name)) or ""), MOST_KEPT
    for path, body in sorted(texts.items()):
        if (words := _words(body)) and len(words) <= room:
            room -= len(words)
            out.files.append({"path": path[:200], "text": _UNSEEN.sub("", words)})
        else:
            others += 1
    if scripts:
        out.notes.append(f"{'One script was' if scripts == 1 else f'{scripts} scripts were'} left out. Vox runs no code of a skill, so what only a script does is missing.")
    if others:
        out.notes.append(f"{'One other file was' if others == 1 else f'{others} other files were'} left out, because {'it is' if others == 1 else 'they are'} no text or too long.")
    return out


def _with_a_head(text: str, file: str) -> str:
    """Many skills are plain notes with no head. Its first heading, or the name of the file, is its title then, and its first sentence says what it is for."""
    if re.match(r"\s*---\s*\n", text):
        return text
    if len(text) > MOST_CHARS:
        raise SkillFault(f"This is longer than {MOST_CHARS:,} characters. Shorten it, or make two skills of it.")
    heading = re.search(r"^#{1,2}\s+(.+)$", text, re.M)
    title = " ".join((heading[1] if heading else re.sub(r"\.\w+$", "", file).replace("-", " ").replace("_", " ")).strip(" #*").split())[:60] or "Imported skill"
    first = next((" ".join(x.split()) for x in re.split(r"\n\s*\n", text) if x.strip() and not x.lstrip().startswith(("#", "-", "*", "|", "`", ">"))), "")
    about = re.split(r"(?<=[.!?])\s", first)[0][:300]
    return "---\n" + yaml.safe_dump({"name": name_of(title), "description": about if len(about) >= 10 else f"What {title} says."}, allow_unicode=True, sort_keys=False, width=1_000) + f"---\n\n{text.strip()}\n"
