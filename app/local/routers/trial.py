"""A place for trying things, apart from the person's own data.

    X-VoxScribe-Trial: 1        on a request to one of PATHS: it works on a schema of its own in the same database. What is asked, said and
                                remembered there never stands in the person's history or memory, and nothing of theirs is read
    DELETE /v1/trial            all of it is gone

The token is needed as for any request. Only where one person uses the engine; with an identity service nobody has a trial. The
schema is made at the first such request, which therefore takes some seconds. Nothing in it is ever due: no reminder, check-in or upkeep
looks there. What does not depend on a person is shared: the models, the network, and the key and the limit of Google Maps.
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Request, Response

from app.local import tenancy
from app.local.memory_store import profile, uses
from app.local.turns.client_sessions import client_sessions

log = logging.getLogger("app.local.trial")
router = APIRouter(prefix="/v1/trial", tags=["trial"])


@router.delete("", status_code=204)
async def end_trial(request: Request) -> Response:
    """Ends the conversations of the trial and drops its schema. The person's own data is another schema and is not touched."""
    app = request.app
    sessions, pool = client_sessions(app), app.state.store.pool
    for s in [s for s in sessions._open.values() if s.context.tenant == tenancy.TRIAL]:
        sessions._end(s, "the trial is over")
    if jobs := list(sessions._jobs):
        await asyncio.wait(jobs, timeout=10)
    with tenancy.tenant_scope(tenancy.TRIAL):
        profile.drop()                      # what the engine holds of it goes as well
        uses.forget(tenancy.TRIAL)
    pool.trial_open = False                 # work that is still under way does not make it again
    await pool.provisioner.drop(tenancy.TRIAL)
    log.info("trial: dropped")
    return Response(status_code=204)
