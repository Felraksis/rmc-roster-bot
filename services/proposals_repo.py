"""
CRUD helpers for the 'Pending Proposals' sheet tab.
Columns: Proposal ID | Target User ID | Submitter User ID | Current Rank |
         Proposed Rank | Submission Date | Approval Message ID |
         Last Reminder Date | Notes
"""
import datetime
from dataclasses import dataclass, field

from services.sheets import sheets_service
from config import config


@dataclass
class Proposal:
    proposal_id: str
    target_user_id: str
    submitter_user_ids: list[str]  # first = original submitter, rest = subscribers
    current_rank: str
    proposed_rank: str
    submission_date: str
    approval_message_id: str
    last_reminder_date: str
    notes: str

    @property
    def submitter_user_id(self) -> str:
        return self.submitter_user_ids[0] if self.submitter_user_ids else ""

    @property
    def subscriber_ids(self) -> list[str]:
        return self.submitter_user_ids[1:]

    def to_row_dict(self) -> dict:
        return {
            "Proposal ID": self.proposal_id,
            "Target User ID": self.target_user_id,
            "Submitter User ID": ",".join(self.submitter_user_ids),
            "Current Rank": self.current_rank,
            "Proposed Rank": self.proposed_rank,
            "Submission Date": self.submission_date,
            "Approval Message ID": self.approval_message_id,
            "Last Reminder Date": self.last_reminder_date,
            "Notes": self.notes,
        }


def _record_to_proposal(r: dict) -> Proposal:
    raw_submitters = str(r.get("Submitter User ID", "")).strip()
    submitter_ids = [s.strip() for s in raw_submitters.split(",") if s.strip()]

    raw_id = r.get("Proposal ID", "")
    proposal_id = str(raw_id).strip()
    if proposal_id.isdigit():
        proposal_id = proposal_id.zfill(8)

    return Proposal(
        proposal_id=proposal_id,
        target_user_id=str(r.get("Target User ID", "")).strip(),
        submitter_user_ids=submitter_ids,
        current_rank=str(r.get("Current Rank", "")).strip(),
        proposed_rank=str(r.get("Proposed Rank", "")).strip(),
        submission_date=str(r.get("Submission Date", "")).strip(),
        approval_message_id=str(r.get("Approval Message ID", "")).strip(),
        last_reminder_date=str(r.get("Last Reminder Date", "")).strip(),
        notes=str(r.get("Notes", "")).strip(),
    )


class ProposalsRepo:
    async def get_all(self) -> list[Proposal]:
        records = await sheets_service.get_all_records(config.TAB_PROPOSALS)
        return [_record_to_proposal(r) for r in records]

    async def get_by_id(self, proposal_id: str) -> Proposal | None:
        proposals = await self.get_all()
        for p in proposals:
            if p.proposal_id == proposal_id:
                return p
        return None

    async def get_pending_for_target(self, target_user_id: str) -> Proposal | None:
        proposals = await self.get_all()
        for p in proposals:
            if p.target_user_id == str(target_user_id):
                return p
        return None

    async def create(self, proposal: Proposal) -> int:
        row = proposal.to_row_dict()
        headers = [
            "Proposal ID", "Target User ID", "Submitter User ID", "Current Rank",
            "Proposed Rank", "Submission Date", "Approval Message ID",
            "Last Reminder Date", "Notes",
        ]
        row_list = [row.get(h, "") for h in headers]
        guessed_row_number = await sheets_service.append_row(config.TAB_PROPOSALS, row_list)

        row_number = await self._verify_or_relocate_row(
            guessed_row_number, proposal.proposal_id
        )
        return row_number

    async def _verify_or_relocate_row(self, guessed_row_number: int, proposal_id: str) -> int:
        """Confirms the guessed row number actually holds the given proposal_id.

        Falls back to a full lookup by Proposal ID if the guess was wrong
        (e.g. due to sheet row_count quirks or concurrent writes).
        """
        actual_id = await sheets_service.get_cell_value(
            config.TAB_PROPOSALS, guessed_row_number, "Proposal ID"
        )
        if actual_id == proposal_id:
            return guessed_row_number

        # Guess was wrong — fall back to a definitive lookup.
        row_number = await sheets_service.find_row_by_column_value(
            config.TAB_PROPOSALS, "Proposal ID", proposal_id
        )
        if row_number is None:
            raise RuntimeError(
                f"Could not locate newly created proposal {proposal_id} in sheet "
                f"after append (guessed row {guessed_row_number})."
            )
        return row_number
    
    async def update(self, proposal: Proposal):
        row_number = await sheets_service.find_row_by_column_value(
            config.TAB_PROPOSALS, "Proposal ID", proposal.proposal_id
        )
        if row_number is None:
            import logging
            logging.getLogger(__name__).warning(
                f"update() could not find row for Proposal ID={proposal.proposal_id!r}; update skipped."
            )
            return
        await sheets_service.update_row(config.TAB_PROPOSALS, row_number, proposal.to_row_dict())

    async def delete(self, proposal_id: str):
        row_number = await sheets_service.find_row_by_column_value(
            config.TAB_PROPOSALS, "Proposal ID", proposal_id
        )
        if row_number is None:
            return
        await sheets_service.delete_row(config.TAB_PROPOSALS, row_number)

    async def add_subscriber(self, proposal: Proposal, user_id: str) -> Proposal:
        if user_id not in proposal.submitter_user_ids:
            proposal.submitter_user_ids.append(user_id)
            await self.update(proposal)
        return proposal

    async def remove_subscriber(self, proposal: Proposal, user_id: str) -> Proposal:
        if user_id in proposal.submitter_user_ids[1:]:
            proposal.submitter_user_ids.remove(user_id)
            await self.update(proposal)
        return proposal


proposals_repo = ProposalsRepo()