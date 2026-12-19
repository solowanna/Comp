"""Environment-specific configuration.

Only what the bot needs before it can talk to Discord lives here, read from
environment variables (supplied per environment via .env.<APP_ENV> in docker
compose). Roles and channels are per-server settings stored in the database
and set with /init (see bot.db.models.GuildConfig).
"""

from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class AppSettings(BaseSettings):
    """What every service (bot and website) needs."""

    model_config = SettingsConfigDict(extra="ignore")

    app_env: str = "dev"
    log_level: str = "INFO"

    guild_id: int

    # Database
    postgres_user: str
    postgres_password: str
    postgres_db: str
    postgres_host: str = "db"
    postgres_port: int = 5432

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password,
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


class Settings(AppSettings):
    """The bot's settings."""

    discord_token: str
    # Public address of the website, e.g. https://comp.example.com. Announcements link to
    # it; without it they have no link.
    website_url: str | None = None

    @field_validator("website_url")
    @classmethod
    def _check_website_url(cls, value: str | None) -> str | None:
        value = (value or "").strip().rstrip("/")
        if not value:
            return None
        if not value.startswith(("http://", "https://")):
            raise ValueError("WEBSITE_URL must start with http:// or https://")
        return value

    def competition_url(self, public_key: str) -> str | None:
        """The competition's page on the website, if WEBSITE_URL is set."""
        return f"{self.website_url}/c/{public_key}" if self.website_url else None

    def draft_url(self, draft_key: str) -> str | None:
        """The SECRET page that runs the draft: only for private replies to Hosts."""
        return f"{self.website_url}/draft/{draft_key}" if self.website_url else None

    def captain_url(self, captain_key: str) -> str | None:
        """A captain's SECRET page: can only pick for their own team."""
        return f"{self.website_url}/captain/{captain_key}" if self.website_url else None


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from the environment
