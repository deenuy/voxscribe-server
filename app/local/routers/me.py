"""The person's own profile (VOX-PLT-017), and their picture.

    GET    /v1/me            who they are and how much is kept for them
    POST   /v1/me            save it. Only what is sent is changed. PATCH does the same
    GET    /v1/me/places     home, work and favourite places. PUT saves one, DELETE /{id} takes one away
    POST   /v1/me/places/find    what Google Maps knows by these words, to pick from. Nothing of it is kept
    POST   /v1/me/places/travel  how long the way somewhere takes, from home or another start: what the voice and the chat say. Nothing of it is kept
    GET    /v1/me/picture    PUT with the image itself as the body, DELETE to go back to the initials

It is the row of whoever is asking: with sign-in, the schema of their account; without it, the owner of this machine.
An app shows `picture` when there is one, and else a circle with `initials`.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import AwareDatetime, BaseModel, Field

from app.local import people
from app.local.errors import EngineError, InvalidRequestError, NotFoundError
from app.local.memory_store import profile
from app.local.places import maps, saved, travel, where
from app.local.routers._control import may_change

router = APIRouter(prefix="/v1/me", tags=["me"])

_WHY = {"name_missing": "name: is needed", "time_zone": "timeZone: is not a known time zone",
        "picture_size": "the picture is empty or larger than 2 MB", "picture_type": "the picture has to be a PNG, a JPEG or a WebP"}


class Location(BaseModel):
    town: str | None = Field(None, max_length=100)
    region: str | None = Field(None, max_length=100)
    country: str | None = Field(None, max_length=100)


class History(BaseModel):
    conversations: int
    recordings: int
    memories: int
    reminders: int
    commitments: int
    tasks: int


class Me(BaseModel):
    id: str | None                      # null until a profile is written
    name: str | None
    givenName: str | None
    familyName: str | None
    email: str | None
    initials: str | None
    location: Location
    timeZone: str | None
    picture: str | None                 # where to get it, a new address for each picture; null: show the initials
    signedIn: bool                      # false: an engine without sign-in, whose data is the owner's
    provider: Literal["local", "google", "password"]
    since: datetime | None
    history: History


class MeChanges(BaseModel):
    """Only what is sent is changed; null empties a field."""

    name: str | None = Field(None, max_length=120)
    givenName: str | None = Field(None, max_length=80)
    familyName: str | None = Field(None, max_length=80)
    email: str | None = Field(None, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$")
    location: Location | None = None
    timeZone: str | None = Field(None, max_length=64)


_COLUMN = {"name": "display_name", "givenName": "given_name", "familyName": "family_name", "email": "email", "timeZone": "time_zone"}


async def _me(request: Request) -> Me:
    person = await people.People.for_app(request.app).read()
    identity = getattr(request.state, "identity", None)
    kept = History(**await people.history(request.app))
    if person is None:
        return Me(id=None, name=None, givenName=None, familyName=None, email=None, initials=None, location=Location(), timeZone=None,
                  picture=None, signedIn=identity is not None, provider="local", since=None, history=kept)
    return Me(id=person.id, name=person.display_name, givenName=person.given_name, familyName=person.family_name, email=person.email,
              initials=person.initials, location=Location(town=person.town, region=person.region, country=person.country),
              timeZone=person.time_zone, signedIn=identity is not None, provider=person.provider, since=person.created_at, history=kept,
              picture=f"/v1/me/picture?v={people.etag(person.picture_digest)}" if person.picture_digest else None)


@router.get("", response_model=Me)
async def get_me(request: Request) -> Me:
    return await _me(request)


@router.post("", response_model=Me, dependencies=[Depends(may_change)])
@router.patch("", response_model=Me, dependencies=[Depends(may_change)])
async def save_me(request: Request, body: MeChanges) -> Me:
    sent = body.model_dump(exclude_unset=True)
    changes = {_COLUMN[k]: v for k, v in sent.items() if k in _COLUMN}
    if "location" in sent:
        changes |= dict.fromkeys(("town", "region", "country")) if sent["location"] is None else sent["location"]
    identity = getattr(request.state, "identity", None)
    try:
        await people.People.for_app(request.app).write(subject=identity.subject if identity is not None else None, **changes)
    except people.ProfileRefused as exc:
        raise InvalidRequestError(_WHY[exc.code]) from None
    return await _me(request)


@router.get("/picture", responses={200: {"content": {"image/*": {}}}}, response_class=Response)
async def get_picture(request: Request) -> Response:
    found = await people.People.for_app(request.app).picture()
    if found is None:
        raise NotFoundError("there is no picture")
    return Response(found[0], media_type=found[1], headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff",
                                                          "Content-Security-Policy": "default-src 'none'"})


@router.put("/picture", response_model=Me, dependencies=[Depends(may_change)])
async def put_picture(request: Request) -> Me:
    """The body is the image itself."""
    data = bytearray()
    async for part in request.stream():
        data += part
        if len(data) > people.MAX_PICTURE_BYTES:
            raise InvalidRequestError(_WHY["picture_size"])
    try:
        if not await people.People.for_app(request.app).set_picture(bytes(data)):
            raise InvalidRequestError(_WHY["name_missing"])
    except people.ProfileRefused as exc:
        raise InvalidRequestError(_WHY[exc.code]) from None
    return await _me(request)


@router.delete("/picture", response_model=Me, dependencies=[Depends(may_change)])
async def delete_picture(request: Request) -> Me:
    await people.People.for_app(request.app).set_picture(None)
    return await _me(request)


# ── home, work and favourite places ──────────────────────────────────────────


Category = Literal["salon", "doctor", "gym", "school", "shopping", "food", "family", "work_travel", "vacation", "other"]


class Place(BaseModel):
    id: str
    kind: Literal["home", "work", "favourite"]
    label: str
    address: str
    placeId: str | None = None          # Google's id, when it was picked from Google Maps
    url: str | None = None              # opens it there
    category: Category = "other"        # what a favourite is for


class PlaceList(BaseModel):
    items: list[Place]


class PlaceSave(BaseModel):
    """`id`: the one to change. Without it a new one, and for home and work the one there is."""

    id: str | None = Field(None, max_length=64)
    kind: Literal["home", "work", "favourite"]
    label: str = Field("", max_length=60)
    address: str = Field(min_length=3, max_length=300)
    placeId: str | None = Field(None, max_length=300, pattern=r"^[\w-]+$")
    category: Category = "other"


class Way(BaseModel):
    """How long the way from home takes now. It is shown once and not kept."""

    line: str | None
    url: str                            # opens the way in Google Maps
    source: Literal["Google Maps"] = "Google Maps"
    reasonCode: str | None = None       # why there is no time: no_home, no_secret, allowance_used, nothing


class PlaceWords(BaseModel):
    text: str = Field(min_length=3, max_length=300)


class PlaceFound(BaseModel):
    placeId: str
    title: str
    url: str


class PlacesFound(BaseModel):
    """`reasonCode` says why there are none: no_secret, credential_refused, allowance_used, unreachable, nothing."""

    items: list[PlaceFound]
    source: Literal["Google Maps"] = "Google Maps"
    reasonCode: str | None = None


def _place(p: saved.SavedPlace) -> Place:
    return Place(id=p.id, kind=p.kind, label=p.label, address=p.address, placeId=p.place_id, url=maps.link(p.place_id, p.address) if p.place_id else None, category=p.category)


@router.get("/places", response_model=PlaceList)
async def get_places(request: Request) -> PlaceList:
    return PlaceList(items=[_place(p) for p in await saved.SavedPlaces.for_app(request.app).all()])


@router.put("/places", response_model=Place, dependencies=[Depends(may_change)])
async def save_place(request: Request, body: PlaceSave) -> Place:
    if body.kind == "favourite" and not body.label.strip():
        raise InvalidRequestError("label: a favourite place needs a name")
    try:
        kept = await saved.SavedPlaces.for_app(request.app).save(kind=body.kind, label=body.label, address=body.address, place_id=body.placeId, place=body.id, category=body.category)
        profile.stale()                 # what Vox is told about them has the names of their places
        return _place(kept)
    except saved.PlaceRefused as exc:
        raise EngineError(exc.code, "another place has that name" if exc.code == "label_taken" else "there are as many places as can be saved", 409) from None


@router.delete("/places/{place_id}", status_code=204, dependencies=[Depends(may_change)])
async def remove_place(request: Request, place_id: str) -> Response:
    if not await saved.SavedPlaces.for_app(request.app).remove(place_id):
        raise NotFoundError("there is no such place")
    profile.stale()
    return Response(status_code=204)


@router.post("/places/{place_id}/way", response_model=Way, dependencies=[Depends(may_change)])
async def way_to_place(request: Request, place_id: uuid.UUID) -> Way:
    place = next((p for p in await saved.SavedPlaces.for_app(request.app).all() if p.id == str(place_id)), None)
    if place is None:
        raise NotFoundError("there is no such place")
    line, url, why = await where.way_to(request.app, place)
    return Way(line=line, url=url, reasonCode=why)


class TravelAsk(BaseModel):
    destination: str = Field(min_length=1, max_length=200)
    origin: str = Field("home", max_length=200)
    mode: travel.Mode = travel.DRIVE
    depart_at: AwareDatetime | None = None
    arrive_at: AwareDatetime | None = None


@router.post("/places/travel", response_model=travel.Estimate, dependencies=[Depends(may_change)])
async def estimate_travel(request: Request, body: TravelAsk) -> dict:
    """Never with their home address or coordinates in it. It counts as one search and up to five ways of the limits for Google Maps."""
    return await travel.travel_estimate(request.app, body.destination, body.origin, body.mode, body.depart_at, body.arrive_at)


@router.post("/places/find", response_model=PlacesFound, dependencies=[Depends(may_change)])
async def find_place(request: Request, body: PlaceWords) -> PlacesFound:
    """For a person who presses "Find": not while they type, since each counts as a search."""
    out, spots, _about = await maps.search(request.app, " ".join(body.text.split()), None, 50_000)
    return PlacesFound(items=[PlaceFound(placeId=s.id, title=s.name, url=s.url) for s in spots], reasonCode=None if spots else out.error_code or "nothing")
