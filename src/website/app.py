"""The website. Run with `uvicorn website.app:app` (the `website` compose service).

Everything is public and read-only, except two kinds of secret links: /draft/<key> runs the
draft, /captain/<key> can only pick for one team, on its turn.
"""

import hashlib
import logging
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.exceptions import HTTPException

from bot.config import AppSettings
from bot.domain import InvalidInputError
from bot.services.draft import get_captain_by_key, get_competition_id_by_draft_key
from website.draft_page import (
    DraftPage,
    load_captain_controls,
    load_draft_controls,
    load_draft_page,
    run_action,
    run_captain_action,
)
from website.pages import load_competition_page, load_competitions

_HERE = Path(__file__).parent
templates = Jinja2Templates(directory=_HERE / "templates")
# In the links to our CSS and JavaScript, so browsers don't use old ones after an update.
templates.env.globals["static_version"] = hashlib.sha256(
    b"".join(f.read_bytes() for f in sorted((_HERE / "static").glob("*.*")))
).hexdigest()[:8]

_DRAFT_CACHE_SECONDS = 1  # Everyone watching the draft asks for it every few seconds.
_MAX_FORM_BYTES = 10_000
# The secret link must not end up anywhere else: caches, other sites, search engines.
_SECRET_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
    "X-Frame-Options": "DENY",
}


_SECRET_PATH = re.compile(r"/(draft|captain)/[^/?\s]+")


class HideDraftKeys(logging.Filter):
    """Keeps the secret draft keys out of the access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _SECRET_PATH.sub(r"/\1/<hidden>", a) if isinstance(a, str) else a
                for a in record.args
            )
        return True


logging.getLogger("uvicorn.access").addFilter(HideDraftKeys())


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = AppSettings()  # type: ignore[call-arg]  # values come from the environment
    engine = create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        # Pages only show data; PostgreSQL refuses writes on these connections.
        connect_args={"server_settings": {"default_transaction_read_only": "on"}},
    )
    # Only for running the draft with the secret link.
    write_engine = create_async_engine(
        settings.database_url, pool_pre_ping=True, pool_size=2, max_overflow=3
    )
    app.state.guild_id = settings.guild_id
    app.state.sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    app.state.write_sessionmaker = async_sessionmaker(write_engine, expire_on_commit=False)
    app.state.draft_cache = {}
    yield
    await engine.dispose()
    await write_engine.dispose()


app = FastAPI(lifespan=lifespan, openapi_url=None)
app.mount("/static", StaticFiles(directory=_HERE / "static"), name="static")


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessionmaker() as session:
        yield session


async def get_write_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.write_sessionmaker() as session:
        yield session


def get_guild_id(request: Request) -> int:
    return request.app.state.guild_id


Session = Annotated[AsyncSession, Depends(get_session)]
WriteSession = Annotated[AsyncSession, Depends(get_write_session)]
GuildId = Annotated[int, Depends(get_guild_id)]


@app.get("/")
async def home(request: Request, session: Session, guild_id: GuildId) -> HTMLResponse:
    competitions = await load_competitions(session, guild_id=guild_id, now=datetime.now(UTC))
    return templates.TemplateResponse(request, "home.html", {"competitions": competitions})


@app.get("/c/{key}")
async def competition(
    request: Request, key: str, session: Session, guild_id: GuildId
) -> HTMLResponse:
    page = await load_competition_page(session, guild_id=guild_id, key=key, now=datetime.now(UTC))
    if page is None:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "competition.html", {"page": page})


@app.get("/c/{key}/draft")
async def draft(request: Request, key: str, session: Session, guild_id: GuildId) -> HTMLResponse:
    """The draft, for everyone to watch."""
    cache: dict[str, tuple[float, DraftPage]] = request.app.state.draft_cache
    loaded_at, page = cache.get(key, (0.0, None))
    if page is None or time.monotonic() - loaded_at > _DRAFT_CACHE_SECONDS:
        page = await load_draft_page(session, guild_id=guild_id, key=key)
        if page is None:
            cache.pop(key, None)
            raise HTTPException(404)
        cache[key] = (time.monotonic(), page)
    return templates.TemplateResponse(request, "draft.html", {"page": page})


async def _read_body(request: Request) -> bytes:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > _MAX_FORM_BYTES:
            raise HTTPException(413)
    return body


async def _controls(
    request: Request, session: AsyncSession, competition_id: int, error: str | None = None
) -> HTMLResponse:
    controls = await load_draft_controls(session, competition_id, now=datetime.now(UTC))
    return templates.TemplateResponse(
        request,
        "draft_controls.html",
        {"page": controls.page, "controls": controls, "error": error},
        status_code=409 if error else 200,
        headers=_SECRET_HEADERS,
    )


@app.get("/draft/{secret}")
async def draft_controls(
    request: Request, secret: str, session: Session, guild_id: GuildId
) -> HTMLResponse:
    """Run the draft. The secret key in the address is the only protection."""
    competition_id = await get_competition_id_by_draft_key(session, guild_id=guild_id, key=secret)
    if competition_id is None:
        raise HTTPException(404)
    return await _controls(request, session, competition_id)


@app.post("/draft/{secret}")
async def draft_action(
    request: Request,
    secret: str,
    session: Session,
    write_session: WriteSession,
    guild_id: GuildId,
) -> Response:
    competition_id = await get_competition_id_by_draft_key(session, guild_id=guild_id, key=secret)
    if competition_id is None:
        raise HTTPException(404)
    body = await _read_body(request)
    try:
        await run_action(write_session, competition_id, body, now=datetime.now(UTC))
        await write_session.commit()
    except InvalidInputError as exc:
        await write_session.rollback()
        return await _controls(request, session, competition_id, str(exc))
    # Show the page with a GET, so reloading it doesn't repeat the action.
    return RedirectResponse(f"/draft/{secret}", status_code=303, headers=_SECRET_HEADERS)


async def _captain_controls(
    request: Request,
    session: AsyncSession,
    captain: tuple[int, int] | None,
    error: str | None = None,
) -> HTMLResponse:
    controls = await load_captain_controls(session, *captain) if captain else None
    if controls is None:  # A wrong or replaced link, or they aren't captain anymore.
        raise HTTPException(404)
    return templates.TemplateResponse(
        request,
        "draft_captain.html",
        {"page": controls.page, "controls": controls, "error": error},
        status_code=409 if error else 200,
        headers=_SECRET_HEADERS,
    )


@app.get("/captain/{secret}")
async def captain_controls(
    request: Request, secret: str, session: Session, guild_id: GuildId
) -> HTMLResponse:
    """A captain's own page: picks for their team only, on its turn."""
    captain = await get_captain_by_key(session, guild_id=guild_id, key=secret)
    return await _captain_controls(request, session, captain)


@app.post("/captain/{secret}")
async def captain_action(
    request: Request,
    secret: str,
    session: Session,
    write_session: WriteSession,
    guild_id: GuildId,
) -> Response:
    captain = await get_captain_by_key(session, guild_id=guild_id, key=secret)
    if captain is None:
        raise HTTPException(404)
    body = await _read_body(request)
    try:
        await run_captain_action(write_session, *captain, body)
        await write_session.commit()
    except InvalidInputError as exc:
        await write_session.rollback()
        return await _captain_controls(request, session, captain, str(exc))
    return RedirectResponse(f"/captain/{secret}", status_code=303, headers=_SECRET_HEADERS)


@app.exception_handler(404)
async def not_found(request: Request, exc: Exception) -> HTMLResponse:
    return templates.TemplateResponse(request, "not_found.html", status_code=404)
