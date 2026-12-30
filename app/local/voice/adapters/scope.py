"""Session scope over the engine's tenancy: where a voice session meets a tenant's schema.

The host knows a session has a binding and that a scope is entered for it; it does not know
what a tenant is. This adapter does, and it is the only voice module that does:

  TenantSessionScope   what the host enters. While armed and for the length of a session it
                       holds the binding's tenant in scope (tenancy.tenant_scope), so the pool
                       selects that tenant's schema on every borrow and the tasks the session
                       starts inherit it. With isolation on and no tenant it refuses, by name
  scoped_pool()        the one way voice code reaches the engine's connection pool. With
                       isolation on it hands the pool out only inside a tenant's scope, and
                       only the session's own tenant when a session is in scope
  profile_version()    a fingerprint of the product profile combined with the tenant's row
                       revision, recorded on the session row. Every successful PATCH and every
                       reset moves the revision forward, so the stamp changes whenever a field
                       that takes effect changes
  prepare()            reads the tenant's row once as a session opens and hands the session
                       its SessionSettings: voice, speed, assistant name, persona label, system
                       prompt (empty in restricted modes) and end phrases

Also provides DB helpers for the assistant profile table (migration 022):
  load_profile_for_request()   router GET -- load from DB, populate store cache
  save_profile_for_request()   router PATCH -- validate, write to DB, return updated view
  reset_profile_for_request()  router POST reset -- write the defaults at the next revision

With isolation off (no identity configured) there is no tenant: nothing is entered and nothing
is refused, as before.
"""
from __future__ import annotations

import contextlib
import copy
import dataclasses
import hashlib
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from app.local import assembled, tenancy
from app.local.moods import service as moods
from app.local.notes import lately as notes
from app.local.personal_style import store as personal_style
from app.local.voice.host import (
    SessionBinding,
    SessionScope,
    SessionSettings,
    SessionTenantRequiredError,
    current_session,
)

if TYPE_CHECKING:  # for annotations only: the module imports this lazily at run time
    from app.local.voice.profile_store import AssistantConfig

log = logging.getLogger("app.local.voice.adapters.scope")

LOCAL_DEVICE = "local"      # the engine's own audio devices, when no device id is configured
_FINGERPRINT_CHARS = 12


def _pool(app):
    return app.state.store.pool


def isolation_enforced(app) -> bool:
    store = getattr(app.state, "store", None)     # an app with no store has nothing to isolate
    return bool(getattr(getattr(store, "pool", None), "enforced", False))


def scoped_pool(app):
    """The engine's connection pool, for voice code. Call it at each use, not once.

    With isolation on, voice data is always some tenant's: outside a tenant's scope (none, or
    platform work) this raises instead of letting a write reach the shared schema, and inside a
    session it must be that session's tenant."""
    pool = _pool(app)
    if not getattr(pool, "enforced", False):
        return pool
    tenant = tenancy.current_tenant()
    if tenant is None:
        raise tenancy.TenantRequiredError("voice: no tenant in scope: refusing to touch the database")
    session = current_session()
    if session is not None and session.tenant != tenant:
        raise tenancy.TenantRequiredError("voice: the tenant in scope is not the session's")
    return pool


def profile_version(profile) -> str:
    """Which product profile a session ran under: mode + fingerprint of its content."""
    if profile is None:
        return ""
    content = dataclasses.asdict(profile) if dataclasses.is_dataclass(profile) else vars(profile)
    digest = hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode("utf-8"))
    return f"{getattr(profile, 'mode', 'unknown')}@{digest.hexdigest()[:_FINGERPRINT_CHARS]}"


# ---- assistant profile DB helpers (migration 022) ----------------------------

_DEFAULT_END_PHRASES = "goodbye,stop listening"


def _end_phrases_to_db(phrases: tuple[str, ...]) -> str:
    return ",".join(phrases)


def _end_phrases_from_db(text: str) -> tuple[str, ...]:
    return tuple(p for p in text.split(",") if p)


