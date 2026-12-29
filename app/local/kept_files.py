"""Files the engine keeps for a person: what an app on another machine sent it (`POST /v1/sources/upload`).

A file on the engine's own disk is read where it lies. The app usually runs on another machine, so what is picked there is
sent, kept here under a name of ours and read by the same pipeline as every other document.

    where        <data folder>/tenants/<whose>/sources/<id>.<kind>, readable by the engine's user alone. The name the
                 person knows is a word in the database and never a part of a path
    how long     until the person removes it in Sources, or erases everything. Not a day longer: the row and the file go
                 together, and a sweep takes what a stop in between left behind
    export       under files/sources/ in the archive, beside the rows
    backup       a backup of the database holds the names and the passages, and not the files. Back up the folder too

    Uploads.of(app).keep(...)       take a file in; the same bytes twice are one source
    where(data_dir, uri)            the path of a source, whoever keeps it
    remove(data_dir, uri)           the file of a source that was deleted
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import time
import unicodedata
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from pathlib import Path

import psycopg

from app.local import file_kinds, tenancy
from app.local.errors import EngineError
from app.local.models import Source
from app.local.store_sources import SourceStore

log = logging.getLogger("app.local.kept_files")

AT_ONCE = 4                     # files that one person may be sending at the same moment
NAME_CHARS = 200
LEFT_OVER_S = 60 * 60           # a file without a row is left alone this long: it may just be coming in
_URI = re.compile(r"kept:([0-9a-f-]{36}\.(?:pdf|docx|xlsx|html|md|csv|txt))")
_PART = ".part"
NO_TEXT = "No words were found in it. A scan or a picture has none that can be read."
NOT_READ = "It could not be read. It may be damaged or protected."


def tenant_files_dir(data_dir: Path, tenant: str | None) -> Path:
    """Where everything of one person that is a file lies: `shared` with isolation off, and never a tenant's key."""
    return data_dir / "tenants" / (tenant or "shared")


def folder(data_dir: Path) -> Path:
    return tenant_files_dir(data_dir, tenancy.current_tenant()) / "sources"


def is_kept(uri: str) -> bool:
    return _URI.fullmatch(uri) is not None


def where(data_dir: Path, uri: str) -> Path:
    """The path of a file that is a source. Whatever else a kept address holds, it cannot lead out of the folder."""
    ours = _URI.fullmatch(uri)
    return folder(data_dir) / ours.group(1) if ours else Path(uri)


def remove(data_dir: Path, uri: str) -> None:
    """The file of a source that is gone. A file that is only read where it lies is the person's, and is left alone."""
    if is_kept(uri):
        where(data_dir, uri).unlink(missing_ok=True)


def shown_name(name: str) -> str:
    """The name as the person may see it again: the last part of whatever path it came with, on one line, without the
    marks that turn text around or hide in it."""
    last = re.split(r"[/\\]", unicodedata.normalize("NFC", name))[-1]
    clean = " ".join("".join(c if unicodedata.category(c)[0] != "C" else " " for c in last).split()).strip(". ")
    if len(clean) > NAME_CHARS:
        stem, dot, ending = clean.rpartition(".")
        clean = f"{stem[:NAME_CHARS - len(ending) - 1]}.{ending}" if dot and len(ending) <= 10 else clean[:NAME_CHARS]
    return clean or "File"


class _Coming:
    """One file on its way in. `over`: its person's data is being erased, so nothing of it is kept."""

    over = False

    def check(self) -> None:
        if self.over:
            raise EngineError("erased_meanwhile", "your data was erased while the file came in, so it was not kept", 409)


