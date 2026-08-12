"""
Utilities for keeping a member's Discord nickname and rank role in sync
with the sheet data. Used by /edit-user and the promotion workflow.
"""
import discord

from services.cache import data_cache, RankInfo


async def build_nickname(rank_abbreviation: str, display_name: str) -> str:
    return f"{rank_abbreviation} {display_name}".strip()


async def sync_member_rank(
    member: discord.Member,
    division: str,
    old_rank_abbrev: str | None,
    new_rank_abbrev: str,
    display_name: str,
) -> tuple[bool, str]:
    """
    Removes the old rank role (if any), adds the new rank role, and updates nickname.
    Returns (success, error_message).
    """
    await data_cache.refresh()

    new_rank = data_cache.get_rank(division, new_rank_abbrev)
    if new_rank is None:
        return False, f"Could not find rank '{new_rank_abbrev}' in division '{division}'."

    try:
        if old_rank_abbrev:
            old_rank = data_cache.get_rank(division, old_rank_abbrev)
            if old_rank:
                old_role = member.guild.get_role(old_rank.role_id)
                if old_role and old_role in member.roles:
                    await member.remove_roles(old_role, reason="Rank change: removing old rank role")

        new_role = member.guild.get_role(new_rank.role_id)
        if new_role is None:
            return False, f"Discord role for '{new_rank_abbrev}' not found in this server."
        if new_role not in member.roles:
            await member.add_roles(new_role, reason="Rank change: adding new rank role")

        new_nick = await build_nickname(new_rank.abbreviation, display_name)
        await member.edit(nick=new_nick, reason="Rank/name sync")

    except discord.Forbidden:
        return False, (
            "Bot lacks permission to edit this member's roles/nickname. "
            "Ensure the bot's role is above their rank roles and has Manage Roles + Manage Nicknames."
        )
    except discord.HTTPException as e:
        return False, f"Discord API error: {e}"

    return True, ""