"""Files sent to the engine by an app on another machine: what is taken, where it lies, and that it goes when it should."""
from __future__ import annotations

import asyncio
import io
import os
import stat
import tarfile
import time
import zipfile

import pytest
from pypdf import PdfWriter

from app.local import file_kinds, kept_files, tenancy
from app.local.kept_files import Uploads, folder, shown_name, where
from app.local.store_sources import SourceStore
from tests import test_tenancy
from tests.ask.conftest import fetch
from tests.test_client_turns import engine

keys, tenant_engine = test_tenancy.keys, test_tenancy.tenant_engine
WORDS = b"The lamp of the Orran light burns colza oil. The keeper trims the wick at midnight."
ERASE = {"X-Confirm": "delete-all"}


@pytest.fixture
async def running(throwaway_schema):
    async with engine(throwaway_schema) as (app, http):
        yield app, http


async def send(http, data, name: str = "lamp.txt", headers=None):
    return await http.post("/v1/sources/upload", content=data, headers={"X-File-Name": name, **(headers or {})})


async def read(http, key: str, headers=None) -> dict:
    """The source once the engine has done with it."""
    for _ in range(200):
        source = (await http.get(f"/v1/sources/{key}", headers=headers or {})).json()
        if source["status"] in ("ready", "error"):
            return source
        await asyncio.sleep(0.05)
    raise AssertionError("the file was never read")


def files(app) -> list[str]:
    place = folder(app.state.data_dir)
    return sorted(f.name for f in place.iterdir()) if place.is_dir() else []


def office(*parts: str, words: str = "<w:t>The keeper trims the wick.</w:t>") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for part in parts:
            z.writestr(part, words)
    return out.getvalue()


# ── taken in ─────────────────────────────────────────────────────────────────


async def test_a_file_is_kept_under_a_name_of_ours_and_read(running):
    app, http = running
    r = await send(http, WORDS, "Lamp%20and%20wick.txt")
    assert r.status_code == 201, r.text
    source = r.json()["source"]
    assert source["name"] == "Lamp and wick.txt" and r.json()["already"] is False
    assert files(app) == [f"{source['id']}.txt"]
    place = where(app.state.data_dir, source["uri"])
    assert place.read_bytes() == WORDS and stat.S_IMODE(os.stat(place).st_mode) == 0o600
    assert str(app.state.data_dir) not in r.text                # no path of the engine's machine
    done = await read(http, source["id"])
    assert done["status"] == "ready" and done["chunkCount"] == 1


async def test_the_same_file_twice_is_one_source(running):
    app, http = running
    first = (await send(http, WORDS, "a.txt")).json()["source"]
    again = await send(http, WORDS, "another name.txt")
    assert again.status_code == 200 and again.json()["already"] is True and again.json()["source"]["id"] == first["id"]
    both = await asyncio.gather(*(send(http, b"The bell is rung by hand.", f"{n}.txt") for n in range(3)))
    assert len({r.json()["source"]["id"] for r in both}) == 1
    assert len(files(app)) == 2


@pytest.mark.parametrize("name, shown", [
    ("../../etc/passwd", "passwd"), ("C:\\Users\\x\\plan.txt", "plan.txt"), ("a\nb\x00c.txt", "a b c.txt"),
    ("invoice\u202egpj.txt", "invoice gpj.txt"), ("  ..  ", "File"), ("", "File"), ("x" * 400 + ".txt", "x" * 196 + ".txt"),
])
async def test_a_name_is_shown_and_is_never_a_path(running, name, shown):
    app, http = running
    assert shown_name(name) == shown
    from urllib.parse import quote
    source = (await send(http, WORDS, quote(name))).json()["source"]
    assert source["name"] == shown and files(app) == [f"{source['id']}.txt"]


@pytest.mark.parametrize("uri", ["kept:../../../etc/passwd", "kept:a.txt", "kept:/etc/passwd"])
def test_a_kept_address_never_leads_out_of_the_folder(tmp_path, uri):
    assert not kept_files.is_kept(uri)
    kept_files.remove(tmp_path, uri)                # and nothing is removed by it
    assert not str(where(tmp_path, "kept:00000000-0000-0000-0000-000000000000.txt")).count("..")


# ── what it is, by its content ───────────────────────────────────────────────


