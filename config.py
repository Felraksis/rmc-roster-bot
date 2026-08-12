import os
from dotenv import load_dotenv

load_dotenv()

def _get_int(key: str, default: int = 0) -> int:
    val = os.getenv(key, str(default))
    try:
        return int(val)
    except ValueError:
        return default

class Config:
    DISCORD_TOKEN: str = os.getenv("DISCORD_TOKEN", "")
    GUILD_ID: int = _get_int("GUILD_ID")
    SHEET_ID: str = os.getenv("SHEET_ID", "")
    GOOGLE_CREDENTIALS_PATH: str = os.getenv("GOOGLE_CREDENTIALS_PATH", "credentials.json")

    PROMOTION_RECOMMENDATIONS_CHANNEL_ID: int = _get_int("PROMOTION_RECOMMENDATIONS_CHANNEL_ID")
    PROMOTIONS_ANNOUNCE_CHANNEL_ID: int = _get_int("PROMOTIONS_ANNOUNCE_CHANNEL_ID")
    COMMAND_CHANNEL_ID: int = _get_int("COMMAND_CHANNEL_ID", 1236749621016133733)

    OFFICER_ROLE_ID: int = _get_int("OFFICER_ROLE_ID")
    COMMAND_ROLE_ID: int = _get_int("COMMAND_ROLE_ID")

    # Sheet tab names
    TAB_RANKS = "Ranks"
    TAB_MEMBERS = "Members"
    TAB_PROPOSALS = "Pending Proposals"

    # Local state
    PROPOSAL_COUNTER_PATH = os.getenv("PROPOSAL_COUNTER_PATH", "data/proposal_counter.json")

config = Config()

def validate_config() -> list[str]:
    """Returns a list of problems, empty if all good."""
    problems = []
    if not config.DISCORD_TOKEN:
        problems.append("DISCORD_TOKEN is missing.")
    if not config.GUILD_ID:
        problems.append("GUILD_ID is missing or invalid.")
    if not config.SHEET_ID:
        problems.append("SHEET_ID is missing.")
    if not os.path.exists(config.GOOGLE_CREDENTIALS_PATH):
        problems.append(f"Google credentials file not found at '{config.GOOGLE_CREDENTIALS_PATH}'.")
    if not config.PROMOTION_RECOMMENDATIONS_CHANNEL_ID:
        problems.append("PROMOTION_RECOMMENDATIONS_CHANNEL_ID is missing.")
    if not config.PROMOTIONS_ANNOUNCE_CHANNEL_ID:
        problems.append("PROMOTIONS_ANNOUNCE_CHANNEL_ID is missing.")
    if not config.OFFICER_ROLE_ID:
        problems.append("OFFICER_ROLE_ID is missing.")
    if not config.COMMAND_ROLE_ID:
        problems.append("COMMAND_ROLE_ID is missing.")
    return problems