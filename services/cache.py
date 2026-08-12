"""
In-memory cache for Ranks and Members data, refreshed on demand or on a timer.
This avoids hammering the Sheets API on every command invocation.
"""
import asyncio
import time
from dataclasses import dataclass, field

from services.sheets import sheets_service
from config import config

CACHE_TTL_SECONDS = 60


@dataclass
class RankInfo:
    division: str
    order: int
    abbreviation: str
    full_name: str
    paygrade: str
    role_id: int
    color_hex: str


@dataclass
class MemberInfo:
    user_id: str
    display_name: str
    username: str
    division: str
    rank_abbreviation: str
    last_promotion_date: str
    join_date: str
    notes: str


class DataCache:
    def __init__(self):
        self._ranks: list[RankInfo] = []
        self._members: dict[str, MemberInfo] = {}
        self._last_refresh: float = 0.0
        self._lock = asyncio.Lock()

    async def refresh(self, force: bool = False):
        async with self._lock:
            if not force and (time.time() - self._last_refresh) < CACHE_TTL_SECONDS:
                return
            rank_records = await sheets_service.get_all_records(config.TAB_RANKS)
            member_records = await sheets_service.get_all_records(config.TAB_MEMBERS)

            ranks = []
            for r in rank_records:
                try:
                    ranks.append(RankInfo(
                        division=str(r.get("Division", "")).strip(),
                        order=int(r.get("Order", 0) or 0),
                        abbreviation=str(r.get("Rank Abbreviation", "")).strip(),
                        full_name=str(r.get("Full Name", "")).strip(),
                        paygrade=str(r.get("Paygrade", "")).strip(),
                        role_id=int(r.get("Discord Role ID", 0) or 0),
                        color_hex=str(r.get("Color (HEX)", "")).strip(),
                    ))
                except (ValueError, TypeError):
                    continue

            members = {}
            for m in member_records:
                uid = str(m.get("Discord User ID", "")).strip()
                if not uid:
                    continue
                members[uid] = MemberInfo(
                    user_id=uid,
                    display_name=str(m.get("Display Name", "")).strip(),
                    username=str(m.get("Discord Username", "")).strip(),
                    division=str(m.get("Division", "")).strip(),
                    rank_abbreviation=str(m.get("Rank Abbreviation", "")).strip(),
                    last_promotion_date=str(m.get("Date of Last Promotion", "")).strip(),
                    join_date=str(m.get("Server Join Date", "")).strip(),
                    notes=str(m.get("Notes", "")).strip(),
                )

            self._ranks = ranks
            self._members = members
            self._last_refresh = time.time()

    async def get_ranks(self) -> list[RankInfo]:
        await self.refresh()
        return self._ranks

    async def get_members(self) -> dict[str, MemberInfo]:
        await self.refresh()
        return self._members

    async def get_member(self, user_id: str) -> MemberInfo | None:
        await self.refresh()
        return self._members.get(str(user_id))

    def get_rank(self, division: str, abbreviation: str) -> RankInfo | None:
        for r in self._ranks:
            if r.division == division and r.abbreviation == abbreviation:
                return r
        return None

    def get_division_ranks_sorted(self, division: str) -> list[RankInfo]:
        return sorted(
            [r for r in self._ranks if r.division == division],
            key=lambda r: r.order,
        )

    def get_next_rank(self, division: str, current_abbrev: str) -> RankInfo | None:
        ordered = self.get_division_ranks_sorted(division)
        for i, r in enumerate(ordered):
            if r.abbreviation == current_abbrev and i + 1 < len(ordered):
                return ordered[i + 1]
        return None

    def get_previous_rank(self, division: str, current_abbrev: str) -> RankInfo | None:
        ordered = self.get_division_ranks_sorted(division)
        for i, r in enumerate(ordered):
            if r.abbreviation == current_abbrev and i - 1 >= 0:
                return ordered[i - 1]
        return None

    def invalidate(self):
        self._last_refresh = 0.0


data_cache = DataCache()