@pytest.mark.parametrize("data, name, ending", [
    (WORDS, "photo.png", ".txt"), (b"# Lamp\n\nOil", "notes.md", ".md"), (b"a,b\n1,2", "t.csv", ".csv"),
    (b"<!DOCTYPE html><p>Oil</p>", "report.pdf", ".html"), (office("word/document.xml"), "x.zip", ".docx"),
    (office("xl/workbook.xml"), "x.docx", ".xlsx"), ("Öl für die Lampe".encode("utf-16"), "a.txt", ".txt"), ("caf\xe9".encode("cp1252"), "a.txt", ".txt"),
])
def test_a_file_is_what_is_in_it(tmp_path, data, name, ending):
    path = tmp_path / "x"
    path.write_bytes(data)
    assert file_kinds.kind_of(path, name) == ending
    if ending in (".txt", ".md", ".csv", ".html"):
        path.read_text(encoding="utf-8")            # which is all the pipeline reads


@pytest.mark.parametrize("data, name, code, status", [
    (b"\x89PNG\r\n\x1a\n" + b"0" * 50, "notes.txt", "file_picture", 415), (b"\xff\xd8\xff\xe0", "scan.pdf", "file_picture", 415),
    (b"MZ\x90\x00\x03\x00\x00\x00", "report.pdf", "file_kind", 415), (b"\xcf\xfa\xed\xfe\x07", "a.txt", "file_kind", 415),
    (b"{\\rtf1 words}", "a.txt", "file_kind", 415), (office("evil.exe"), "a.docx", "file_kind", 415),
    (office("word/document.xml")[:60], "a.docx", "file_damaged", 400), (b"", "a.txt", "file_empty", 400), (b" \n ", "a.txt", "file_empty", 400),
])
async def test_what_cannot_be_read_is_refused_and_not_kept(running, data, name, code, status):
    app, http = running
    r = await send(http, data, name)
    assert (r.status_code, r.json()["error"]) == (status, code)
    assert name not in r.text and files(app) == []
    assert (await http.get("/v1/sources")).json()["items"] == []


async def test_a_small_file_that_unpacks_to_a_large_one_is_refused(running, monkeypatch):
    monkeypatch.setattr(file_kinds, "MOST_UNPACKED_BYTES", 100_000)
    r = await send(running[1], office("word/document.xml", words="a" * 200_000), "small.docx")
    assert r.status_code == 413 and r.json()["error"] == "file_too_large"


async def test_a_pdf_without_words_is_told_and_not_called_ready(running):
    app, http = running
    out = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    writer.write(out)
    done = await read(http, (await send(http, out.getvalue(), "scan.pdf")).json()["source"]["id"])
    assert (done["status"], done["error"]) == ("error", kept_files.NO_TEXT)
    cut = await read(http, (await send(http, b"%PDF-1.7\n1 0 obj", "half.pdf")).json()["source"]["id"])
    assert cut["status"] == "error" and str(app.state.data_dir) not in cut["error"]


async def test_one_that_could_not_be_read_gets_another_try_when_it_is_sent_again(running, monkeypatch):
    from app.local import ingest_jobs
    app, http = running
    real = ingest_jobs.ingest_path

    def broken(*_a, **_k):
        raise RuntimeError(f"cannot open {app.state.data_dir}/secret")
    monkeypatch.setattr(ingest_jobs, "ingest_path", broken)
    key = (await send(http, WORDS)).json()["source"]["id"]
    assert (await read(http, key))["error"] == kept_files.NOT_READ       # without the path in the exception
    monkeypatch.setattr(ingest_jobs, "ingest_path", real)
    assert (await send(http, WORDS)).json()["source"]["status"] == "queued"
    assert (await read(http, key))["status"] == "ready"


# ── limits ───────────────────────────────────────────────────────────────────


async def test_too_large_is_refused_before_and_while_it_comes(running):
    app, http = running
    app.state.settings.max_upload_bytes = 1000
    before = await send(http, b"a" * 1001)
    assert before.status_code == 413 and before.json() == {"error": "file_too_large", "detail": "the file is larger than 1000 bytes", "most": 1000}
    asked = 0

    async def endless():                    # a sender that does not say how much comes
        nonlocal asked
        while True:
            asked += 1
            yield b"a" * 400
    assert (await send(http, endless())).status_code == 413
    assert asked <= 4 and files(app) == []


