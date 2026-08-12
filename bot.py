import asyncio
import logging

import discord
from discord.ext import commands

from config import config, validate_config
from services.sheets import sheets_service
from services.cache import data_cache

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("milsim-bot")

INTENTS = discord.Intents.default()
INTENTS.members = True
INTENTS.guilds = True

INITIAL_COGS = [
    "cogs.profile",
    # "cogs.edit_user",
    "cogs.promotions",
]


class MilsimBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!", intents=INTENTS)

    async def setup_hook(self):
        logger.info("Connecting to Google Sheets...")
        await sheets_service.connect()
        await data_cache.refresh(force=True)
        logger.info("Sheets connection established, cache warmed.")

        for cog in INITIAL_COGS:
            try:
                await self.load_extension(cog)
                logger.info(f"Loaded cog: {cog}")
            except Exception as e:
                logger.exception(f"Failed to load cog {cog}: {e}")

        guild = discord.Object(id=config.GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        synced = await self.tree.sync(guild=guild)
        logger.info(f"Synced {len(synced)} commands to guild {config.GUILD_ID}.")

    async def on_ready(self):
        logger.info(f"Logged in as {self.user} (ID: {self.user.id})")


async def main():
    problems = validate_config()
    if problems:
        for p in problems:
            logger.error(f"Config problem: {p}")
        return

    bot = MilsimBot()
    async with bot:
        await bot.start(config.DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(main())