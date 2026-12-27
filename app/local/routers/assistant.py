"""Assistant profile API.

GET  /v1/assistant/profile       -- return the current profile (tenant-aware), with `fields`
                                    (per field: in_effect or fixed) and `limits`
PATCH /v1/assistant/profile      -- merge partial update; returns updated profile and `change`
                                    (what changed, and that it applies to the next session)
POST /v1/assistant/profile/reset -- revert to startup profile
GET  /v1/assistant/voices        -- list available voice IDs for the active provider

Every field either takes effect for the tenant's voice sessions or is fixed (profile_store:
field_states, check_patch). A PATCH that changes a fixed field is refused with 400
assistant_field_fixed and `field`; sending a fixed field's current value is accepted. Nothing a
person typed into a field is logged here.

Provider awareness: the voice list and voice/speed validation depend on which provider is
currently speaking. With Caramel active the list contains only the two Caramel voices and
speed_fixed is True; with Kokoro active (or when Caramel was requested but cannot run here)
the list contains the Kokoro voices and speed_fixed is False.

The profile is persisted in the assistant_profiles table (migration 022), one row per
tenant schema. app.state.profile_store holds the in-memory cache.

With a database pool in app.state.store the router reads and writes through the DB via the
scope adapter helpers (voice/adapters/scope.py). Without a pool (unit tests) it falls back
to the in-memory store. The 422 status codes on validation errors are left as-is (a later
task aligns all validation errors to 400).
"""
from __future__ import annotations

import copy
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.local.errors import EngineError, InvalidRequestError
from app.local.models import (
    AssistantProfilePatchResponse,
    AssistantProfileResponse,
    AssistantVoicesResponse,
)

log = logging.getLogger("app.local.routers.assistant")

router = APIRouter(prefix="/v1/assistant", tags=["assistant"])

# Provider name constants (match voice_provider.py).
_KOKORO = "kokoro"
_CARAMEL = "caramel"

# Standard Kokoro voice IDs shipped with the kokoro-onnx model bundle.
# Format: <language_gender>_<name>  (a=American, b=British; f=female, m=male)
KNOWN_KOKORO_VOICE_IDS: tuple[str, ...] = (
    "af_heart",
    "af_alloy",
    "af_aoede",
    "af_bella",
    "af_jessica",
    "af_kore",
    "af_nicole",
    "af_sarah",
    "af_sky",
    "am_adam",
    "am_echo",
    "am_fable",
    "am_liam",
    "am_michael",
    "am_onyx",
    "am_puck",
    "bf_alice",
    "bf_emma",
    "bf_isabella",
    "bf_lily",
    "bm_daniel",
    "bm_fable",
    "bm_george",
    "bm_lewis",
)


def _active_provider(request: Request) -> str:
    """The voice provider that is actually speaking for this request.

    Delegates to voice_provider.active_provider -- the single authority for this question.
    Returns "caramel" only when Caramel is confirmed running; "kokoro" in every other case
    (Kokoro selected, Caramel requested but cannot run, no settings available).
    """
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return _KOKORO
    from app.local.voice.voice_provider import active_provider as _vp_active
    return _vp_active(settings)


def _valid_voice_ids(active_provider: str, settings=None) -> frozenset[str]:
    """The voices the active provider can speak, plus empty string (use the engine default)."""
    if active_provider == _CARAMEL:
        from app.local.voice import caramel_voices
        return frozenset(caramel_voices.names(settings)) | {""}
    return frozenset(KNOWN_KOKORO_VOICE_IDS) | {""}


def _translate_voice_in_body(body: dict, active_provider: str) -> dict:
    """When Caramel is active, voice_id in a patch targets the internal caramel_voice_id field.

    The Kokoro voice_id is never overwritten by a Caramel choice, so switching back to Kokoro
    returns the original Kokoro voice.
    """
    if active_provider != _CARAMEL:
        return body
    ap = body.get("assistant", {})
    if not isinstance(ap, dict) or "voice_id" not in ap:
        return body
    body = copy.deepcopy(body)
    body["assistant"]["caramel_voice_id"] = body["assistant"].pop("voice_id")
    return body


def _profile_to_dict(profile, request: Request) -> dict:
    """Serialize a profile view to a plain dict for JSON responses.

    voice_id in the response is the voice for the ACTIVE provider, so a client always sees
    the voice the assistant is speaking with. speed_fixed is True when the active provider
    ignores the speed setting (Caramel-2 has one pace).
    """
    from app.local.voice.profile_store import field_limits, field_states

    cfg = profile.assistant
    active = _active_provider(request)
    speed_fixed = (active == _CARAMEL)

    if active == _CARAMEL:
        settings = getattr(request.app.state, "settings", None)
        caramel_default = (getattr(settings, "caramel_voice", "caramel-2-female") or "caramel-2-female")
        shown_voice = cfg.caramel_voice_id or caramel_default
    else:
        shown_voice = cfg.voice_id

    return {
        "assistant": {
            "name": cfg.name,
            "wake_phrase": cfg.wake_phrase,
            "end_phrases": list(cfg.end_phrases),
            "voice_id": shown_voice,
            "speed": cfg.speed,
            "speed_fixed": speed_fixed,
            "system_prompt": cfg.system_prompt,
            "persona_label": cfg.persona_label,
        },
        "fields": field_states(getattr(request.app.state, "profile", None)),
        "limits": field_limits(),
    }


