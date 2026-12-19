"""Environment-specific configuration.

Only what the bot needs before it can talk to Discord lives here, read from
environment variables (supplied per environment via .env.<APP_ENV> in docker
compose). Roles and channels are per-server settings stored in the database
and set with /init (see bot.db.models.GuildConfig).
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    app_env: str = "dev"
    log_level: str = "INFO"

    # Discord
    discord_token: str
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


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from the environment
