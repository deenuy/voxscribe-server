"""What the control plane's routes share: who may change something, where runs exist, and page
cursors. Not a router: the engine skips module names that start with an underscore."""
from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime

from fastapi import Request

from app.local.errors import EngineError, InvalidRequestError
from app.local.identity import DEVICE_CONTROL_ROLES, AccessDenied
from app.local.tools.network import product_mode

PERSONAL = "personal"


def has_agents(app) -> bool:
    return product_mode(app) == PERSONAL


def personal_only(request: Request) -> None:
    """A dependency of every agent, run and approval route (VOX-AGT-001 item 5)."""
    if not has_agents(request.app):
        raise EngineError("mode_not_allowed", "agents are not part of this product", 403)


def may_change(request: Request) -> None:
    """A dependency of every route that changes something: a viewer only looks (VOX-PLT-002). With
    isolation off there is one person and nobody to check."""
    identity = getattr(request.state, "identity", None)
    if identity is not None and identity.role not in DEVICE_CONTROL_ROLES:
        raise AccessDenied("role_not_permitted", "this role may look at this but not change it")


def cursor_for(at: datetime, item_id: str) -> str:
    return base64.urlsafe_b64encode(f"{at.isoformat()}|{item_id}".encode()).decode().rstrip("=")


def read_cursor(cursor: str | None) -> tuple[datetime, str] | None:
    if not cursor:
        return None
    try:
        at, _, item_id = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode().partition("|")
        when = datetime.fromisoformat(at)
        if when.tzinfo is None:
            raise ValueError("no offset")
        return when, str(uuid.UUID(item_id))
    except (ValueError, binascii.Error):
        raise InvalidRequestError("cursor: not one this engine gave") from None
