from motor.motor_asyncio import AsyncIOMotorClient
from telethon import TelegramClient
from telethon.sessions import StringSession
from config import API_ID, API_HASH, MONGO_URI
from datetime import datetime, timezone
import asyncio
import logging

_db = None

# ── Expired: session key itself is invalid / account deleted ─────────────────
_AUTH_ERROR_TOKENS = frozenset({
    "auth_key_unregistered", "auth_key_invalid", "auth_key_duplicated",
    "session_revoked", "session_expired", "session_password_needed",
    "unauthorized", "user_deactivated", "user_deactivated_ban",
    "authkeyunregistered", "authkeyinvalid", "sessionrevoked",
    "userdeactivated",
})

# Frozen status is determined from the official @SpamBot response.
_SPAMBOT_FROZEN_PATTERNS = (
    "your account was blocked",
    "your account is blocked",
    "your account has been blocked",
    "your account was banned",
    "your account is banned",
    "your account banned",
    "account banned",
    "your account has been banned",
    "your account was suspended",
    "your account is suspended",
    "your account suspended",
    "account suspended",
    "your account has been suspended",
    "your account is frozen",
    "your account has been frozen",
    "your account is limited",
    "your account has been limited",
    "some actions are restricted",
    "your messaging ability is limited",
    "you are limited",
    "account limitations",
    "account is restricted",
)
_SPAMBOT_ACTIVE_PATTERNS = (
    "no limits are currently applied",
    "no limitations are currently applied",
    "your account is free from limits",
    "your account has no limits",
    "there are no limits on your account",
)

# Network/API errors that should NOT change the stored session status
_TRANSIENT_ERROR_TOKENS = frozenset({
    "timeout", "connection", "network", "flood_wait",
    "floodwait", "servererror", "internal", "timedout",
    "cannot connect", "connectionerror", "oserror",
})


def _classify_exc(exc: Exception) -> str:
    """
    Returns 'expired' or 'transient' for an exception.
    Uses exception class name AND error message string.
    """
    klass = type(exc).__name__.lower()
    msg   = str(exc).lower()

    # Check by class name hierarchy
    for cls in type(exc).__mro__:
        n = cls.__name__.lower()
        if any(tok in n for tok in _AUTH_ERROR_TOKENS):
            return "expired"

    # Check error message
    combined = klass + " " + msg
    if any(tok in combined for tok in _AUTH_ERROR_TOKENS):
        return "expired"
    if any(tok in combined for tok in _TRANSIENT_ERROR_TOKENS):
        return "transient"
    return "transient"   # unknown → don't change status


def is_authentication_error(exc: Exception) -> bool:
    return _classify_exc(exc) == "expired"


def is_frozen_error(exc: Exception) -> bool:
    """Compatibility helper: classify explicit account restriction wording."""
    message = str(exc).lower()
    return any(token in message for token in _SPAMBOT_FROZEN_PATTERNS)


def get_db():
    global _db
    if _db is None:
        _db = AsyncIOMotorClient(MONGO_URI)["reportbot"]
    return _db


async def save_session(user_id: int, phone: str, session_string: str,
                       client_type: str = "pyrogram", two_fa: str = None):
    update_fields = {
        "phone": phone,
        "session": session_string,
        "owner": user_id,
        "active": True,
        "frozen": False,
        "client_type": client_type,
        "status_checked_at": datetime.now(timezone.utc),
    }
    if two_fa is not None:
        update_fields["two_fa"] = two_fa
    await get_db().sessions.update_one(
        {"phone": phone},
        {"$set": update_fields},
        upsert=True
    )


async def save_session_2fa(phone: str, two_fa: str):
    await get_db().sessions.update_one(
        {"phone": phone},
        {"$set": {"two_fa": two_fa}},
    )


async def get_all_status_sessions() -> list[dict]:
    return await get_db().sessions.find({}).sort("phone", 1).to_list(length=None)


async def get_all_sessions() -> list[dict]:
    """Return only genuinely active (not expired, not frozen) sessions."""
    return await get_db().sessions.find(
        {"active": True, "frozen": {"$ne": True}}
    ).to_list(length=None)


async def get_session_by_phone(phone: str) -> dict | None:
    record = await get_db().sessions.find_one({"phone": phone})
    if record:
        return record
    wanted = "".join(ch for ch in str(phone) if ch.isdigit())
    async for item in get_db().sessions.find({}):
        stored = "".join(ch for ch in str(item.get("phone", "")) if ch.isdigit())
        if stored == wanted:
            return item
    return None


async def get_user_sessions(user_id: int) -> list[dict]:
    return await get_db().sessions.find({"owner": user_id, "active": True}).to_list(length=None)


