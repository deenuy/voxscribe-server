"""A file from the person's own machine (app/local/kept_files.py).

    POST /v1/sources/upload     the body is the file itself. 201 with its source, or 200 when the same file is kept already

The name comes in the header `X-File-Name`, percent-encoded: an address ends up in logs. It is shown and never used as a
path, and what the file is, is told by its content. It is read in the background like every other source: `source.update`
and GET /v1/sources/{id} say when it is `ready`. DELETE /v1/sources/{id} removes the source and the file.

Codes: file_too_large, file_kind, file_picture, file_empty, file_damaged, file_locked, file_cut_off, too_many_uploads,
storage_full, erased_meanwhile. For the personal and the IdeaScribe product, as Ask is.
"""
from __future__ import annotations

import logging
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel
from starlette.requests import ClientDisconnect

from app.local import events
from app.local.errors import EngineError
from app.local.kept_files import Uploads
from app.local.models import Source
from app.local.routers._control import may_change
from app.local.routers.ask import in_this_product
from app.local.store_sources import SourceStore

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/sources", tags=["sources"], dependencies=[Depends(in_this_product), Depends(may_change)])


class KeptFile(BaseModel):
    source: Source
    already: bool                   # the same file was kept before, perhaps under another name


@router.post("/upload", status_code=201, response_model=KeptFile, response_model_exclude_none=True)
async def upload(request: Request, response: Response, x_file_name: str = Header("", max_length=2000)) -> KeptFile:
    said = request.headers.get("content-length", "")
    try:
        source, already = await Uploads.of(request.app).keep(unquote(x_file_name), request.stream(), int(said) if said.isdecimal() else None)
    except ClientDisconnect:
        raise EngineError("file_cut_off", "the file did not arrive whole", 400) from None
    if already:
        response.status_code = 200
    if not already or source.status == "error":         # one that could not be read before gets another try
        store = SourceStore(request.app.state.store.pool)
        if already:
            await store.update_source_status(source.id, "queued", error=None)
            source = await store.get_source(source.id)
        events.publish("source.update", source.model_dump(exclude_none=True))
        await request.app.state.ingestion_worker.queue_source(source.id)
    log.info("upload: kept source=%s kind=%s already=%s", source.id, source.uri.rpartition(".")[2], already)
    return KeptFile(source=source, already=already)