async def _load_profile_row(conn):
    """Read the singleton row from assistant_profiles. Returns the row tuple or None."""
    cur = await conn.execute(
        "SELECT name, wake_phrase, end_phrases, voice_id, speed, "
        "system_prompt, persona_label, revision, caramel_voice_id "
        "FROM assistant_profiles LIMIT 1"
    )
    return await cur.fetchone()


async def _upsert_profile_row(conn, cfg, revision: int) -> None:
    """Insert or update the singleton row."""
    await conn.execute(
        "INSERT INTO assistant_profiles "
        "(singleton, name, wake_phrase, end_phrases, voice_id, speed, "
        " system_prompt, persona_label, revision, caramel_voice_id, updated_at) "
        "VALUES (TRUE, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (singleton) DO UPDATE SET "
        "  name = EXCLUDED.name, "
        "  wake_phrase = EXCLUDED.wake_phrase, "
        "  end_phrases = EXCLUDED.end_phrases, "
        "  voice_id = EXCLUDED.voice_id, "
        "  caramel_voice_id = EXCLUDED.caramel_voice_id, "
        "  speed = EXCLUDED.speed, "
        "  system_prompt = EXCLUDED.system_prompt, "
        "  persona_label = EXCLUDED.persona_label, "
        "  revision = EXCLUDED.revision, "
        "  updated_at = EXCLUDED.updated_at",
        (cfg.name, cfg.wake_phrase, _end_phrases_to_db(cfg.end_phrases),
         cfg.voice_id, cfg.speed, cfg.system_prompt, cfg.persona_label,
         revision, cfg.caramel_voice_id, datetime.now(UTC)),
    )


def _row_to_config(row, startup, product_profile=None) -> tuple[AssistantConfig, int]:
    """Convert a DB row to (AssistantConfig, revision). Falls back to startup defaults.

    This is where a stored row becomes a config, so the product clamp and the speed range run
    here: whatever the row holds (written under another product mode, or by hand), what a
    session or a response gets from it is inside the loaded product's limits."""
    from app.local.voice.profile_store import AssistantConfig, apply_product_clamp

    if row is None:
        return (apply_product_clamp(copy.deepcopy(startup), product_profile), 0)

    # The Caramel voice is the last column, added by migration 027; a row read without it has
    # none chosen.
    name, wake_phrase, end_phrases_str, voice_id, speed, system_prompt, persona_label, \
        revision = row[:8]
    caramel_voice_id = row[8] if len(row) > 8 else ""
    cfg = AssistantConfig(
        name=name,
        wake_phrase=wake_phrase,
        # An empty column is a list the person emptied, not a missing value.
        end_phrases=_end_phrases_from_db(
            _DEFAULT_END_PHRASES if end_phrases_str is None else end_phrases_str),
        voice_id=voice_id or "",
        caramel_voice_id=caramel_voice_id or "",
        speed=float(speed),
        system_prompt=system_prompt or "",
        persona_label=persona_label or "assistant",
    )
    return (apply_product_clamp(cfg, product_profile), int(revision))


async def load_profile_for_request(app, tenant: str | None):
    """Load the assistant profile from DB into the store cache; return the view.

    Called by the assistant router's GET handler. tenant is the caller's tenant key
    (or None with isolation off).  The DB table is in the tenant's schema (or shared).
    With no pool available (unit tests) falls back to the in-memory store.
    """
    from app.local.voice.profile_store import _ProfileView

    store = getattr(getattr(app, "state", None), "profile_store", None)
    if store is None:
        from app.local.voice.profile_store import AssistantConfig
        return _ProfileView(AssistantConfig())

    pool = getattr(getattr(getattr(app, "state", None), "store", None), "pool", None)
    if pool is None:
        return store.get(tenant)

    if tenant is not None:
        with tenancy.tenant_scope(tenant):
            async with pool.connection() as conn:
                row = await _load_profile_row(conn)
    else:
        async with pool.connection() as conn:
            row = await _load_profile_row(conn)

    cfg, revision = _row_to_config(row, store.startup, getattr(app.state, "profile", None))
    store.set_config(tenant, cfg, revision)
    return _ProfileView(copy.deepcopy(cfg))


