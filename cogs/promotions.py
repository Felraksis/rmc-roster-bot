"""
Promotion recommendation workflow.

Flow:
1. An embed with a "Create Proposal" button sits in PROMOTION_RECOMMENDATIONS_CHANNEL_ID.
2. NCOs/Officers click it -> ephemeral session starts -> they pick a target member
   via a dropdown (autocomplete-style select built from cached members) -> they
   pick a proposed rank (recommended next rank pre-filled, editable via select) ->
   they add optional notes -> they hit "Request Promotion" -> a confirmation modal
   ("Type Y to confirm") pops up.
3. On confirm: a Proposal ID is finally assigned (only now, not before), the row
   is written to the "Pending Proposals" sheet, and a review embed with
   Accept/Deny/Edit buttons is posted in PROMOTION_RECOMMENDATIONS_CHANNEL_ID
   for Command to action. The submitting officer's ephemeral message is updated
   to reflect "submitted, pending review" and they get a DM.
4. Command (COMMAND_ROLE_ID) actions Accept/Deny/Edit on that review embed.
   - Accept: sheet + Discord roles + nickname updated, announcement posted,
     submitter/subscribers DM'd, proposal deleted from Pending Proposals.
   - Deny: nothing changed, submitter/subscribers DM'd, proposal deleted.
   - Edit: opens a modal to change the proposed rank/notes, re-posts updated
     review embed, submitter/subscribers DM'd about the edit.
5. If an Officer tries to create a second proposal for a member who already
   has one pending, they're blocked and offered a Subscribe/Unsubscribe toggle
   instead.
6. A background task reminds Command every 7+ days about unresolved proposals
   by pinging in COMMAND_CHANNEL_ID with a link to the review message.
"""
import datetime
import logging

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import config
from services.cache import data_cache
from services.proposals_repo import proposals_repo, Proposal
from services.proposal_id import get_next_proposal_id
from services.sheets import sheets_service

logger = logging.getLogger("milsim-bot.promotions")

REMINDER_INTERVAL_DAYS = 7
SESSION_TIMEOUT_SECONDS = 300  # 5 minutes

# Loading / status emojis
EMOJI_LOADING = "<a:loadgrey:1537053143332814949>"
EMOJI_SUCCESS = "<:acceptround:1537053141428600957>"
EMOJI_FAIL = "<:unabletoload:1537053139935436871>"
EMOJI_DENY = "<:cancelround:1537053155953606666>"

DIVISION_FULL_NAMES = {
    "RMC": "Royal Marines Commandos",
    "QRH": "Queens Royal Hussars",
    "RN": "Royal Navy",
}


def _parse_color(hex_str: str) -> discord.Color:
    try:
        hex_str = (hex_str or "").strip().lstrip("#")
        if not hex_str:
            return discord.Color.blurple()
        return discord.Color(int(hex_str, 16))
    except ValueError:
        return discord.Color.blurple()


def _now_str() -> str:
    return datetime.datetime.utcnow().strftime("%Y-%m-%d")


def _message_link(guild_id: int, channel_id: int, message_id: str) -> str:
    return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"


def _is_officer(member: discord.Member) -> bool:
    return any(r.id == config.OFFICER_ROLE_ID for r in member.roles)


def _is_command(member: discord.Member) -> bool:
    return any(r.id == config.COMMAND_ROLE_ID for r in member.roles)


def _is_staff(member: discord.Member) -> bool:
    return _is_officer(member) or _is_command(member)


# ---------------------------------------------------------------------------
# In-memory session for the "create proposal" widget flow
# ---------------------------------------------------------------------------

class ProposalSession:
    """Tracks one officer's in-progress proposal creation. Not yet persisted."""

    def __init__(self, officer_id: int):
        self.officer_id = officer_id
        self.created_at = discord.utils.utcnow()
        self.target_user_id: str | None = None
        self.target_display_name: str | None = None
        self.division: str | None = None
        self.current_rank_abbrev: str | None = None
        self.proposed_rank_abbrev: str | None = None
        self.notes: str = ""
        self.blocked_existing_proposal: Proposal | None = None


# Active sessions keyed by officer user ID (one active session per officer at a time)
active_sessions: dict[int, ProposalSession] = {}


# ---------------------------------------------------------------------------
# Embed builders
# ---------------------------------------------------------------------------

def build_widget_intro_embed() -> discord.Embed:
    return discord.Embed(
        title="Promotion / Demotion Recommendations",
        description="Click the button below to submit a rank change recommendation "
                    "for a member of your division.",
        color=discord.Color.blurple(),
    )