def _change(request: Request, changed: tuple[str, ...]) -> dict:
    """When a patch takes effect for the caller: settings are read as a session opens, so at the
    next session, and a session running now for the caller's tenant keeps what it opened with."""
    from app.local.voice.host import WakeState
    from app.local.voice.profile_store import APPLIES_NEXT_SESSION

    host = getattr(request.app.state, "voice_host", None)
    mine = host is not None and host.binding.tenant == _current_tenant(request)
    state = host.state if mine else WakeState.OFF
    return {
        "changed": list(changed),
        "applies": APPLIES_NEXT_SESSION,
        "device_armed": state in (WakeState.ARMED, WakeState.LISTENING),
        "session_in_progress": state == WakeState.LISTENING,
    }


def _get_store(request: Request):
    store = getattr(request.app.state, "profile_store", None)
    if store is None:
        raise EngineError("service_unavailable", "profile store not initialised", 503)
    return store


def _has_pool(request: Request) -> bool:
    """True when the app has a live database pool (not running in a unit-test minimal app)."""
    store_obj = getattr(request.app.state, "store", None)
    return getattr(getattr(store_obj, "pool", None), "connection", None) is not None


def _current_tenant(request: Request):
    """The tenant key for the caller, or None with isolation off."""
    from app.local import tenancy
    return tenancy.current_tenant()


@router.get("/profile", response_model=AssistantProfileResponse)
async def get_profile(request: Request):
    """Return the current assistant profile."""
    _get_store(request)   # validate store is present

    if _has_pool(request):
        from app.local.voice.adapters.scope import load_profile_for_request
        tenant = _current_tenant(request)
        view = await load_profile_for_request(request.app, tenant)
    else:
        store = _get_store(request)
        view = store.get()
    return JSONResponse(_profile_to_dict(view, request))


@router.patch("/profile", response_model=AssistantProfilePatchResponse)
async def patch_profile(request: Request):
    """Merge a partial update into the current profile.

    Accepts a JSON body with the same shape as the profile (any subset of fields).
    Returns the full updated profile and `change`.
    Returns 400 invalid_request when any field fails validation, and 400 assistant_field_fixed
    (with `field`) when it asks to change a field that is fixed.

    Example::
        PATCH /v1/assistant/profile
        {"assistant": {"name": "aria", "wake_phrase": "hey aria", "speed": 1.2}}
    """
    from app.local.voice.profile_store import (
        AssistantFieldFixedError,
        ProfileValidationError,
        check_patch,
    )

    _get_store(request)   # validate store is present

    try:
        body = await request.json()
    except Exception:
        raise InvalidRequestError("request body must be valid JSON") from None

    if not isinstance(body, dict):
        raise InvalidRequestError("body: must be a JSON object")

    try:
        active = _active_provider(request)
        valid_voices = _valid_voice_ids(active, getattr(request.app.state, "settings", None))
        speed_fixed = (active == _CARAMEL)

        if _has_pool(request):
            from app.local.voice.adapters.scope import save_profile_for_request
            tenant = _current_tenant(request)
            # Validate before translation so the person sees the voice_id they sent.
            product_profile = getattr(request.app.state, "profile", None)
            stored = None
            if speed_fixed:     # a client may send the stored speed back with every save
                from app.local.voice.adapters.scope import load_profile_for_request
                stored = (await load_profile_for_request(request.app, tenant)).assistant.speed
            check_patch(body, product_profile, valid_voice_ids=valid_voices,
                        speed_fixed=speed_fixed, stored_speed=stored)
            translated = _translate_voice_in_body(body, active)
            updated = await save_profile_for_request(request.app, translated, tenant)
        else:
            store = _get_store(request)
            product_profile = getattr(request.app.state, "profile", None)
            check_patch(body, product_profile, valid_voice_ids=valid_voices,
                        speed_fixed=speed_fixed, stored_speed=store.get().assistant.speed)
            translated = _translate_voice_in_body(body, active)
            updated = store.patch(translated, product_profile=product_profile)
    except AssistantFieldFixedError as exc:
        raise EngineError(exc.code, str(exc), 400, {"field": exc.field}) from exc
    except ProfileValidationError as exc:
        raise InvalidRequestError(str(exc)) from exc
    except Exception:
        log.exception("patch_profile: unexpected error")
        raise InvalidRequestError("failed to update profile") from None

    return JSONResponse(_profile_to_dict(updated, request)
                        | {"change": _change(request, updated.changed)})


@router.post("/profile/reset", response_model=AssistantProfileResponse)
async def reset_profile(request: Request):
    """Revert the assistant profile to the startup defaults.

    Returns the reverted profile.
    """
    _get_store(request)   # validate store is present

    if _has_pool(request):
        from app.local.voice.adapters.scope import reset_profile_for_request
        tenant = _current_tenant(request)
        reverted = await reset_profile_for_request(request.app, tenant)
    else:
        store = _get_store(request)
        reverted = store.reset()
    return JSONResponse(_profile_to_dict(reverted, request))


@router.get("/voices", response_model=AssistantVoicesResponse)
async def list_voices(request: Request):
    """Return the available voice IDs for the active provider.

    With Caramel active the list contains the release's two Caramel voices, then any added
    voice that passed its checks (caramel_voices.py), and speed_fixed is True.
    With Kokoro active (or when Caramel was requested but cannot run here, so Kokoro is the
    fallback) the list contains the standard Kokoro voices and speed_fixed is False.
    """
    active = _active_provider(request)
    if active == _CARAMEL:
        from app.local.voice import caramel_voices
        settings = getattr(request.app.state, "settings", None)
        return JSONResponse({"voices": list(caramel_voices.names(settings)), "speed_fixed": True})
    return JSONResponse({"voices": list(KNOWN_KOKORO_VOICE_IDS), "speed_fixed": False})