async def save_profile_for_request(app, partial: dict, tenant: str | None):
    """Validate and persist a profile patch; update the cache; return the updated view.

    Product-profile limits: the row is clamped as it is loaded (_row_to_config) and the store's
    patch() applies the clamp again to the merged config before it is written. Before either,
    check_patch() refuses by name a change to a field that is fixed (AssistantFieldFixedError).
    The returned view's `changed` names the fields this patch changed.
    """
    from app.local.voice.profile_store import _ProfileView, check_patch

    store = getattr(getattr(app, "state", None), "profile_store", None)
    if store is None:
        raise RuntimeError("profile store not initialised")

    product_profile = getattr(getattr(app, "state", None), "profile", None)
    check_patch(partial, product_profile)
    pool = getattr(getattr(getattr(app, "state", None), "store", None), "pool", None)
    if pool is None:
        return store.patch(partial, tenant=tenant, product_profile=product_profile)

    # Validate and apply patch in-memory first (raises ProfileValidationError on bad input).
    # We do this before touching the DB so an invalid request never writes.
    await load_profile_for_request(app, tenant)
    new_view = store.patch(partial, tenant=tenant,
                           product_profile=product_profile)
    new_cfg = new_view.assistant
    new_revision = store.revision(tenant)

    if tenant is not None:
        with tenancy.tenant_scope(tenant):
            async with pool.connection() as conn:
                await _upsert_profile_row(conn, new_cfg, new_revision)
    else:
        async with pool.connection() as conn:
            await _upsert_profile_row(conn, new_cfg, new_revision)

    return _ProfileView(copy.deepcopy(new_cfg), new_view.changed)


async def reset_profile_for_request(app, tenant: str | None):
    """Put the tenant's profile back to the product defaults; return the defaults view.

    The row is kept and written with the defaults at the next revision, not deleted: a deleted
    row starts again at revision 0, and the next patch would then stamp sessions with a
    revision an earlier, different profile already used."""
    from app.local.voice.profile_store import _ProfileView, apply_product_clamp

    store = getattr(getattr(app, "state", None), "profile_store", None)
    if store is None:
        from app.local.voice.profile_store import AssistantConfig
        return _ProfileView(AssistantConfig())

    pool = getattr(getattr(getattr(app, "state", None), "store", None), "pool", None)
    if pool is None:
        return store.reset(tenant=tenant)

    await load_profile_for_request(app, tenant)
    defaults = apply_product_clamp(store.startup, getattr(app.state, "profile", None))
    revision = store.revision(tenant) + 1
    if tenant is not None:
        with tenancy.tenant_scope(tenant):
            async with pool.connection() as conn:
                await _upsert_profile_row(conn, defaults, revision)
    else:
        async with pool.connection() as conn:
            await _upsert_profile_row(conn, defaults, revision)

    store.set_config(tenant, defaults, revision)
    return _ProfileView(copy.deepcopy(defaults))


def drop_cached_profile(app, tenant: str | None) -> None:
    """Forget the assistant profile cached for a tenant, for the erase path: the row is gone
    with the tenant's data, and the cache must not hand the old values to the next session.
    The next read loads the row again, or the product defaults. Touches no database."""
    store = getattr(getattr(app, "state", None), "profile_store", None)
    if store is not None:
        store.reset(tenant=tenant)


# ---- tenant session scope ----------------------------------------------------