async def build_summary_embed(session: ProposalSession, guild: discord.Guild) -> discord.Embed:
    """Ephemeral-side summary embed shown to the officer while building the proposal."""
    if session.target_user_id is None:
        return discord.Embed(
            title="New Promotion Recommendation",
            description="Select a member from the dropdown below to begin.",
            color=discord.Color.blurple(),
        )

    rank = data_cache.get_rank(session.division, session.current_rank_abbrev)
    proposed_rank = data_cache.get_rank(session.division, session.proposed_rank_abbrev) \
        if session.proposed_rank_abbrev else None

    color = _parse_color(rank.color_hex) if rank else discord.Color.blurple()

    is_promotion = True
    if rank and proposed_rank:
        is_promotion = proposed_rank.order >= rank.order

    action_word = "Promotion" if is_promotion else "Demotion"
    division_full = DIVISION_FULL_NAMES.get(session.division, session.division)

    embed = discord.Embed(
        title=f"{action_word} Recommendation — {session.target_display_name}",
        color=color,
    )

    discord_member = guild.get_member(int(session.target_user_id))
    if discord_member:
        embed.set_thumbnail(url=discord_member.display_avatar.url)

    embed.add_field(name="Division", value=division_full, inline=True)
    embed.add_field(
        name="Current Rank",
        value=rank.full_name if rank else session.current_rank_abbrev or "—",
        inline=True,
    )
    embed.add_field(
        name="Proposed Rank",
        value=proposed_rank.full_name if proposed_rank else "*Not selected*",
        inline=True,
    )
    embed.add_field(name="Notes", value=session.notes or "*None*", inline=False)

    if session.blocked_existing_proposal:
        p = session.blocked_existing_proposal
        embed.add_field(
            name="⚠️ Existing Pending Proposal",
            value=(
                f"This member already has a pending proposal (`#{p.proposal_id}`). "
                f"You cannot submit a new one until it's resolved.\n"
                f"Use the button below to subscribe/unsubscribe for updates instead."
            ),
            inline=False,
        )

    return embed


async def build_review_embed(proposal: Proposal, guild: discord.Guild) -> discord.Embed:
    """The embed posted in the recommendations channel for Command to review."""
    member_info = await data_cache.get_member(proposal.target_user_id)
    division = member_info.division if member_info else "—"
    rank = data_cache.get_rank(division, proposal.current_rank)
    proposed_rank = data_cache.get_rank(division, proposal.proposed_rank)

    is_promotion = True
    if rank and proposed_rank:
        is_promotion = proposed_rank.order >= rank.order
    action_word = "Promotion" if is_promotion else "Demotion"
    color = _parse_color(proposed_rank.color_hex) if proposed_rank else discord.Color.blurple()

    division_full = DIVISION_FULL_NAMES.get(division, division)
    display_name = member_info.display_name if member_info else proposal.target_user_id

    embed = discord.Embed(
        title=f"{action_word} Recommendation — [{division}] {display_name}",
        color=color,
    )
    embed.description = f"Proposal ID: `#{proposal.proposal_id}`"

    discord_member = guild.get_member(int(proposal.target_user_id))
    if discord_member:
        embed.set_thumbnail(url=discord_member.display_avatar.url)

    embed.add_field(name="Division", value=division_full, inline=True)
    embed.add_field(
        name="Current Rank",
        value=rank.full_name if rank else proposal.current_rank,
        inline=True,
    )
    embed.add_field(
        name="Proposed Rank",
        value=proposed_rank.full_name if proposed_rank else proposal.proposed_rank,
        inline=True,
    )
    if proposed_rank:
        embed.add_field(name="Paygrade", value=proposed_rank.paygrade, inline=True)
    embed.add_field(
        name="Last Promotion Date",
        value=member_info.last_promotion_date if member_info else "—",
        inline=True,
    )
    embed.add_field(
        name="Join Date",
        value=member_info.join_date if member_info else "—",
        inline=True,
    )
    embed.add_field(name="Notes", value=proposal.notes or "*None*", inline=False)

    submitter_mentions = ", ".join(f"<@{uid}>" for uid in proposal.submitter_user_ids)
    embed.add_field(name="Submitted By", value=submitter_mentions or "—", inline=False)
    embed.add_field(name="Submitted On", value=proposal.submission_date, inline=True)

    embed.set_footer(text="Command: Accept, Deny, or Edit this recommendation below.")

    return embed


# ---------------------------------------------------------------------------
# Modals
# ---------------------------------------------------------------------------