async def delete_session(phone: str, user_id: int) -> bool:
    wanted = "".join(ch for ch in str(phone) if ch.isdigit())
    if not wanted:
        return False
    cursor = get_db().sessions.find({"owner": {"$in": [user_id, str(user_id)]}})
    async for item in cursor:
        stored = "".join(ch for ch in str(item.get("phone", "")) if ch.isdigit())
        if stored == wanted:
            result = await get_db().sessions.delete_one({"_id": item["_id"]})
            return result.deleted_count > 0
    return False


async def delete_active_session_by_phone(phone: str) -> bool:
    """Delete a matching active session regardless of which user owns it."""
    wanted = "".join(ch for ch in str(phone) if ch.isdigit())
    if not wanted:
        return False
    cursor = get_db().sessions.find({"active": True})
    async for item in cursor:
        stored = "".join(ch for ch in str(item.get("phone", "")) if ch.isdigit())
        if stored == wanted:
            result = await get_db().sessions.delete_one({"_id": item["_id"], "active": True})
            return result.deleted_count > 0
    return False


async def mark_expired(phone: str):
    await get_db().sessions.update_one(
        {"phone": phone},
        {"$set": {"active": False, "frozen": False,
                  "status_checked_at": datetime.now(timezone.utc)}}
    )


async def mark_active(phone: str):
    await get_db().sessions.update_one(
        {"phone": phone},
        {"$set": {"active": True, "frozen": False,
                  "status_checked_at": datetime.now(timezone.utc)}}
    )


async def mark_frozen(phone: str):
    await get_db().sessions.update_one(
        {"phone": phone},
        {"$set": {"frozen": True, "active": False,
                  "frozen_at": datetime.now(timezone.utc),
                  "status_checked_at": datetime.now(timezone.utc)}}
    )


async def get_expired_sessions() -> list[dict]:
    return await get_db().sessions.find(
        {"active": False, "frozen": {"$ne": True}}
    ).sort("phone", 1).to_list(length=None)


async def get_frozen_sessions() -> list[dict]:
    return await get_db().sessions.find({"frozen": True}).sort("phone", 1).to_list(length=None)


async def delete_expired_session(phone: str) -> int:
    sessions = get_db().sessions
    expired = await sessions.find_one({"phone": phone, "active": False}, {"_id": 1})
    if not expired:
        return 0
    result = await sessions.delete_many({"phone": phone})
    return result.deleted_count


async def delete_all_expired_sessions() -> int:
    result = await get_db().sessions.delete_many({"active": False, "frozen": {"$ne": True}})
    return result.deleted_count


async def get_total_count() -> int:
    return await get_db().sessions.count_documents({})


async def get_active_count() -> int:
    return await get_db().sessions.count_documents({"active": True, "frozen": {"$ne": True}})


async def get_expired_count() -> int:
    return await get_db().sessions.count_documents({"active": False, "frozen": {"$ne": True}})


async def get_frozen_count() -> int:
    return await get_db().sessions.count_documents({"frozen": True})


def build_telethon_client(session_str: str) -> TelegramClient:
    return TelegramClient(
        StringSession(session_str),
        API_ID, API_HASH,
        connection_retries=1,
        retry_delay=1,
        timeout=20,
    )


def build_pyrogram_client(session_str: str):
    from pyrogram import Client
    return Client(
        name="pyro_session",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=session_str,
        in_memory=True,
        device_model="Samsung Galaxy S23",
        system_version="Android 13",
        app_version="10.0.1",
        lang_code="en",
        no_updates=True,
    )


async def build_client(sdata: dict):
    client_type = sdata.get("client_type", "telethon")
    if client_type == "pyrogram":
        return build_pyrogram_client(sdata["session"])
    return build_telethon_client(sdata["session"])


