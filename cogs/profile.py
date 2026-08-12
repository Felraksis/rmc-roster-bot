import discord
from discord import app_commands
from discord.ext import commands

from services.cache import data_cache

DIVISION_FULL_NAMES = {
    "RMC": "Royal Marines Commandos",
    "QRH": "Queens Royal Hussars",
    "RN": "Royal Navy",
}


def _parse_color(hex_str: str) -> discord.Color:
    try:
        hex_str = hex_str.strip().lstrip("#")
        if not hex_str:
            return discord.Color.default()
        return discord.Color(int(hex_str, 16))
    except ValueError:
        return discord.Color.default()


class ProfileCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="profile", description="View a member's military profile.")
    @app_commands.describe(member="The member to view (defaults to yourself).")
    async def profile(self, interaction: discord.Interaction, member: discord.Member | None = None):
        target = member or interaction.user
        await interaction.response.defer(ephemeral=False, thinking=True)

        info = await data_cache.get_member(str(target.id))
        if info is None:
            await interaction.followup.send(
                f"No profile found for {target.mention}. They may not be registered yet.",
                ephemeral=True,
            )
            return

        rank = data_cache.get_rank(info.division, info.rank_abbreviation)
        if rank is None:
            await interaction.followup.send(
                f"Found a profile for {target.mention}, but their rank "
                f"'{info.rank_abbreviation}' in division '{info.division}' "
                f"could not be matched to the Ranks sheet. Contact command.",
                ephemeral=True,
            )
            return

        division_full = DIVISION_FULL_NAMES.get(info.division, info.division)
        color = _parse_color(rank.color_hex)

        embed = discord.Embed(
            title=f"{info.rank_abbreviation} {info.display_name}",
            color=color,
        )
        embed.set_thumbnail(url=target.display_avatar.url)
        embed.add_field(name="Division", value=info.division, inline=True)
        embed.add_field(name="Rank", value=rank.full_name, inline=True)
        embed.add_field(name="Paygrade", value=rank.paygrade, inline=True)
        embed.add_field(
            name="Last Promotion Date",
            value=info.last_promotion_date or "—",
            inline=True,
        )
        embed.add_field(
            name="Join Date",
            value=info.join_date or "—",
            inline=True,
        )

        # Staff-only notes field: only shown to Officer/Command roles
        is_staff = any(
            r.id in (interaction.guild.get_role(0) or discord.Object(id=0)).id
            for r in []
        )
        # Simplified staff check below replaces the placeholder above.
        is_staff = _is_staff(interaction)

        if is_staff and info.notes:
            embed.add_field(name="Staff Notes", value=info.notes, inline=False)

        embed.set_footer(text=division_full)

        await interaction.followup.send(embed=embed)


def _is_staff(interaction: discord.Interaction) -> bool:
    from config import config
    if not isinstance(interaction.user, discord.Member):
        return False
    role_ids = {r.id for r in interaction.user.roles}
    return config.OFFICER_ROLE_ID in role_ids or config.COMMAND_ROLE_ID in role_ids


async def setup(bot: commands.Bot):
    await bot.add_cog(ProfileCog(bot))