def _session_settings(cfg: AssistantConfig, revision: int, app=None) -> SessionSettings:
    """What a session takes from a clamped config (scope._row_to_config or the store).

    With app given, the voice handed to the session is the one the ACTIVE provider speaks.
    active_provider(settings) in voice_provider.py is the single authority: it returns
    'caramel' only when Caramel is confirmed running, never when it fell back to Kokoro.
    - Kokoro active (or Caramel requested but Kokoro is speaking): cfg.voice_id.
    - Caramel active: cfg.caramel_voice_id when set, else the config default for Caramel.
    The speed is always cfg.speed regardless of provider; Caramel ignores it at synthesis time.
    """
    voice_id = cfg.voice_id
    if app is not None:
        settings = getattr(getattr(app, "state", None), "settings", None)
        if settings is not None:
            from app.local.voice.voice_provider import active_provider as _active
            if _active(settings) == "caramel":
                # Use the tenant's stored Caramel choice, or the config default.
                caramel_default = (getattr(settings, "caramel_voice", "caramel-2-female")
                                   or "caramel-2-female")
                voice_id = cfg.caramel_voice_id or caramel_default
    return SessionSettings(voice_id=voice_id, speed=cfg.speed, revision=revision,
                           assistant_name=cfg.name, persona_label=cfg.persona_label,
                           system_prompt=cfg.system_prompt,
                           end_phrases=tuple(cfg.end_phrases))


class TenantSessionScope(SessionScope):
    def __init__(self, app) -> None:
        self._app = app

    @property
    def tenant_required(self) -> bool:
        return isolation_enforced(self._app)

    def profile_version(self) -> str:
        """The profile in force: product fingerprint plus the tenant's row revision.

        Sync and fast: the revision was loaded (or confirmed absent) during prepare().
        """
        base = profile_version(getattr(self._app.state, "profile", None))
        store = getattr(self._app.state, "profile_store", None)
        if store is None:
            return base
        tenant = tenancy.current_tenant()
        rev = store.revision(tenant)
        return f"{base}+r{rev}" if rev else base

    async def prepare(self, binding: SessionBinding) -> SessionSettings:
        """Load the tenant's assistant profile from DB before the session opens.

        Returns the session's SessionSettings, read once here and fixed for the session: a
        change saved while it runs applies to the next one. Called once per session open,
        before the tenant scope is entered, so we enter it explicitly here. With no pool
        available (unit tests) falls back to the in-memory store.
        """
        store = getattr(self._app.state, "profile_store", None)
        if store is None:
            return SessionSettings()

        pool = getattr(getattr(getattr(self._app, "state", None), "store", None), "pool", None)
        tenant = binding.tenant

        if pool is None:
            return _session_settings(store.get(tenant).assistant, store.revision(tenant),
                                     self._app)

        if tenant is not None:
            with tenancy.tenant_scope(tenant):
                async with pool.connection() as conn:
                    row = await _load_profile_row(conn)
        else:
            async with pool.connection() as conn:
                row = await _load_profile_row(conn)

        cfg, revision = _row_to_config(row, store.startup,
                                       getattr(self._app.state, "profile", None))
        store.set_config(tenant, cfg, revision)
        with tenancy.tenant_scope(tenant) if tenant is not None else contextlib.nullcontext():
            style = "\n\n".join(filter(None, (await personal_style.told(self._app, voice=True), await assembled.for_voice(self._app), await notes.lately(self._app),
                                               await moods.told(self._app, voice=True))))        # the mood last: it is what may change while the session goes on
            taken = _session_settings(cfg, revision, self._app)
            return dataclasses.replace(taken, style=style, speed=moods.speed(self._app, taken.speed))

    def device_binding(self, tenant: str | None = None) -> SessionBinding:
        """The binding for the engine's own audio devices."""
        state = self._app.state
        return SessionBinding(
            tenant=tenant,
            product=getattr(getattr(state, "profile", None), "mode", "") or "",
            device=getattr(getattr(state, "settings", None), "device_id", "") or LOCAL_DEVICE,
        )

    @contextmanager
    def bound(self, binding: SessionBinding) -> Iterator[None]:
        if binding.tenant is None:
            if self.tenant_required:
                raise SessionTenantRequiredError(
                    "tenant isolation is on and the session has no tenant")
            yield                   # isolation off: the single shared scope, nothing to enter
            return
        with tenancy.tenant_scope(binding.tenant):
            yield
