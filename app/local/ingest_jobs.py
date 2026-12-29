"""Background ingestion worker for sources.

Processes queued sources asynchronously, updates status, publishes events.
"""

import asyncio
import logging
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

from voxscribe.knowledge import ingest_path, scan_folder

from app.local import events, kept_files, tenancy
from app.local.pg_sync_index import PostgresKnowledgeIndexSync, SourceBoundIndex
from app.local.store_sources import SourceStore
from app.local.usage.features import doing

log = logging.getLogger(__name__)


class IngestionWorker:
    """Background worker for ingesting sources."""

    def __init__(self, store_pool, database_url: str, embedder, num_workers: int = 2, data_dir: Path | None = None):
        self.store_pool = store_pool
        self.data_dir = data_dir or Path()          # where the files are that the engine keeps itself
        self.database_url = database_url
        self.knowledge_index = PostgresKnowledgeIndexSync(database_url, getattr(store_pool, "base_schema", None))
        self.embedder = embedder
        self.num_workers = num_workers
        self.queue: asyncio.Queue = asyncio.Queue()
        self.running = False
        self.executor = ThreadPoolExecutor(max_workers=num_workers)

    async def start(self):
        """Start the worker pool, and take up what a stop left waiting or half read."""
        self.running = True
        # Start a single monitor task that processes the queue
        self.monitor_task = asyncio.create_task(self._monitor_queue())
        try:
            await self._take_up()
        except Exception as e:  # noqa: BLE001 - the engine starts all the same
            log.warning("ingestion: what was left waiting could not be taken up error=%s", type(e).__name__)

    async def stop(self):
        """Finish the one that is being read. The others wait in the database for the next start: waiting for all of them
        here would keep the engine from ending."""
        self.running = False
        await self.queue.put(None)          # wakes a worker that has nothing to do
        await self.monitor_task
        self.executor.shutdown(wait=True)

    async def _take_up(self):
        pool = self.store_pool
        for tenant in await pool.provisioner.known_tenants() if pool.enforced else (None,):
            with tenancy.tenant_scope(tenant) if tenant else nullcontext():
                kinds = ["file", "folder"]
                if await SourceStore(pool).get_privacy_mode() == "connectors":
                    kinds.append("url")
                async with pool.connection() as conn:
                    waiting = await (await conn.execute("SELECT id FROM sources WHERE status IN ('queued', 'indexing') AND parent_id IS NULL"
                                                        " AND kind = ANY(%s) ORDER BY created_at", (kinds,))).fetchall()
                for (source_id,) in waiting:
                    await self.queue_source(source_id)

    async def queue_source(self, source_id: str):
        """Queue a source for ingestion. The queue is shared by everyone, so each item remembers whose it is."""
        await self.queue.put((tenancy.current(), source_id))

    async def _monitor_queue(self):
        """Monitor queue and dispatch tasks to executor."""
        while self.running:
            try:
                item = await asyncio.wait_for(self.queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            if item is None:
                continue
            scope, source_id = item

            try:
                # This task was started at startup, with no tenant. Work on the item inside its owner's scope.
                with doing("reading"), tenancy.tenant_scope(scope) if scope is not None else nullcontext():
                    await self._ingest_source(source_id)
            finally:
                self.queue.task_done()

    async def _ingest_source(self, source_id: str):
        """Ingest a single source."""
        store = SourceStore(self.store_pool)

        try:
            source = await store.get_source(source_id)
            if not source:
                return

            # Mark as indexing
            await store.update_source_status(source_id, "indexing", error=None)
            source = await store.get_source(source_id)
            events.publish("source.update", source.model_dump(exclude_none=True))

            # Ingest the source in thread pool
            if source.kind == "file":
                path = kept_files.where(self.data_dir, source.uri)
                _source_id, chunk_count = await asyncio.to_thread(
                    ingest_path,
                    SourceBoundIndex(self.knowledge_index, source_id),
                    self.embedder,
                    path,
                )
                if not chunk_count and kept_files.is_kept(source.uri):
                    raise ValueError(kept_files.NO_TEXT)        # "ready" with nothing in it would be a promise nobody can keep
                await store.update_source_chunk_count(source_id, chunk_count)

            elif source.kind == "url":
                # A web page: fetched (with the same safety checks as everywhere: no private addresses, size and type
                # limits), then indexed like a file. Before this a web page was accepted, marked ready and never read.
                from app.local.url_fetcher import fetch_url

                page_text = await fetch_url(source.uri)
                if not page_text or not page_text.strip():
                    raise ValueError("the page has no text to index")
                with tempfile.TemporaryDirectory() as tmp:
                    page = Path(tmp) / "page.txt"
                    page.write_text(page_text, encoding="utf-8")
                    _source_id, chunk_count = await asyncio.to_thread(
                        ingest_path,
                        SourceBoundIndex(self.knowledge_index, source_id),
                        self.embedder,
                        page,
                    )
                await store.update_source_chunk_count(source_id, chunk_count)

            elif source.kind == "folder":
                path = Path(source.uri)
                files = scan_folder(path)
                total_chunks = 0

                for file_path in files:
                    child_id = await store.find_child_id(source_id, str(file_path))
                    if child_id is None:
                        child_id = str(uuid.uuid4())
                        await store.create_source(
                            source_id=child_id,
                            kind="file",
                            uri=str(file_path),
                            name=file_path.name,
                            mime=None,
                            parent_id=source_id,
                        )
                    try:
                        await store.update_source_status(child_id, "indexing")
                        _unused, chunk_count = await asyncio.to_thread(
                            ingest_path,
                            SourceBoundIndex(self.knowledge_index, child_id),
                            self.embedder,
                            file_path,
                        )
                        await store.update_source_chunk_count(child_id, chunk_count)
                        await store.update_source_status(child_id, "ready")
                        total_chunks += chunk_count
                    except Exception as e:
                        log.error(f"Failed to ingest {file_path}: {e}", exc_info=True)
                        await store.update_source_status(child_id, "error", error=str(e))
                    child_source = await store.get_source(child_id)
                    events.publish("source.update", child_source.model_dump(exclude_none=True))

                await store.update_source_chunk_count(source_id, total_chunks)

            # Mark as ready
            await store.update_source_status(source_id, "ready", error=None)
            source = await store.get_source(source_id)
            if source is None:
                return
            events.publish("source.update", source.model_dump(exclude_none=True))

        except Exception as e:
            error_msg = str(e)
            source = await store.get_source(source_id)
            if source is None:                      # removed, or erased, while it was read
                return
            if kept_files.is_kept(source.uri) and error_msg != kept_files.NO_TEXT:
                log.warning("ingestion: a kept file could not be read source=%s error=%s", source_id, type(e).__name__)
                error_msg = kept_files.NOT_READ     # the pipeline's own words can hold a path of this machine
            await store.update_source_status(source_id, "error", error=error_msg)
            source = await store.get_source(source_id)
            if source is not None:
                events.publish("source.update", source.model_dump(exclude_none=True))
