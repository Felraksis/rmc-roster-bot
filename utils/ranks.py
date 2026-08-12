from typing import Optional

DIVISION_FULL_NAMES = {
    "RMC": "Royal Marines Commandos",
    "QRH": "Queen's Royal Hussars",
    "RN": "Royal Navy",
}


def get_division_full_name(division_abbrev: str) -> str:
    return DIVISION_FULL_NAMES.get(division_abbrev, division_abbrev)


def format_nickname(rank_abbreviation: str, display_name: str) -> str:
    nickname = f"{rank_abbreviation} {display_name}"
    return nickname[:32]  # Discord nickname hard limit


def format_rank_display(rank_record: dict) -> str:
    """e.g. 'Marine (Mne.)'"""
    return f"{rank_record['Full Name']} ({rank_record['Rank Abbreviation']})"


async def safe_apply_rank_role(
    member,
    old_rank_role_id: Optional[int],
    new_rank_role_id: int,
    reason: str = "Rank update",
):
    """
    Removes old rank role (if present/valid) and adds new rank role.
    Silently skips role removal if old_rank_role_id is None or not found on member.
    """
    guild = member.guild

    if old_rank_role_id:
        old_role = guild.get_role(int(old_rank_role_id))
        if old_role and old_role in member.roles:
            await member.remove_roles(old_role, reason=reason)

    new_role = guild.get_role(int(new_rank_role_id))
    if new_role:
        await member.add_roles(new_role, reason=reason)
    else:
        raise ValueError(f"Rank role ID {new_rank_role_id} not found in guild {guild.id}")