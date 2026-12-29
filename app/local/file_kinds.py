"""What a file is, by what is in it. Its name says nothing that is believed.

    kind_of(path, name) -> ".pdf", ".docx", ".xlsx", ".html", ".md", ".csv" or ".txt"

These are the kinds the pipeline can read (voxscribe-core, knowledge/parsers.py). Anything else is refused with a code
that the app has a sentence for. A name counts for one thing only: which of the plain text kinds a text is cut up as.
Nothing here runs, opens or unpacks a file for the person: a Word or Excel file is looked at as a list of its parts.
"""
from __future__ import annotations

import codecs
import re
import zipfile
from pathlib import Path

from app.local.errors import EngineError

# Text is words from end to end: five megabytes are some thousand pages. A PDF of that size may hold ten.
MOST_TEXT_BYTES = 5 * 1024 * 1024
# What a Word or Excel file may come to when it is unpacked. A small file made to fill the memory says more than this.
MOST_UNPACKED_BYTES = 200 * 1024 * 1024

_PICTURES = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"BM", b"II*\x00", b"MM\x00*")
_HTML = re.compile(r"\s*(?:<\?xml[^>]*>\s*)?(?:<!--.*?-->\s*)*<(?:!doctype\s+html|html|head|body)\b", re.IGNORECASE | re.DOTALL)
_BY_NAME = {".md": ".md", ".markdown": ".md", ".csv": ".csv"}
_CONTROL = re.compile(rb"[\x00-\x08\x0b\x0e-\x1a\x1c-\x1f]")


class FileRefused(EngineError):
    """This file is not kept. `code` says why; the file's name and words are not in it."""


def _refused(code: str, detail: str, status: int = 400) -> FileRefused:
    return FileRefused(code, detail, status)


def too_large(most: int) -> FileRefused:
    return FileRefused("file_too_large", f"the file is larger than {most} bytes", 413, {"most": most})


def kind_of(path: Path, name: str) -> str:
    """The ending the file is kept under. Raises FileRefused. A text in another encoding is written again as UTF-8."""
    size = path.stat().st_size
    if not size:
        raise _refused("file_empty", "the file has nothing in it")
    with path.open("rb") as f:
        head = f.read(1024)
    if b"%PDF-" in head:
        return ".pdf"
    if head.startswith(b"PK\x03\x04"):
        return _office(path)
    if head.startswith(_PICTURES) or head[:4] == b"RIFF" and head[8:12] == b"WEBP" or head[4:12] in (b"ftypheic", b"ftypheix", b"ftypavif", b"ftypmif1"):
        raise _refused("file_picture", "the words in a picture cannot be read", 415)
    if head.startswith(b"{\\rtf") or (text := _text(path, head)) is None:
        raise _refused("file_kind", "this kind of file cannot be read", 415)
    if size > MOST_TEXT_BYTES:
        raise too_large(MOST_TEXT_BYTES)
    if not text.strip():
        raise _refused("file_empty", "the file has nothing in it")
    return ".html" if _HTML.match(text[:4096]) else _BY_NAME.get(Path(name).suffix.lower(), ".txt")


def _office(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as z:
            parts = z.infolist()
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError):
        raise _refused("file_damaged", "the file is damaged or not whole") from None
    names = {p.filename for p in parts}
    ending = ".docx" if "word/document.xml" in names else ".xlsx" if "xl/workbook.xml" in names else None
    if ending is None:
        raise _refused("file_kind", "this kind of file cannot be read", 415)
    if sum(p.file_size for p in parts) > MOST_UNPACKED_BYTES:
        raise too_large(MOST_UNPACKED_BYTES)
    if any(p.flag_bits & 1 for p in parts):
        raise _refused("file_locked", "the file is protected with a password")
    return ending


def _text(path: Path, head: bytes) -> str | None:
    """The beginning of a text, or None when it is none. UTF-16 and the old Windows encoding are written again as UTF-8,
    which is the only one the pipeline reads."""
    if path.stat().st_size > MOST_TEXT_BYTES:       # it is refused in either case; whether as text is told by its beginning
        return None if _CONTROL.search(head) else head.decode("utf-8", "replace")
    data = path.read_bytes()
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError:
            return None
    elif _CONTROL.search(data):
        return None
    else:
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("cp1252", "replace")
    path.write_text(text, encoding="utf-8")
    return text
