import logging

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from bot.config import Settings
from bot.db.models import GuildConfig
from bot.replies import reply
from bot.services.guild_config import get_guild_config

log = logging.getLogger(__name__)


class CompTree(app_commands.CommandTree):
    """Central error handling for slash commands."""

    async def on_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        if isinstance(error, app_commands.CheckFailure):
            message = str(error) or "You can't use this command."
        else:
            log.exception("Unhandled error in /%s", interaction.command, exc_info=error)
            message = "Something went wrong. Please try again or contact a Host."

        await reply(interaction, message)


class CompBot(commands.Bot):
    def __init__(self, settings: Settings, engine: AsyncEngine) -> None:
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=discord.Intents.default(),
            tree_cls=CompTree,
        )
        self.settings = settings
        self.engine = engine
        self.sessionmaker = async_sessionmaker(engine, expire_on_commit=False)

    def session(self) -> AsyncSession:
        return self.sessionmaker()

    async def guild_config(self, guild_id: int) -> GuildConfig | None:
        """Per-server roles/channels set with /init (None until /init has been run)."""
        async with self.session() as session:
            return await get_guild_config(session, guild_id)

    async def setup_hook(self) -> None:
        # Imported here to avoid circular imports (cogs type-hint CompBot).
        from bot.cogs.competition import CompetitionCog
        from bot.cogs.donations import DonationCog, PrizePoolCog
        from bot.cogs.draft import DraftCog
        from bot.cogs.setup import SetupCog
        from bot.cogs.signup import (
            EditSignupButton,
            HostBuyInButton,
            HostDropOutButton,
            HostRemovePartnerButton,
            HostUndoDropOutButton,
            SignupButton,
            SignupCog,
        )
        from bot.draft_panel import AnnounceTeamsButton, PickButton, UndoPickButton
        from bot.host_panel import (
            CaptainsButton,
            DeleteCompetitionButton,
            DonationsButton,
            DraftButton,
            EditCompetitionButton,
            ManageButton,
            PendingBuyInsButton,
            PlayerSignupButton,
            SetDraftButton,
        )

        await self.add_cog(CompetitionCog(self))
        await self.add_cog(SignupCog(self))
        await self.add_cog(SetupCog(self))
        await self.add_cog(DonationCog(self))
        await self.add_cog(PrizePoolCog(self))
        await self.add_cog(DraftCog(self))
        if self.settings.app_env == "dev":
            from bot.cogs.dev import DevCog

            await self.add_cog(DevCog(self))
        self.add_dynamic_items(
            ManageButton,
            PlayerSignupButton,
            EditCompetitionButton,
            SetDraftButton,
            PendingBuyInsButton,
            DonationsButton,
            CaptainsButton,
            DraftButton,
            PickButton,
            UndoPickButton,
            AnnounceTeamsButton,
            DeleteCompetitionButton,
            SignupButton,
            EditSignupButton,
            HostBuyInButton,
            HostDropOutButton,
            HostRemovePartnerButton,
            HostUndoDropOutButton,
        )

        # Sync to the configured guild only: updates are instant and each
        # environment (dev/prod server) gets its own command set.
        guild = discord.Object(id=self.settings.guild_id)
        self.tree.copy_global_to(guild=guild)
        synced = await self.tree.sync(guild=guild)
        log.info("Synced %d commands to guild %s", len(synced), self.settings.guild_id)

    async def on_ready(self) -> None:
        log.info("Logged in as %s (env=%s)", self.user, self.settings.app_env)

    async def close(self) -> None:
        await super().close()
        await self.engine.dispose()