class ConfirmSubmitModal(discord.ui.Modal, title="Confirm Submission"):
    confirmation = discord.ui.TextInput(
        label="Type Y to confirm submission",
        placeholder="Y",
        max_length=1,
        required=True,
    )

    def __init__(self, session: ProposalSession, widget_view: "CreateProposalWidgetView"):
        super().__init__()
        self.session = session
        self.widget_view = widget_view

    async def on_submit(self, interaction: discord.Interaction):
        if self.confirmation.value.strip().upper() != "Y":
            await interaction.response.send_message(
                "Submission cancelled — you did not type `Y`.", ephemeral=True
            )
            return

        # Defer immediately to avoid the 3s modal ack timeout while we do slow work.
        await interaction.response.defer(ephemeral=True, thinking=False)
        await self.widget_view.finalize_submission(interaction, self.session)


class EditProposalModal(discord.ui.Modal, title="Edit Recommendation"):
    proposed_rank_abbrev = discord.ui.TextInput(
        label="Proposed Rank Abbreviation",
        required=True,
        max_length=20,
    )
    notes = discord.ui.TextInput(
        label="Notes",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=500,
    )

    def __init__(self, proposal: Proposal, cog: "PromotionsCog"):
        super().__init__()
        self.proposal = proposal
        self.cog = cog
        self.proposed_rank_abbrev.default = proposal.proposed_rank
        self.notes.default = proposal.notes

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)  # shows "Bot is thinking..."

        member_info = await data_cache.get_member(self.proposal.target_user_id)
        division = member_info.division if member_info else None
        new_rank = data_cache.get_rank(division, self.proposed_rank_abbrev.value.strip())
        if new_rank is None:
            await interaction.followup.send(
                f"{EMOJI_FAIL} Rank abbreviation `{self.proposed_rank_abbrev.value}` not found for division "
                f"`{division}`. Edit cancelled.",
                ephemeral=True,
            )
            return

        self.proposal.proposed_rank = new_rank.abbreviation
        self.proposal.notes = self.notes.value.strip()
        await proposals_repo.update(self.proposal)

        await self.cog.refresh_review_message(interaction.guild, self.proposal)
        await self.cog.notify_subscribers(
            self.proposal,
            f"✏️ Your proposal `#{self.proposal.proposal_id}` for "
            f"**{member_info.display_name if member_info else self.proposal.target_user_id}** "
            f"was edited by Command. New proposed rank: **{new_rank.full_name}**.",
        )

        await interaction.followup.send(
            f"{EMOJI_SUCCESS} Proposal `#{self.proposal.proposal_id}` updated.", ephemeral=True
        )


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------

class MemberSelect(discord.ui.Select):
    def __init__(self, session: ProposalSession, members: dict):
        options = []
        for uid, info in list(members.items())[:25]:
            label = f"{info.rank_abbreviation} {info.display_name}"[:100]
            options.append(discord.SelectOption(label=label, value=uid, description=info.division))
        super().__init__(
            placeholder="Select a member...",
            min_values=1,
            max_values=1,
            options=options or [discord.SelectOption(label="No members found", value="none")],
        )
        self.session = session

    async def callback(self, interaction: discord.Interaction):
        if self.values[0] == "none":
            await interaction.response.defer()
            return

        uid = self.values[0]
        info = await data_cache.get_member(uid)
        if info is None:
            await interaction.response.send_message("Member data not found.", ephemeral=True)
            return

        self.session.target_user_id = uid
        self.session.target_display_name = info.display_name
        self.session.division = info.division
        self.session.current_rank_abbrev = info.rank_abbreviation

        existing = await proposals_repo.get_pending_for_target(uid)
        self.session.blocked_existing_proposal = existing

        if existing is None:
            next_rank = data_cache.get_next_rank(info.division, info.rank_abbreviation)
            self.session.proposed_rank_abbrev = next_rank.abbreviation if next_rank else None

        view = await CreateProposalWidgetView.create(self.session)
        embed = await build_summary_embed(self.session, interaction.guild)
        await interaction.response.edit_message(embed=embed, view=view)