# ── Core: check one session status via official @SpamBot ────────────────────
async def _read_spambot_status(client, client_type: str) -> str:
    """
    Ask Telegram's official @SpamBot about this account.
    The account is checked through the official @SpamBot response.

    Returns 'active' | 'frozen' | 'unknown'. Unknown is deliberately non-destructive.
    """
    sent = await client.send_message("@SpamBot", "/start")
    sent_id = getattr(sent, "id", None)
    if sent_id is None:
        return "unknown"

    # @SpamBot may answer asynchronously. Poll briefly, without reusing stale history.
    for _ in range(8):
        await asyncio.sleep(1)
        messages = []
        if client_type == "pyrogram":
            async for message in client.get_chat_history("@SpamBot", limit=10):
                messages.append(message)
        else:
            async for message in client.iter_messages("@SpamBot", limit=10):
                messages.append(message)

        for message in messages:
            message_id = getattr(message, "id", 0) or 0
            is_outgoing = bool(
                getattr(message, "outgoing", getattr(message, "out", False))
            )
            if is_outgoing or message_id <= sent_id:
                continue

            text = (getattr(message, "text", None)
                    or getattr(message, "message", None)
                    or getattr(message, "caption", None)
                    or "")
            normalized = " ".join(str(text).lower().split())
            if not normalized:
                continue

            # Avoid classifying a generic response as a restriction.
            if any(pattern in normalized for pattern in _SPAMBOT_FROZEN_PATTERNS):
                return "frozen"
            if any(pattern in normalized for pattern in _SPAMBOT_ACTIVE_PATTERNS):
                return "active"

            # SpamBot's standard limited-account explanation uses these phrases.
            limited_markers = (
                "unfortunately, some users found your messages",
                "you are limited",
                "limited in your ability",
                "can't send messages to",
                "cannot send messages to",
                "temporarily limited",
                "your account is limited",
                "restriction will be lifted",
            )
            if any(marker in normalized for marker in limited_markers):
                return "frozen"

    return "unknown"


async def check_session_status(sdata: dict) -> str:
    """
    Check authorization, then ask @SpamBot for account-level restrictions.
    Returns 'active' | 'frozen' | 'expired' | 'error'.
    No Saved Messages probe is used.
    """
    client_type = sdata.get("client_type", "telethon")
    client = None
    started = False
    try:
        client = await build_client(sdata)

        if client_type == "pyrogram":
            await client.start()
            started = True
            me = await client.get_me()
            if me is None:
                return "expired"
        else:
            await client.connect()
            started = True
            me = await client.get_me()
            if me is None:
                return "expired"

        spam_status = await _read_spambot_status(client, client_type)
        if spam_status == "frozen":
            return "frozen"
        if spam_status == "active":
            return "active"
        # No fresh, unambiguous SpamBot response: preserve the previous DB status.
        return "error"

    except Exception as exc:
        cls = _classify_exc(exc)
        if cls == "expired":
            return "expired"
        logging.warning("SpamBot status check failed for %s: %s",
                        sdata.get("phone", "Unknown"), exc)
        return "error"
    finally:
        if client is not None and started:
            try:
                if client_type == "pyrogram":
                    await client.stop()
                else:
                    await client.disconnect()
            except Exception:
                pass


# ── Batch refresh ────────────────────────────────────────────────────────────
async def refresh_all_sessions(on_progress=None) -> dict:
    """
    Check active sessions + frozen sessions (to detect recovery).
    Uses the official @SpamBot reply for account restriction status. No Saved Messages probe is used.
    Already-expired sessions are skipped (they're already marked).
    """
    active_records = await get_db().sessions.find(
        {"active": True, "frozen": {"$ne": True}}
    ).to_list(length=None)
    frozen_records = await get_db().sessions.find(
        {"frozen": True}
    ).to_list(length=None)

    all_records = active_records + frozen_records
    total = len(all_records)

    result = {
        "active": 0, "expired": 0, "frozen": 0, "errors": 0,
        "newly_unfrozen": 0, "checked": 0,
        "active_ids": [], "expired_ids": [], "frozen_ids": [],
        "error_ids": [], "checked_ids": [], "newly_unfrozen_ids": [],
    }

    for index, item in enumerate(all_records, 1):
        phone      = item.get("phone", "Unknown")
        was_frozen = bool(item.get("frozen", False))
        status     = "error"

        try:
            status = await asyncio.wait_for(
                check_session_status(item),
                timeout=35,
            )
        except asyncio.TimeoutError:
            status = "error"
            logging.warning("Session check timed out for %s", phone)
        except Exception:
            status = "error"
            logging.exception("Session check crashed for %s", phone)

        if status == "active":
            await mark_active(item["phone"])
            result["active"] += 1
            result["active_ids"].append(phone)
            result["checked_ids"].append(phone)
            result["checked"] += 1
            if was_frozen:
                result["newly_unfrozen"] += 1
                result["newly_unfrozen_ids"].append(phone)

        elif status == "expired":
            await mark_expired(item["phone"])
            result["expired"] += 1
            result["expired_ids"].append(phone)
            result["checked_ids"].append(phone)
            result["checked"] += 1

        elif status == "frozen":
            await mark_frozen(item["phone"])
            result["frozen"] += 1
            result["frozen_ids"].append(phone)
            result["checked_ids"].append(phone)
            result["checked"] += 1

        else:  # "error" — transient; leave DB status unchanged
            result["errors"] += 1
            result["error_ids"].append(phone)

        if on_progress:
            try:
                await on_progress(index, total, phone, status)
            except Exception:
                pass

    return result
