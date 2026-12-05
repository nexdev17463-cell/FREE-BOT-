from motor.motor_asyncio import AsyncIOMotorClient
from telethon import TelegramClient
from telethon.sessions import StringSession
from config import API_ID, API_HASH, MONGO_URI
from datetime import datetime, timezone
import asyncio
import logging
import secrets
import time

_db = None

# ── Expired: session key itself is invalid / account deleted ─────────────────
_AUTH_ERROR_TOKENS = frozenset({
    "auth_key_unregistered", "auth_key_invalid", "auth_key_duplicated",
    "session_revoked", "session_expired", "session_password_needed",
    "unauthorized", "user_deactivated", "user_deactivated_ban",
    "authkeyunregistered", "authkeyinvalid", "sessionrevoked",
    "userdeactivated",
})

# ── Frozen: account restricted but session key is VALID ─────────────────────
_FROZEN_MSG_TOKENS = frozenset({
    "account_frozen", "accountfrozen",
    "user_banned_in_channel", "banned_rights",
    "chat_write_forbidden",
    "user_restricted",
    "restricted",
    "privacy_key_invalid",
    "account has been",
    "account_limited",
    "this account is currently limited",
    "peer_flood",
    "you_blocked_user",
})

# Network/API errors that should NOT change the stored session status
_TRANSIENT_ERROR_TOKENS = frozenset({
    "timeout", "connection", "network", "flood_wait",
    "floodwait", "servererror", "internal", "timedout",
    "cannot connect", "connectionerror", "oserror",
})

# ── In-memory view-token store: token → {phone, owner, expires_at} ──────────
# TTL: 60 seconds.  Single-use: consumed on first valid lookup.
_view_tokens: dict[str, dict] = {}
_VIEW_TOKEN_TTL = 60  # seconds


def _purge_expired_view_tokens():
    now = time.monotonic()
    expired = [k for k, v in _view_tokens.items() if v["expires_at"] < now]
    for k in expired:
        del _view_tokens[k]


def create_view_token(phone: str, owner: int) -> str:
    """
    Create a secure single-use token that maps to a phone number.
    Returns the token string (URL-safe, 32 hex chars).
    Expires in 60 seconds.
    """
    _purge_expired_view_tokens()
    token = secrets.token_hex(16)          # 32 hex chars, 128-bit entropy
    _view_tokens[token] = {
        "phone":      phone,
        "owner":      owner,
        "expires_at": time.monotonic() + _VIEW_TOKEN_TTL,
    }
    return token


def consume_view_token(token: str) -> dict | None:
    """
    Validate and consume a view token.
    Returns {"phone": ..., "owner": ...} on success, None if invalid/expired.
    Single-use: the token is deleted after the first successful call.
    """
    _purge_expired_view_tokens()
    entry = _view_tokens.pop(token, None)
    if entry is None:
        return None
    if time.monotonic() > entry["expires_at"]:
        return None
    return {"phone": entry["phone"], "owner": entry["owner"]}


def _classify_send_error(exc: Exception) -> str:
    cls = _classify_exc(exc)
    if cls in ("frozen", "expired"):
        return cls
    err = str(exc).lower()
    frozen_tokens_ext = (
        "peer_flood", "restricted", "banned", "frozen",
        "account has been", "limited", "chat_write_forbidden",
        "user_banned_in_channel", "privacy_key_invalid",
        "this account is currently limited",
        "access_to_account_limited",
    )
    expired_tokens_ext = (
        "auth_key_unregistered", "auth_key_invalid",
        "session_revoked", "session_expired",
        "user_deactivated", "unauthorized",
    )
    if any(t in err for t in expired_tokens_ext):
        return "expired"
    if any(t in err for t in frozen_tokens_ext):
        return "frozen"
    return "error"


def _classify_exc(exc: Exception) -> str:
    klass = type(exc).__name__.lower()
    msg   = str(exc).lower()

    for cls in type(exc).__mro__:
        n = cls.__name__.lower()
        if any(tok in n for tok in _AUTH_ERROR_TOKENS):
            return "expired"

    combined = klass + " " + msg
    if any(tok in combined for tok in _AUTH_ERROR_TOKENS):
        return "expired"
    if any(tok in combined for tok in _FROZEN_MSG_TOKENS):
        return "frozen"
    if any(tok in combined for tok in _TRANSIENT_ERROR_TOKENS):
        return "transient"
    return "transient"


def is_authentication_error(exc: Exception) -> bool:
    return _classify_exc(exc) == "expired"


def is_frozen_error(exc: Exception) -> bool:
    return _classify_exc(exc) == "frozen"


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


async def check_session_status(sdata: dict) -> str:
    """
    Reliable frozen detection via Saved Messages action.
    Returns one of: 'active' | 'frozen' | 'expired' | 'error'
    """
    client_type = sdata.get("client_type", "telethon")
    client = None
    try:
        client = await build_client(sdata)

        if client_type == "pyrogram":
            await client.start()
            try:
                me = await client.get_me()
                if me is None:
                    await client.stop()
                    return "expired"
            except Exception as auth_exc:
                await client.stop()
                cls = _classify_exc(auth_exc)
                return "expired" if cls == "expired" else "error"

            try:
                msg = await client.send_message("me", ".")
                try:
                    await client.delete_messages("me", msg.id)
                except Exception:
                    pass
                await client.stop()
                return "active"
            except Exception as send_exc:
                await client.stop()
                return _classify_send_error(send_exc)

        else:
            await client.connect()

            try:
                me = await client.get_me()
                if me is None:
                    await client.disconnect()
                    return "expired"
            except Exception as auth_exc:
                await client.disconnect()
                cls = _classify_exc(auth_exc)
                return "expired" if cls in ("expired", "frozen") else "error"

            try:
                msg = await client.send_message("me", ".")
                try:
                    await client.delete_messages("me", [msg.id])
                except Exception:
                    pass
                await client.disconnect()
                return "active"
            except Exception as send_exc:
                await client.disconnect()
                return _classify_send_error(send_exc)

    except Exception as outer_exc:
        if client is not None:
            try:
                if client_type == "pyrogram":
                    await client.stop()
                else:
                    await client.disconnect()
            except Exception:
                pass
        cls = _classify_exc(outer_exc)
        if cls == "expired":
            return "expired"
        if cls == "frozen":
            return "frozen"
        return "error"


async def refresh_all_sessions(on_progress=None) -> dict:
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

        else:
            result["errors"] += 1
            result["error_ids"].append(phone)

        if on_progress:
            try:
                await on_progress(index, total, phone, status)
            except Exception:
                pass

    return result