async def test_a_text_may_be_shorter_than_a_pdf(running, monkeypatch):
    monkeypatch.setattr(file_kinds, "MOST_TEXT_BYTES", 50)
    r = await send(running[1], WORDS)
    assert r.status_code == 413 and r.json()["most"] == 50


async def test_one_that_is_cut_off_is_not_kept(running):
    app, _ = running

    async def half():
        yield WORDS[:20]
    with pytest.raises(Exception) as refused:
        await Uploads.of(app).keep("a.txt", half(), len(WORDS))
    assert refused.value.code == "file_cut_off" and files(app) == []


async def test_only_so_many_come_in_at_once(running):
    app, http = running
    go = asyncio.Event()

    async def slow():
        yield b"Words. "
        await go.wait()
        yield os.urandom(4).hex().encode()
    waiting = [asyncio.create_task(send(http, slow())) for _ in range(kept_files.AT_ONCE)]
    await asyncio.sleep(0.2)
    assert (await send(http, WORDS)).json()["error"] == "too_many_uploads"
    go.set()
    assert {r.status_code for r in await asyncio.gather(*waiting)} == {201}
    assert (await send(http, WORDS)).status_code == 201


async def test_a_full_disk_is_told(running, monkeypatch):
    app, http = running

    def full(*_):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(kept_files.os, "replace", full)
    r = await send(http, WORDS)
    assert r.status_code == 507 and r.json()["error"] == "storage_full" and files(app) == []


# ── until it is removed ──────────────────────────────────────────────────────


async def test_removing_the_source_removes_the_file(running):
    app, http = running
    key = (await send(http, WORDS)).json()["source"]["id"]
    await read(http, key)
    assert (await http.delete(f"/v1/sources/{key}")).status_code == 204
    assert files(app) == [] and await fetch(app, "SELECT 1 FROM source_chunks") == []
    assert (await send(http, WORDS)).status_code == 201         # it can be added again


async def test_a_file_the_person_keeps_elsewhere_is_never_removed(running, tmp_path):
    _, http = running
    own = tmp_path / "own.txt"
    own.write_bytes(WORDS)
    key = (await http.post("/v1/sources", json={"kind": "file", "uri": str(own)})).json()["id"]
    await http.delete(f"/v1/sources/{key}")
    assert own.exists()


async def test_one_that_is_removed_while_it_is_read_does_not_stop_the_reader(running, monkeypatch):
    from app.local import ingest_jobs
    app, http = running
    real, began = ingest_jobs.ingest_path, asyncio.Event()
    loop = asyncio.get_running_loop()

    def slow(*a, **k):
        loop.call_soon_threadsafe(began.set)
        time.sleep(0.3)
        return real(*a, **k)
    monkeypatch.setattr(ingest_jobs, "ingest_path", slow)
    key = (await send(http, WORDS)).json()["source"]["id"]
    await asyncio.wait_for(began.wait(), 5)
    await http.delete(f"/v1/sources/{key}")
    monkeypatch.setattr(ingest_jobs, "ingest_path", real)
    assert (await read(http, (await send(http, b"The next file is read all the same.")).json()["source"]["id"]))["status"] == "ready"


async def test_what_a_stop_left_waiting_is_read_after_the_next_start(throwaway_schema, throwaway_data_dir):
    from app.local.ingest_jobs import IngestionWorker
    async with engine(throwaway_schema) as (app, http):
        for n in range(3):
            await send(http, f"The wick is trimmed at {n}.".encode())
        await asyncio.wait_for(app.state.ingestion_worker.stop(), 10)       # it does not wait for all of them
        assert (await fetch(app, "SELECT count(*) FROM sources WHERE status = 'queued'"))[0][0] > 0
        old = app.state.ingestion_worker
        app.state.ingestion_worker = IngestionWorker(app.state.store.pool, old.database_url, old.embedder, data_dir=app.state.data_dir)
        await app.state.ingestion_worker.start()
        for (key,) in await fetch(app, "SELECT id FROM sources"):
            assert (await read(http, key))["status"] == "ready"


async def test_what_a_stop_left_behind_is_swept_and_the_rest_stays(running):
    app, http = running
    kept = (await send(http, WORDS)).json()["source"]
    place = folder(app.state.data_dir)
    for name in ("0.part", "00000000-0000-0000-0000-000000000000.pdf"):
        (place / name).write_bytes(b"left")
    assert await kept_files.sweep(app) == 0                     # it may just be coming in
    assert await kept_files.sweep(app, now=time.time() + 2 * kept_files.LEFT_OVER_S) == 2
    assert files(app) == [f"{kept['id']}.txt"]


