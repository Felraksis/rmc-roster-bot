# Milsim Rank & Promotion Bot

A Discord bot that manages member ranks, promotions, and demotions for a milsim community, backed by a Google Sheets database. Officers submit promotion/demotion recommendations through an interactive widget, and Command reviews and actions them (Accept/Deny/Edit) directly in Discord — automatically syncing Google Sheets, Discord roles, nicknames, and announcements.

## Features

- **Google Sheets–backed rank & member database** — ranks (full name, abbreviation, paygrade, Discord role ID) and members (current rank, division, join date, last promotion date) live in a shared spreadsheet, cached in-memory by the bot for fast lookups.
- **`/promote`-style recommendation workflow** — staff with the Officer role open a persistent widget, select a target member from a dropdown, get the division's next rank pre-filled (editable), add optional notes, and submit.
- **Confirmation step** — a "type `Y` to confirm" modal prevents accidental submissions before a Proposal ID is assigned.
- **Command review workflow** — a review embed with **Accept / Deny / Edit** buttons is posted for Command (`COMMAND_ROLE_ID`) to action.
  - **Accept:** updates the Sheets row, swaps Discord rank roles, updates nickname, posts an announcement, notifies the submitter/subscribers via DM, and removes the pending proposal.
  - **Deny:** notifies the submitter/subscribers via DM and removes the pending proposal, with no changes made.
  - **Edit:** lets Command adjust the proposed rank/notes and re-post the updated review embed.
- **Duplicate proposal protection** — if a member already has a pending proposal, a new submission is blocked, with an option to Subscribe/Unsubscribe to updates on the existing one instead.
- **Reminder loop** — a background task pings Command in a configured channel every 7+ days about unresolved proposals, linking directly to the review message.
- **Persistent views** — all buttons (widget open, review actions) survive bot restarts via `custom_id`-based persistent views re-registered on `cog_load`.
- **Ephemeral, session-based UI** — each officer's in-progress proposal is tracked in memory with a 5-minute timeout, shown to them via a live countdown using Discord's native relative timestamp format (`<t:UNIX:R>`).

## Project Structure

```
milsim-bot/
├── bot.py                      # Entry point, loads cogs, sets up persistent views
├── config.py                   # Loads .env — tokens, channel IDs, role IDs, sheet ID
├── .env                        # NOT committed — secrets
├── .gitignore                  # .env, credentials.json, __pycache__/
├── credentials.json            # Google service account key — NOT committed
├── requirements.txt
├── cogs/
│   ├── profile.py              # /profile command
│   ├── edit_user.py            # /edit-user command
│   └── promotions.py           # this cog handles:
│                                #   - persistent "submit recommendation" view
│                                #   - modal for name search
│                                #   - dropdown for fuzzy match selection
│                                #   - submission summary view + edit rank dropdown
│                                #   - approval stage view (confirm/deny/edit)
│                                #   - background task: 7-day stale reminder loop
├── services/
│   ├── sheets.py                # gspread wrapper: get/update Ranks, Members, Proposals
│   ├── cache.py                 # In-memory cache layer w/ TTL + manual invalidate
│   ├── proposal_id.py           # Sequential Proposal ID allocation
│   └── proposals_repo.py        # CRUD for pending proposals (Sheets-backed)
├── utils/
│   ├── embeds.py                # Shared embed builders (profile, promotion summary, announcement)
│   ├── discord_sync.py          # Role add/remove + nickname update helper, given user + rank
│   └── ranks.py                 # Role-check decorators (Officer, Command, or explicit role ID list)
└── README.md                    # Setup instructions (service account, bot perms, config)
```

## Setup

### 1. Google Service Account
1. Go to https://console.cloud.google.com/ and create a new project (or use an existing one).
2. Enable the **Google Sheets API** and **Google Drive API** for the project.
3. Go to **IAM & Admin > Service Accounts** > **Create Service Account**.
4. Give it any name (e.g., `milsim-bot`), no special roles needed, click through to finish.
5. Click into the new service account > **Keys** tab > **Add Key** > **Create new key** > JSON.
   This downloads a `.json` credentials file. **Never commit this file to GitHub.**
6. Rename it to `credentials.json` and place it in the project root (or update `GOOGLE_CREDENTIALS_PATH` in `.env`).
7. Open the JSON file, copy the `client_email` value.
8. Open your Google Sheet > **Share** > paste the `client_email` > give it **Editor** access.
9. Copy your Sheet ID from its URL and put it in `.env` as `GOOGLE_SHEET_ID`.

### 2. Google Sheet Structure

The spreadsheet needs (at minimum) the following tabs:

- **Ranks** — one row per rank, with columns for full rank name, abbreviation, paygrade, division, and the Discord role ID it maps to.
- **Members** — one row per member, with columns for Discord user ID, display name, division, current rank abbreviation, join date, and last promotion date.
- **Pending Proposals** — one row per in-flight recommendation, with columns for proposal ID, target user ID, submitter user ID(s), current rank, proposed rank, submission date, review message ID, last reminder date, notes, and subscriber IDs.

> The bot reads/writes these tabs via `services/sheets.py`, and caches Ranks/Members in memory via `services/cache.py` for performance. Pending Proposals are managed through `services/proposals_repo.py`.

### 3. Discord Bot
1. Create an application at https://discord.com/developers/applications
2. Add a Bot user, copy its token into `.env` as `DISCORD_BOT_TOKEN`.
3. Enable **Server Members Intent** and **Message Content Intent** under Bot settings.
4. Invite it to your server with `applications.commands` + `bot` scopes and these permissions:
   - Manage Roles
   - Manage Nicknames
   - Send Messages / Embed Links
   - **Important:** the bot's role must be positioned ABOVE all rank roles in the role hierarchy.

### 4. Discord Configuration

In `.env`, configure the following:

| Variable | Purpose |
|---|---|
| `PROMOTION_RECOMMENDATIONS_CHANNEL_ID` | Where the "Create Proposal" widget and Command review embeds are posted |
| `PROMOTIONS_ANNOUNCE_CHANNEL_ID` | Where accepted promotions/demotions are announced |
| `COMMAND_CHANNEL_ID` | Where the 7-day reminder pings for unresolved proposals are sent |
| `OFFICER_ROLE_ID` | Role allowed to submit promotion recommendations |
| `COMMAND_ROLE_ID` | Role allowed to Accept/Deny/Edit recommendations and run `/setup_promotions` |

### 5. Environment
1. Copy `.env.example` to `.env` and fill in all values.
2. `pip install -r requirements.txt`
3. `python bot.py`

### 6. Posting the Widget

Once the bot is running, a member with the Command role runs `/setup_promotions` in the desired channel (typically the promotion recommendations channel) to post the persistent "Create Proposal" widget. This only needs to be done once per channel — the button survives bot restarts.

## Status

Currently implemented:
- Member profile lookups (`cogs/profile.py`)
- Full promotion/demotion recommendation & review pipeline (`cogs/promotions.py`)

Planned / in progress:
- Additional editing/administration commands for direct rank correction outside the proposal flow