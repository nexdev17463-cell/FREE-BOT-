# Mass Report Bot — Updated Project

## GitHub Actions secrets

Add these repository secrets under **Settings → Secrets and variables → Actions**:

- `BOT_TOKEN` — Telegram bot token
- `API_ID` — Telegram API ID
- `API_HASH` — Telegram API hash
- `MONGO_URI` — MongoDB connection URI
- `OWNER_ID` — numeric Telegram user ID of the bot owner
- `OWNER_USERNAME` — owner username, with or without `@`

The Owner ID is required for Owner/Sudo access controls. If it is missing, no account will be recognized as Owner.

## Access levels

- **Owner:** full access and Sudo management (`/sudo USER_ID`, `/removesudo USER_ID`).
- **Sudo:** full bot access and `/sudoinfo`.
- **Standard user:** `/start`, `/host`, `/cancel`, and `/help`.

## Session status

The Status panel is sent as a normal Telegram message (not a code block). Refresh checks all stored Telethon and Pyrogram sessions, including records previously marked expired or frozen. A session is marked active only after authorization and a successful Saved Messages write probe. Explicit Telegram frozen-account errors are marked frozen; confirmed authorization failures are marked expired. Network, timeout, flood-wait, and other ambiguous failures are marked **Check Error / Unverified** and are excluded from active-session operations until a later successful refresh. They are not mislabeled as frozen or expired.

## Join and leave targets

The `/join` and `/leave` commands accept public usernames/links, private invite links (`t.me/+...` and `t.me/joinchat/...`), and numeric chat IDs such as `-1001234567890`. Private invite metadata is inspected with an already-authorized saved session using Telegram's read-only invite-check request; metadata inspection itself does not join the chat. Telegram may expose title, type, participant count, and approval-required status without exposing the numeric chat ID. An ID is shown only when Telegram returns an actual peer object (for example, an already-joined or peekable chat); the bot never guesses an ID. Numeric chat IDs are passed as integers; Telethon still needs that session to have the peer/access hash cached if Telegram cannot resolve the ID by itself. Operations show live progress and can be cancelled from the progress message. Use only accounts you own or are explicitly authorized to manage.

## Run

Run the `Mass Report Bot 24/7` workflow from GitHub Actions. The workflow uses the existing 5h 50m runner rotation.