async def test_an_export_has_the_file_and_an_erase_takes_it(running):
    app, http = running
    source = (await send(http, WORDS, "Lamp.txt")).json()["source"]
    await read(http, source["id"])
    r = await http.get("/v1/data/export", headers={"X-Confirm": "export"})
    with tarfile.open(fileobj=io.BytesIO(r.content)) as tar:
        assert tar.extractfile(f"files/sources/{source['id']}.txt").read() == WORDS
        assert b"Lamp.txt" in tar.extractfile("tables/sources.jsonl").read()
    assert (await http.delete("/v1/data", headers=ERASE)).status_code == 204
    assert files(app) == [] and await fetch(app, "SELECT 1 FROM sources") == []


async def test_an_erase_during_an_upload_leaves_nothing(running):
    app, http = running
    go = asyncio.Event()

    async def slow():
        yield WORDS
        await go.wait()
        yield b" The end."
    coming = asyncio.create_task(send(http, slow(), "secret.txt"))
    while not files(app):
        await asyncio.sleep(0.01)
    assert (await http.delete("/v1/data", headers=ERASE)).status_code == 204
    go.set()
    r = await coming
    assert (r.status_code, r.json()["error"]) == (409, "erased_meanwhile")
    assert files(app) == [] and await fetch(app, "SELECT 1 FROM sources") == []
    assert (await send(http, WORDS)).status_code == 201         # the next one is taken


# ── two people ───────────────────────────────────────────────────────────────


async def test_each_person_has_files_of_their_own(tenant_engine):
    http, app, as_user = tenant_engine
    ana, ben = as_user("files-ana"), as_user("files-ben")
    hers = (await send(http, WORDS, "ana.txt", ana)).json()["source"]
    his = (await send(http, WORDS, "ben.txt", ben)).json()
    assert his["already"] is False and his["source"]["id"] != hers["id"] and his["source"]["name"] == "ben.txt"
    assert (await http.get(f"/v1/sources/{hers['id']}", headers=ben)).status_code == 404
    assert (await http.delete(f"/v1/sources/{hers['id']}", headers=ben)).status_code == 404
    with tenancy.tenant_scope(tenancy.tenant_key("files-ana")):
        place = where(app.state.data_dir, hers["uri"])
        assert place.is_file()
    assert (await http.delete("/v1/data", headers={**ben, **ERASE})).status_code == 204
    assert place.is_file() and (await read(http, hers["id"], ana))["status"] == "ready"
    assert (await http.delete("/v1/data", headers={**ana, **ERASE})).status_code == 204
    assert not place.exists()


async def test_nobody_else_and_no_other_product_can_send_one(tenant_engine, monkeypatch):
    http, app, as_user = tenant_engine
    assert (await send(http, WORDS)).status_code == 401
    monkeypatch.setattr("app.local.routers.ask.product_mode", lambda _app: "classroom")
    assert (await send(http, WORDS, headers=as_user("files-cy"))).json()["error"] == "mode_not_allowed"


async def test_the_files_go_with_the_history_into_an_account(tmp_path):
    from scripts.adopt_history import copy_files
    shared = kept_files.tenant_files_dir(tmp_path, None) / "sources"
    shared.mkdir(parents=True)
    (shared / "a.txt").write_bytes(WORDS)
    assert copy_files(tmp_path, "someone") == 1
    assert (kept_files.tenant_files_dir(tmp_path, tenancy.tenant_key("someone")) / "sources" / "a.txt").read_bytes() == WORDS
    assert (shared / "a.txt").exists()


async def test_nothing_of_a_file_is_logged(running, caplog):
    caplog.set_level("DEBUG")
    await read(running[1], (await send(running[1], WORDS, "marker-name.txt")).json()["source"]["id"])
    assert "marker-name" not in caplog.text and "colza" not in caplog.text


async def test_a_size_is_known_in_a_project(running):
    app, http = running
    key = (await send(http, WORDS)).json()["source"]["id"]
    project = (await http.post("/v1/projects", json={"name": "Lamp"})).json()["id"]
    r = await http.post(f"/v1/projects/{project}/context", json={"kind": "file", "id": key})
    assert r.json()["items"][0]["bytes"] == len(WORDS)
    assert await SourceStore(app.state.store.pool).by_digest("none") is None