class Uploads:
    def __init__(self, app) -> None:
        self._app = app
        self._coming: dict[str | None, set[_Coming]] = defaultdict(set)
        # Held while a file gets its place and its row, and while everything of a person is erased.
        self._settling: dict[str | None, asyncio.Lock] = defaultdict(asyncio.Lock)

    @classmethod
    def of(cls, app) -> Uploads:
        if getattr(app.state, "uploads", None) is None:
            app.state.uploads = cls(app)
        return app.state.uploads

    @contextlib.asynccontextmanager
    async def erasing(self, tenant: str | None):
        """Hold what is coming in while `tenant`'s data goes: a file that was under way is not kept afterwards."""
        async with self._settling[tenant]:
            for one in self._coming[tenant]:
                one.over = True
            yield

    async def keep(self, name: str, stream: AsyncIterator[bytes], said: int | None) -> tuple[Source, bool]:
        """(the source, whether it was there already). `said`: the length the sender announced. Raises FileRefused."""
        most = self._app.state.settings.max_upload_bytes
        if said is not None and said > most > 0:
            raise file_kinds.too_large(most)
        tenant, one = tenancy.current_tenant(), _Coming()
        if len(self._coming[tenant]) >= AT_ONCE:
            raise EngineError("too_many_uploads", f"{AT_ONCE} files are coming in already", 429)
        self._coming[tenant].add(one)
        place = folder(self._app.state.data_dir)
        part = place / f"{uuid.uuid4()}{_PART}"
        try:
            await asyncio.to_thread(place.mkdir, mode=0o700, parents=True, exist_ok=True)
            digest, size = await self._take(part, stream, most, one)
            if said is not None and size != said:
                raise EngineError("file_cut_off", "the file did not arrive whole", 400)
            ending = await asyncio.to_thread(file_kinds.kind_of, part, name)
            async with self._settling[tenant]:
                one.check()
                return await self._settle(part, ending, shown_name(name), digest, size)
        except FileNotFoundError:               # an erase took the folder away under it
            one.over = True
            one.check()
            raise
        except OSError as exc:
            log.error("upload: could not be written error=%s errno=%s", type(exc).__name__, exc.errno)
            raise EngineError("storage_full", "the engine could not keep the file", 507) from None
        finally:
            self._coming[tenant].discard(one)
            part.unlink(missing_ok=True)

    async def _take(self, part: Path, stream: AsyncIterator[bytes], most: int, one: _Coming) -> tuple[str, int]:
        digest, size = hashlib.sha256(), 0
        with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            async for chunk in stream:
                one.check()
                size += len(chunk)
                if 0 < most < size:
                    raise file_kinds.too_large(most)
                digest.update(chunk)
                await asyncio.to_thread(f.write, chunk)
        return digest.hexdigest(), size

    async def _settle(self, part: Path, ending: str, name: str, digest: str, size: int) -> tuple[Source, bool]:
        store = SourceStore(self._app.state.store.pool)
        if (known := await store.by_digest(digest)) is not None:
            return known, True
        key = str(uuid.uuid4())
        uri = f"kept:{key}{ending}"
        final = where(self._app.state.data_dir, uri)
        os.replace(part, final)
        try:
            return await store.create_source(source_id=key, kind="file", uri=uri, name=name, digest=digest, size=size), False
        except psycopg.errors.UniqueViolation:      # another engine process was quicker with the same file
            final.unlink(missing_ok=True)
            return await store.by_digest(digest), True
        except BaseException:
            final.unlink(missing_ok=True)
            raise


async def sweep(app, now: float | None = None) -> int:
    """Take away what has no row: a file whose upload or removal was cut off by a stop. For every person."""
    pool, data_dir = app.state.store.pool, app.state.data_dir
    gone = 0
    for tenant in await pool.provisioner.known_tenants() if pool.enforced else (None,):
        with tenancy.tenant_scope(tenant) if tenant else tenancy.system_scope():
            place = folder(data_dir)
            files = await asyncio.to_thread(lambda p=place: [(f, f.stat().st_mtime) for f in p.iterdir()] if p.is_dir() else [])
            old = [f for f, at in files if at < (now or time.time()) - LEFT_OVER_S]
            if old:
                async with pool.connection() as conn:
                    rows = await (await conn.execute("SELECT uri FROM sources WHERE digest IS NOT NULL")).fetchall()
                known = {uri.removeprefix("kept:") for (uri,) in rows}
                for f in old:
                    if f.name not in known:
                        f.unlink(missing_ok=True)
                        gone += 1
    if gone:
        log.info("kept files: %d without a source were removed", gone)
    return gone
