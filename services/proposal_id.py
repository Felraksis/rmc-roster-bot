"""
Tracks the last-used Proposal ID counter locally (not in the sheet),
since proposals are deleted after resolution and we can't derive the
next ID from row count. Only incremented when a proposal is ACTUALLY
submitted (not when an officer merely opens the widget).
"""
import json
import os
import asyncio

from config import config

_lock = asyncio.Lock()

def _read_sync() -> int:
    if not os.path.exists(config.PROPOSAL_COUNTER_PATH):
        return 0
    try:
        with open(config.PROPOSAL_COUNTER_PATH, "r") as f:
            data = json.load(f)
            return int(data.get("last_id", 0))
    except (json.JSONDecodeError, ValueError):
        return 0

def _write_sync(value: int):
    os.makedirs(os.path.dirname(config.PROPOSAL_COUNTER_PATH) or ".", exist_ok=True)
    with open(config.PROPOSAL_COUNTER_PATH, "w") as f:
        json.dump({"last_id": value}, f)

async def get_next_proposal_id() -> str:
    """Atomically increments and returns the next Proposal ID as 8-digit hex."""
    async with _lock:
        current = await asyncio.to_thread(_read_sync)
        next_val = current + 1
        await asyncio.to_thread(_write_sync, next_val)
        return f"{next_val:08X}"