class RankSelect(discord.ui.Select):
    def __init__(self, session: ProposalSession):
        ranks = data_cache.get_division_ranks_sorted(session.division) if session.division else []
        options = [
            discord.SelectOption(
                label=r.full_name[:100],
                value=r.abbreviation,
                default=(r.abbreviation == session.proposed_rank_abbrev),
            )
            for r in ranks
        ][:25]
        super().__init__(
            placeholder="Select proposed rank...",
            min_values=1,
            max_values=1,
            options=options or [discord.SelectOption(label="No ranks found", value="none")],
        )
        self.session = session

    async def callback(self, interaction: discord.Interaction):
        if self.values[0] == "none":
            await interaction.response.defer()
            return
        self.session.proposed_rank_abbrev = self.values[0]
        view = CreateProposalWidgetView(self.session)
        embed = await build_summary_embed(self.session, interaction.guild)
        await interaction.response.edit_message(embed=embed, view=view)


class NotesModal(discord.ui.Modal, title="Add Notes"):
    notes = discord.ui.TextInput(
        label="Notes (optional)",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=500,
    )

    def __init__(self, session: ProposalSession, widget_view: "CreateProposalWidgetView"):
        super().__init__()
        self.session = session
        self.widget_view = widget_view
        self.notes.default = session.notes

    async def on_submit(self, interaction: discord.Interaction):
        self.session.notes = self.notes.value.strip()
        embed = await build_summary_embed(self.session, interaction.guild)
        await interaction.response.edit_message(embed=embed, view=self.widget_view)


class CreateProposalWidgetView(discord.ui.View):
    """The ephemeral view an officer interacts with to build a proposal."""

    def __init__(self, session: ProposalSession):
        super().__init__(timeout=SESSION_TIMEOUT_SECONDS)
        self.session = session

        members_snapshot = {}
        self.add_item(MemberSelectPlaceholder())  # replaced dynamically below

        # We can't await in __init__, so member population happens via a
        # dedicated async factory method instead. See `create()`.

    @classmethod
    async def create(cls, session: ProposalSession) -> "CreateProposalWidgetView":
        view = cls.__new__(cls)
        discord.ui.View.__init__(view, timeout=SESSION_TIMEOUT_SECONDS)
        view.session = session

        members = await data_cache.get_members()
        view.add_item(MemberSelect(session, members))

        if session.target_user_id is not None and session.blocked_existing_proposal is None:
            view.add_item(RankSelect(session))
            view.add_item(view._notes_button())
            view.add_item(view._submit_button())
        elif session.blocked_existing_proposal is not None:
            view.add_item(view._subscribe_button())

        return view

    def _notes_button(self) -> discord.ui.Button:
        button = discord.ui.Button(label="Add Notes", style=discord.ButtonStyle.secondary)

        async def callback(interaction: discord.Interaction):
            await interaction.response.send_modal(NotesModal(self.session, self))

        button.callback = callback
        return button

    def _submit_button(self) -> discord.ui.Button:
        button = discord.ui.Button(label="Request Promotion", style=discord.ButtonStyle.success)

        async def callback(interaction: discord.Interaction):
            if self.session.blocked_existing_proposal is not None:
                await interaction.response.send_message(
                    "This member already has a pending proposal. You cannot submit.",
                    ephemeral=True,
                )
                return
            if self.session.proposed_rank_abbrev is None:
                await interaction.response.send_message(
                    "Please select a proposed rank first.", ephemeral=True
                )
                return
            await interaction.response.send_modal(ConfirmSubmitModal(self.session, self))

        button.callback = callback
        return button

    def _subscribe_button(self) -> discord.ui.Button:
        existing = self.session.blocked_existing_proposal
        button = discord.ui.Button(label="Subscribe / Unsubscribe to Updates", style=discord.ButtonStyle.primary)

        async def callback(interaction: discord.Interaction):
            proposal = await proposals_repo.get_by_id(existing.proposal_id)
            if proposal is None:
                await interaction.response.send_message(
                    "That proposal no longer exists.", ephemeral=True
                )
                return

            uid = str(interaction.user.id)
            if uid in proposal.subscriber_ids:
                await proposals_repo.remove_subscriber(proposal, uid)
                await interaction.response.send_message(
                    f"You have unsubscribed from updates on `#{proposal.proposal_id}`.",
                    ephemeral=True,
                )
            elif uid == proposal.submitter_user_id:
                await interaction.response.send_message(
                    "You are the original submitter of this proposal and are already notified.",
                    ephemeral=True,
                )
            else:
                await proposals_repo.add_subscriber(proposal, uid)
                await interaction.response.send_message(
                    f"You are now subscribed to updates on `#{proposal.proposal_id}`.",
                    ephemeral=True,
                )

        button.callback = callback
        return button

    async def finalize_submission(self, interaction: discord.Interaction, session: ProposalSession):
        # Immediately swap the ephemeral widget to a loading state — the modal's
        # `defer()` already ack'd the interaction, but the *message* still shows
        # the old summary embed + buttons until we edit it.
        try:
            await interaction.edit_original_response(
                content=f"{EMOJI_LOADING} Submitting your recommendation, please wait...",
                embed=None,
                view=None,
            )
        except discord.NotFound:
            pass

        # Re-check for race conditions right before assigning an ID.
        existing = await proposals_repo.get_pending_for_target(session.target_user_id)
        if existing is not None:
            await self._resolve_final_message(
                interaction,
                f"{EMOJI_FAIL} Someone else just submitted a proposal for this member "
                f"(`#{existing.proposal_id}`). Your submission was cancelled.",
            )
            return

        try:
            proposal_id = await get_next_proposal_id()
            proposal = Proposal(
                proposal_id=proposal_id,
                target_user_id=session.target_user_id,
                submitter_user_ids=[str(session.officer_id)],
                current_rank=session.current_rank_abbrev,
                proposed_rank=session.proposed_rank_abbrev,
                submission_date=_now_str(),
                approval_message_id="",
                last_reminder_date="",
                notes=session.notes,
            )
            row_number = await proposals_repo.create(proposal)

            cog: PromotionsCog = interaction.client.get_cog("PromotionsCog")
            review_message = await cog.post_review_message(interaction.guild, proposal)

            proposal.approval_message_id = str(review_message.id)
            await sheets_service.update_row(config.TAB_PROPOSALS, row_number, proposal.to_row_dict())
        except Exception:
            logger.exception("Failed to finalize proposal submission for officer %s", session.officer_id)
            await self._resolve_final_message(
                interaction,
                f"{EMOJI_FAIL} Something went wrong while submitting your recommendation. "
                f"Please try again or contact command staff.",
            )
            return

        await self._resolve_final_message(
            interaction,
            f"{EMOJI_SUCCESS} Your recommendation `#{proposal.proposal_id}` has been submitted "
            f"and is now pending review by Command.",
        )

        try:
            officer = interaction.user
            await officer.send(
                f"Your promotion recommendation `#{proposal.proposal_id}` for "
                f"**{session.target_display_name}** has been submitted and is "
                f"pending review by Command."
            )
        except discord.Forbidden:
            pass

        active_sessions.pop(session.officer_id, None)

    async def _resolve_final_message(self, interaction: discord.Interaction, content: str):
        """Edit the original ephemeral message; fall back to a followup if the token's dead."""
        try:
            await interaction.edit_original_response(content=content, embed=None, view=None)
        except discord.NotFound:
            await interaction.followup.send(content, ephemeral=True)
    
    async def on_timeout(self):
        active_sessions.pop(self.session.officer_id, None)


