"""Public, read-only website. Run with `uvicorn website.app:app` (the `website` compose service)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.exceptions import HTTPException

from bot.config import AppSettings
from website.pages import load_competition_page, load_competitions

_HERE = Path(__file__).parent
templates = Jinja2Templates(directory=_HERE / "templates")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = AppSettings()  # type: ignore[call-arg]  # values come from the environment
    engine = create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        # The site only shows data; PostgreSQL refuses writes on these connections.
        connect_args={"server_settings": {"default_transaction_read_only": "on"}},
    )
    app.state.guild_id = settings.guild_id
    app.state.sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    yield
    await engine.dispose()


app = FastAPI(lifespan=lifespan, openapi_url=None)
app.mount("/static", StaticFiles(directory=_HERE / "static"), name="static")


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessionmaker() as session:
        yield session


def get_guild_id(request: Request) -> int:
    return request.app.state.guild_id


Session = Annotated[AsyncSession, Depends(get_session)]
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


@app.exception_handler(404)
async def not_found(request: Request, exc: Exception) -> HTMLResponse:
    return templates.TemplateResponse(request, "not_found.html", status_code=404)
