"""What the person follows (app/local/feeds/, docs/feeds.md).

    GET  /v1/feeds/settings     the countries, languages, services and kinds of film they follow, and how much Vox says while it looks
    PUT  /v1/feeds/settings     the same, changed
    GET  /v1/feeds/movies       this week's and next week's titles as they are kept, when they were brought, and from where
    POST /v1/feeds/movies/refresh   bring them now

Personal product only, and nothing with the switch off (VOXSCRIBE_FEEDS). The key for TMDB is the operator's: these routes
say whether one is set, and never what it is.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.local.errors import EngineError
from app.local.feeds import movies
from app.local.feeds.items import Items, Prefs
from app.local.routers._control import may_change, personal_only

router = APIRouter(prefix="/v1/feeds", tags=["feeds"], dependencies=[Depends(personal_only)])

Chatter = Literal["off", "light", "chatty"]


class FeedSettings(BaseModel):
    on: bool = Field(description="Whether this engine fetches feeds at all (VOXSCRIBE_FEEDS).")
    regions: list[str] = Field(max_length=8, description="Country codes of two letters, such as CA.")
    languages: list[str] = Field(max_length=8, description="Language codes as TMDB writes them, such as en or hi. Empty: all.")
    providers: list[str] = Field(max_length=8, description="Names of the streaming services the person has. Empty: all.")
    genres: list[str] = Field(max_length=8, description="Kinds of film the person follows, such as thriller.")
    chatter: Chatter = Field(description="While a lookup runs: off (a short line at most), light (one question for a long lookup) or chatty.")
    keySet: bool = Field(description="Whether the operator set a key for TMDB. Without one, titles come from a web search and have no days.")


class FeedSettingsIn(BaseModel):
    regions: list[str] = Field(default_factory=list, max_length=8)
    languages: list[str] = Field(default_factory=list, max_length=8)
    providers: list[str] = Field(default_factory=list, max_length=8)
    genres: list[str] = Field(default_factory=list, max_length=8)
    chatter: Chatter = "light"


class FeedTitle(BaseModel):
    id: str
    title: str
    kind: Literal["theatrical", "digital", "tv"]
    region: str
    releaseDate: date | None
    language: str
    genres: list[str]
    providers: list[str]
    rating: float | None
    sourceUrl: str


class FeedPage(BaseModel):
    on: bool
    source: str = Field(description="tmdb, web, or empty when nothing was brought yet.")
    refreshedAt: datetime | None
    triedAt: datetime | None
    failed: str = Field(description="Why the last try brought nothing, as a code. Empty when it worked.")
    items: list[FeedTitle]


def _settings(request: Request, prefs: Prefs) -> FeedSettings:
    settings = request.app.state.settings
    return FeedSettings(on=movies.on(request.app), regions=list(prefs.regions), languages=list(prefs.languages), providers=list(prefs.providers),
                        genres=list(prefs.genres), chatter=prefs.chatter, keySet=bool(getattr(settings, "tmdb_key", "")))


@router.get("/settings", response_model=FeedSettings, summary="What the person follows")
async def read_settings(request: Request) -> FeedSettings:
    return _settings(request, await Items.for_app(request.app).prefs())


@router.put("/settings", response_model=FeedSettings, summary="Change what the person follows", dependencies=[Depends(may_change)])
async def write_settings(request: Request, body: FeedSettingsIn) -> FeedSettings:
    kept = await Items.for_app(request.app).set_prefs(Prefs(tuple(body.regions), tuple(body.languages), tuple(body.providers), tuple(body.genres), body.chatter))
    if movies.on(request.app):
        movies.refresh_soon(request.app)        # other countries or services: other titles
    return _settings(request, kept)


async def _page(request: Request) -> FeedPage:
    store, today = Items.for_app(request.app), movies.today_of(request.app)
    state = await store.state(movies.FEED)
    rows = await store.between(movies.FEED, today - timedelta(days=movies.BACK_DAYS), today + timedelta(days=movies.AHEAD_DAYS))
    return FeedPage(on=movies.on(request.app), source=state.source, refreshedAt=state.refreshed_at, triedAt=state.tried_at, failed=state.failed, items=[
        FeedTitle(id=r.item_id, title=r.title, kind=r.kind, region=r.region, releaseDate=r.release_date, language=r.language, genres=list(r.genres),
                  providers=list(r.providers), rating=r.rating, sourceUrl=r.source_url) for r in rows])


@router.get("/movies", response_model=FeedPage, summary="The films and series that are kept")
async def read_movies(request: Request) -> FeedPage:
    return await _page(request)


@router.post("/movies/refresh", response_model=FeedPage, summary="Bring the films and series now", dependencies=[Depends(may_change)])
async def refresh_movies(request: Request) -> FeedPage:
    if not movies.on(request.app):
        raise EngineError("feeds_off", "feeds are switched off on this engine", 409)
    await movies.refresh(request.app)
    return await _page(request)