class MemberSelectPlaceholder(discord.ui.Select):
    """Never actually used; placeholder to satisfy sync __init__. Replaced by create()."""
    def __init__(self):
        super().__init__(placeholder="Loading...", options=[discord.SelectOption(label="...", value="...")])

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()


class OpenWidgetView(discord.ui.View):
    """Persistent view attached to the intro embed in the recommendations channel."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Create Proposal",
        style=discord.ButtonStyle.primary,
        custom_id="promotions:create_proposal",
    )
    async def create_proposal(self, interaction: discord.Interaction, button: discord.ui.Button):
        member = interaction.user
        if not isinstance(member, discord.Member) or not _is_officer(member):
            await interaction.response.send_message(
                "Only staff with the Officer role can create promotion recommendations.",
                ephemeral=True,
            )
            return

        existing_session = active_sessions.get(member.id)
        if existing_session is not None:
            expires_at = existing_session.created_at + datetime.timedelta(seconds=SESSION_TIMEOUT_SECONDS)
            expires_ts = int(expires_at.timestamp())
            await interaction.response.send_message(
                f"You already have an active proposal session in progress. "
                f"It will expire <t:{expires_ts}:R>.",
                ephemeral=True,
            )
            return

        session = ProposalSession(officer_id=member.id)
        active_sessions[member.id] = session

        view = await CreateProposalWidgetView.create(session)
        embed = await build_summary_embed(session, interaction.guild)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


class ReviewActionsView(discord.ui.View):
    """Persistent view attached to each review embed in the recommendations channel."""

    def __init__(self, proposal_id: str):
        super().__init__(timeout=None)
        self.proposal_id = proposal_id

        accept_btn = discord.ui.Button(
            label="Accept", style=discord.ButtonStyle.success,
            custom_id=f"promotions:accept:{proposal_id}",
        )
        deny_btn = discord.ui.Button(
            label="Deny", style=discord.ButtonStyle.danger,
            custom_id=f"promotions:deny:{proposal_id}",
        )
        edit_btn = discord.ui.Button(
            label="Edit", style=discord.ButtonStyle.secondary,
            custom_id=f"promotions:edit:{proposal_id}",
        )

        accept_btn.callback = self._make_callback(self._accept)
        deny_btn.callback = self._make_callback(self._deny)
        edit_btn.callback = self._make_callback(self._edit)

        self.add_item(accept_btn)
        self.add_item(deny_btn)
        self.add_item(edit_btn)

    def _make_callback(self, handler):
        async def callback(interaction: discord.Interaction):
            member = interaction.user
            if not isinstance(member, discord.Member) or not _is_command(member):
                await interaction.response.send_message(
                    "Only Command may action promotion recommendations.", ephemeral=True
                )
                return
            await handler(interaction)
        return callback

    async def _accept(self, interaction: discord.Interaction):
        logger.info(f"[_accept] Looking up proposal_id={self.proposal_id!r}")
        cog: PromotionsCog = interaction.client.get_cog("PromotionsCog")
        proposal = await proposals_repo.get_by_id(self.proposal_id)
        if proposal is None:
            logger.warning(f"[_accept] Proposal not found for proposal_id={self.proposal_id!r}")
            await interaction.response.send_message("Proposal not found (already resolved?).", ephemeral=True)
            return
        logger.info(f"[_accept] Found proposal: {proposal.to_row_dict()}")

        await interaction.response.defer()
        # Show loading state on the actual review message right away.
        try:
            await interaction.message.edit(
                content=f"{EMOJI_LOADING} Processing acceptance...", view=None
            )
        except discord.HTTPException:
            pass

        await cog.accept_proposal(interaction.guild, proposal, interaction.message, interaction.user)


    async def _deny(self, interaction: discord.Interaction):
        cog: PromotionsCog = interaction.client.get_cog("PromotionsCog")
        proposal = await proposals_repo.get_by_id(self.proposal_id)
        if proposal is None:
            await interaction.response.send_message("Proposal not found (already resolved?).", ephemeral=True)
            return

        await interaction.response.defer()
        try:
            await interaction.message.edit(
                content=f"{EMOJI_LOADING} Processing denial...", view=None
            )
        except discord.HTTPException:
            pass

        await cog.deny_proposal(interaction.guild, proposal, interaction.message, interaction.user)

    async def _edit(self, interaction: discord.Interaction):
        logger.info(f"[_edit] Looking up proposal_id={self.proposal_id!r}")
        proposal = await proposals_repo.get_by_id(self.proposal_id)
        if proposal is None:
            logger.warning(f"[_edit] Proposal not found for proposal_id={self.proposal_id!r}")
            await interaction.response.send_message("Proposal not found (already resolved?).", ephemeral=True)
            return
        logger.info(f"[_edit] Found proposal: {proposal.to_row_dict()}")
        cog: PromotionsCog = interaction.client.get_cog("PromotionsCog")
        await interaction.response.send_modal(EditProposalModal(proposal, cog))


# ---------------------------------------------------------------------------
# Cog
# ---------------------------------------------------------------------------

class PromotionsCog(commands.Cog, name="PromotionsCog"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.reminder_loop.start()

    def cog_unload(self):
        self.reminder_loop.cancel()

    async def cog_load(self):
        # Register persistent views so buttons survive restarts.
        self.bot.add_view(OpenWidgetView())
        proposals = await proposals_repo.get_all()
        for p in proposals:
            if p.approval_message_id:
                self.bot.add_view(ReviewActionsView(p.proposal_id))

    # -----------------------------------------------------------------
    # Posting / refreshing embeds
    # -----------------------------------------------------------------

    async def post_review_message(self, guild: discord.Guild, proposal: Proposal) -> discord.Message:
        channel = guild.get_channel(config.PROMOTION_RECOMMENDATIONS_CHANNEL_ID)
        embed = await build_review_embed(proposal, guild)
        view = ReviewActionsView(proposal.proposal_id)
        message = await channel.send(embed=embed, view=view)
        return message

    async def refresh_review_message(self, guild: discord.Guild, proposal: Proposal):
        channel = guild.get_channel(config.PROMOTION_RECOMMENDATIONS_CHANNEL_ID)
        if not proposal.approval_message_id:
            return
        try:
            message = await channel.fetch_message(int(proposal.approval_message_id))
        except (discord.NotFound, discord.HTTPException):
            return
        embed = await build_review_embed(proposal, guild)
        await message.edit(embed=embed)

    async def notify_subscribers(self, proposal: Proposal, content: str):
        for uid in proposal.submitter_user_ids:
            try:
                user = await self.bot.fetch_user(int(uid))
                await user.send(content)
            except (discord.Forbidden, discord.HTTPException, ValueError):
                continue

    # -----------------------------------------------------------------
    # Accept / Deny logic
    # -----------------------------------------------------------------

    async def accept_proposal(
        self,
        guild: discord.Guild,
        proposal: Proposal,
        review_message: discord.Message,
        decided_by: discord.Member = None,
    ):
        member_info = await data_cache.get_member(proposal.target_user_id)
        if member_info is None:
            await review_message.channel.send(
                f"⚠️ Could not accept `#{proposal.proposal_id}` — member no longer found in sheet."
            )
            return

        old_rank = data_cache.get_rank(member_info.division, proposal.current_rank)
        new_rank = data_cache.get_rank(member_info.division, proposal.proposed_rank)
        if new_rank is None:
            await review_message.channel.send(
                f"⚠️ Could not accept `#{proposal.proposal_id}` — proposed rank not found in Ranks sheet."
            )
            return

        is_promotion = old_rank is None or new_rank.order >= old_rank.order

        discord_member = guild.get_member(int(proposal.target_user_id))
        if discord_member is None:
            await review_message.channel.send(
                f"⚠️ Could not accept `#{proposal.proposal_id}` — member is not currently in this server."
            )
            return

        old_role = guild.get_role(old_rank.role_id) if (old_rank and old_rank.role_id) else None
        new_role = guild.get_role(new_rank.role_id) if new_rank.role_id else None

        # --- Hierarchy check BEFORE touching sheet/roles ---
        if new_role is not None and new_role >= guild.me.top_role:
            logger.error(
                f"[accept_proposal] Bot's top role ({guild.me.top_role}) is not above "
                f"target role ({new_role}). Cannot assign for proposal #{proposal.proposal_id}."
            )
            await review_message.channel.send(
                f"⚠️ Could not accept `#{proposal.proposal_id}` — I can't assign **{new_role.name}** "
                f"because my role needs to be moved above it in Server Settings → Roles. "
                f"Nothing was changed; re-click Accept once fixed."
            )
            return

        # --- Attempt Discord role changes first ---
        try:
            if old_role and old_role in discord_member.roles:
                await discord_member.remove_roles(old_role, reason="Rank change")
            if new_role:
                await discord_member.add_roles(new_role, reason="Rank change")
        except (discord.Forbidden, discord.HTTPException):
            logger.exception(
                f"[accept_proposal] Failed to modify roles for {discord_member} on proposal #{proposal.proposal_id}."
            )
            await review_message.channel.send(
                f"⚠️ Discord error while changing roles for <@{discord_member.id}>. "
                f"Promotion **not** applied for `#{proposal.proposal_id}`."
            )
            return

        try:
            new_nick = f"{new_rank.abbreviation}. {member_info.display_name}"
            await discord_member.edit(nick=new_nick, reason="Rank change")
        except discord.Forbidden:
            pass

        # --- Update sheet (only after roles succeed) ---
        from services.sheets import sheets_service
        row_number = await sheets_service.find_row_by_column_value(
            config.TAB_MEMBERS, "Discord User ID", proposal.target_user_id
        )
        if row_number:
            try:
                await sheets_service.update_row(
                    config.TAB_MEMBERS,
                    row_number,
                    {
                        "Rank Abbreviation": new_rank.abbreviation,
                        "Date of Last Promotion": _now_str(),
                    },
                )
            except Exception:
                logger.exception(
                    f"[accept_proposal] Roles changed but failed to update sheet for {proposal.proposal_id}."
                )
                await review_message.channel.send(
                    f"⚠️ Roles were updated for <@{discord_member.id}>, but I failed to update the Members sheet. "
                    f"Please update it manually for `#{proposal.proposal_id}`."
                )
        data_cache.invalidate()
        await data_cache.refresh(force=True)

        # --- Announcement ---
        announce_channel = guild.get_channel(config.PROMOTIONS_ANNOUNCE_CHANNEL_ID)
        action_word = "promoted" if is_promotion else "demoted"
        old_rank_label = old_rank.full_name if old_rank else proposal.current_rank
        if announce_channel:
            await announce_channel.send(
                f"**{old_rank_label} {member_info.display_name}** has been {action_word} "
                f"to **{new_rank.full_name}**!"
            )

        # --- Notify submitter/subscribers ---
        await self.notify_subscribers(
            proposal,
            f"✅ Your proposal `#{proposal.proposal_id}` for **{member_info.display_name}** "
            f"was **accepted**. New rank: **{new_rank.full_name}**.",
        )

        # --- Log decision on review message, keep embed, remove buttons ---
        await self._finalize_review_message(
            review_message,
            accepted=True,
            decided_by=decided_by,
            detail=f"New rank: **{new_rank.full_name}**",
        )
        await proposals_repo.delete(proposal.proposal_id)

    async def deny_proposal(
        self,
        guild: discord.Guild,
        proposal: Proposal,
        review_message: discord.Message,
        decided_by: discord.Member = None,
    ):
        member_info = await data_cache.get_member(proposal.target_user_id)
        member_label = member_info.display_name if member_info else f"<@{proposal.target_user_id}>"

        await self.notify_subscribers(
            proposal,
            f"❌ Your proposal `#{proposal.proposal_id}` for **{member_label}** was **denied**.",
        )

        await self._finalize_review_message(
            review_message,
            accepted=False,
            decided_by=decided_by,
        )
        await proposals_repo.delete(proposal.proposal_id)

    async def _finalize_review_message(
        self,
        review_message: discord.Message,
        accepted: bool,
        decided_by: discord.Member = None,
        detail: str = None,
    ):
        embed = review_message.embeds[0].copy() if review_message.embeds else discord.Embed()
        embed.color = discord.Color.green() if accepted else discord.Color.red()

        decided_by_str = decided_by.mention if decided_by else "Unknown"
        timestamp_str = discord.utils.format_dt(discord.utils.utcnow(), style="f")

        decision_value = f"{'✅ **Accepted**' if accepted else '❌ **Denied**'}\n"
        decision_value += f"By: {decided_by_str}\n"
        decision_value += f"At: {timestamp_str}"
        if detail:
            decision_value += f"\n{detail}"

        embed.add_field(name="Decision", value=decision_value, inline=False)

        await review_message.edit(embed=embed, content=None, view=None)

    # -----------------------------------------------------------------
    # Reminder loop
    # -----------------------------------------------------------------

    @tasks.loop(hours=24)
    async def reminder_loop(self):
        try:
            proposals = await proposals_repo.get_all()
        except Exception:
            logger.exception("Failed to fetch proposals for reminder loop.")
            return

        guild = self.bot.get_guild(config.GUILD_ID)
        if guild is None:
            return

        command_channel = guild.get_channel(config.COMMAND_CHANNEL_ID)
        if command_channel is None:
            return

        today = datetime.date.today()

        for proposal in proposals:
            if not proposal.submission_date:
                continue
            try:
                submitted = datetime.datetime.strptime(proposal.submission_date, "%Y-%m-%d").date()
            except ValueError:
                continue

            reference_date = submitted
            if proposal.last_reminder_date:
                try:
                    reference_date = datetime.datetime.strptime(
                        proposal.last_reminder_date, "%Y-%m-%d"
                    ).date()
                except ValueError:
                    pass

            days_since = (today - reference_date).days
            if days_since < REMINDER_INTERVAL_DAYS:
                continue

            if not proposal.approval_message_id:
                continue

            link = _message_link(
                guild.id, config.PROMOTION_RECOMMENDATIONS_CHANNEL_ID, proposal.approval_message_id
            )
            await command_channel.send(
                f"⏰ **Reminder:** Proposal [`#{proposal.proposal_id}`]({link}) "
                f"has been pending for {REMINDER_INTERVAL_DAYS}+ days.\n<@&{config.COMMAND_ROLE_ID}>"
            )

            proposal.last_reminder_date = today.strftime("%Y-%m-%d")
            await proposals_repo.update(proposal)

    @reminder_loop.before_loop
    async def before_reminder_loop(self):
        await self.bot.wait_until_ready()

    # -----------------------------------------------------------------
    # Setup command to post the intro widget (run once per channel)
    # -----------------------------------------------------------------

    @app_commands.command(
        name="setup_promotions",
        description="(Command only) Post the promotion recommendation widget in this channel.",
    )
    async def setup_promotions(self, interaction: discord.Interaction):
        member = interaction.user
        if not isinstance(member, discord.Member) or not _is_command(member):
            await interaction.response.send_message(
                "Only Command may run this.", ephemeral=True
            )
            return

        embed = build_widget_intro_embed()
        view = OpenWidgetView()
        await interaction.channel.send(embed=embed, view=view)
        await interaction.response.send_message("Widget posted.", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(PromotionsCog(bot))