from motor.motor_asyncio import AsyncIOMotorClient
from telethon import TelegramClient
from telethon.sessions import StringSession
from config import API_ID, API_HASH, MONGO_URI
from datetime import datetime, timezone
import logging

_db = None

# Only explicit Telegram authentication/session failures make a session expired.
# Transport, rate-limit, server, and other API failures remain retryable errors.
_AUTHENTICATION_ERROR_NAMES = frozenset({
    "AuthKeyUnregisteredError",
    "AuthKeyInvalidError",
    "AuthKeyInvalid",
    "AuthKeyUnregistered",
    "AuthKeyDuplicatedError",
    "AuthKeyDuplicated",
    "SessionRevokedError",
    "SessionRevoked",
    "SessionExpiredError",
    "SessionExpired",
    "UserDeactivatedError",
    "UserDeactivated",
    "UserDeactivatedBanError",
    "UserDeactivatedBan",
    "UnauthorizedError",
    "Unauthorized",
})

# Frozen / account-ban errors — account is restricted by Telegram but session key is still valid.
# These must NOT mark session as expired; they go to the frozen list.
_FROZEN_ERROR_NAMES = frozenset({
    # Explicit Telegram frozen-account signals only. Generic restrictions,
    # spam limits, peer restrictions, and flood waits are NOT frozen status.
    "AccountFrozenError",
    "AccountFrozen",
    "FrozenMethodInvalidError",
    "FrozenMethodInvalid",
    "FrozenParticipantMissingError",
    "FrozenParticipantMissing",
})


def is_authentication_error(exc: Exception) -> bool:
    """Return True only for known, explicit Telegram session/auth failures."""
    return any(
        cls.__name__ in _AUTHENTICATION_ERROR_NAMES
        for cls in type(exc).__mro__
    )


def is_frozen_error(exc: Exception) -> bool:
    """Return True for account-frozen/banned errors (session key still valid)."""
    name = type(exc).__name__
    if any(cls.__name__ in _FROZEN_ERROR_NAMES for cls in type(exc).__mro__):
        return True
    # Also check by string — Telethon/Pyrogram error messages
    err_str = str(exc).lower()
    frozen_tokens = (
        "frozen_method_invalid",
        "frozen_participant_missing",
        "account_frozen",
        "account frozen",
    )
    return any(tok in err_str for tok in frozen_tokens)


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
        "health_error": False,
        "last_status_error": None,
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
    """Save or update 2FA password for an existing hosted session."""
    await get_db().sessions.update_one(
        {"phone": phone},
        {"$set": {"two_fa": two_fa}},
    )


async def get_all_status_sessions() -> list[dict]:
    """Return all stored sessions for the status screen's read-only ID views."""
    return await get_db().sessions.find({}).sort("phone", 1).to_list(length=None)


async def get_all_sessions() -> list[dict]:
    """Return only truly active (not expired, not frozen) sessions."""
    return await get_db().sessions.find({"active": True, "frozen": {"$ne": True}, "health_error": {"$ne": True}}).to_list(length=None)


async def get_session_by_phone(phone: str) -> dict | None:
    """Fetch one session document by phone number, active or not."""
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
    return await get_db().sessions.find({"owner": user_id, "active": True, "frozen": {"$ne": True}, "health_error": {"$ne": True}}).to_list(length=None)


async def delete_session(phone: str, user_id: int) -> bool:
    """Delete one session owned by this user."""
    wanted = "".join(ch for ch in str(phone) if ch.isdigit())
    if not wanted:
        return False
    cursor = get_db().sessions.find({
        "owner": {"$in": [user_id, str(user_id)]}
    })
    async for item in cursor:
        stored = "".join(ch for ch in str(item.get("phone", "")) if ch.isdigit())
        if stored == wanted:
            result = await get_db().sessions.delete_one({"_id": item["_id"]})
            return result.deleted_count > 0
    return False


async def mark_expired(phone: str):
    await get_db().sessions.update_one(
        {"phone": phone},
        {"$set": {"active": False, "frozen": False, "health_error": False,
                  "last_status_error": None,
                  "status_checked_at": datetime.now(timezone.utc)}}
    )


async def mark_active(phone: str):
    await get_db().sessions.update_one(
        {"phone": phone},
        {"$set": {"active": True, "frozen": False, "health_error": False,
                  "last_status_error": None,
                  "status_checked_at": datetime.now(timezone.utc)}}
    )


async def mark_frozen(phone: str):
    """Mark a session as frozen (account banned/restricted by Telegram)."""
    await get_db().sessions.update_one(
        {"phone": phone},
        {"$set": {"frozen": True, "active": False, "health_error": False,
                  "last_status_error": None,
                  "frozen_at": datetime.now(timezone.utc),
                  "status_checked_at": datetime.now(timezone.utc)}}
    )


async def mark_check_error(phone: str, error: str):
    """Mark the last health check inconclusive without calling the account frozen or expired."""
    await get_db().sessions.update_one(
        {"phone": phone},
        {"$set": {
            "health_error": True,
            "last_status_error": str(error)[:500],
            "status_checked_at": datetime.now(timezone.utc),
        }}
    )


async def get_expired_sessions() -> list[dict]:
    """Return sessions that are explicitly marked expired (not frozen)."""
    return await get_db().sessions.find(
        {"active": False, "frozen": {"$ne": True}, "health_error": {"$ne": True}}
    ).sort("phone", 1).to_list(length=None)


async def get_frozen_sessions() -> list[dict]:
    """Return all frozen sessions."""
    return await get_db().sessions.find(
        {"frozen": True}
    ).sort("phone", 1).to_list(length=None)


async def delete_expired_session(phone: str) -> int:
    """Permanently delete all session documents for a phone only if it is expired."""
    sessions = get_db().sessions
    expired = await sessions.find_one({"phone": phone, "active": False, "frozen": {"$ne": True}, "health_error": {"$ne": True}}, {"_id": 1})
    if not expired:
        return 0
    result = await sessions.delete_many({"phone": phone, "active": False, "frozen": {"$ne": True}, "health_error": {"$ne": True}})
    return result.deleted_count


async def delete_all_expired_sessions() -> int:
    """Permanently delete only session documents explicitly marked as expired (not frozen)."""
    result = await get_db().sessions.delete_many({"active": False, "frozen": {"$ne": True}, "health_error": {"$ne": True}})
    return result.deleted_count


async def get_total_count() -> int:
    return await get_db().sessions.count_documents({})


async def get_active_count() -> int:
    return await get_db().sessions.count_documents({"active": True, "frozen": {"$ne": True}, "health_error": {"$ne": True}})


async def get_expired_count() -> int:
    return await get_db().sessions.count_documents({"active": False, "frozen": {"$ne": True}, "health_error": {"$ne": True}})


async def get_frozen_count() -> int:
    return await get_db().sessions.count_documents({"frozen": True})


def build_telethon_client(session_str: str) -> TelegramClient:
    return TelegramClient(
        StringSession(session_str),
        API_ID, API_HASH,
        connection_retries=1,
        retry_delay=1,
        timeout=15,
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
    """Returns the right client based on client_type stored in MongoDB."""
    client_type = sdata.get("client_type", "telethon")
    if client_type == "pyrogram":
        return build_pyrogram_client(sdata["session"])
    return build_telethon_client(sdata["session"])


async def _send_saved_messages_probe(client):
    """
    Verify write capability using the account's own Saved Messages.
    A successful probe message is deleted immediately. Only Telegram's explicit
    frozen-account RPC errors are treated as FROZEN; all other failures remain
    transient/unknown and must not change the stored status.
    """
    message = await client.send_message("me", "me")
    try:
        await client.delete_messages("me", [message.id])
    except Exception as exc:
        # Probe success already established write access. A cleanup failure
        # should be logged, not misclassified as an account restriction.
        logging.warning("Could not delete Saved Messages health probe: %s", exc)


async def refresh_all_sessions(on_progress=None) -> dict:
    """
    Recheck every stored session, including active, expired, and frozen records.

    ACTIVE requires both a valid authorization and a successful write probe.
    EXPIRED is reserved for explicit authentication/session failures.
    FROZEN is reserved for Telegram's explicit frozen-account RPC errors.
    Network, timeout, flood-wait, peer, and other ambiguous failures are ERROR;
    the previously stored status is preserved in those cases.
    """
    all_records = await get_all_status_sessions()

    result = {
        "active": 0, "expired": 0, "frozen": 0, "errors": 0,
        "newly_unfrozen": 0, "checked": 0,
        "active_ids": [], "expired_ids": [], "frozen_ids": [],
        "error_ids": [], "checked_ids": [], "newly_unfrozen_ids": [],
    }
    total = len(all_records)

    for index, item in enumerate(all_records, 1):
        client = None
        status = "error"
        phone = item.get("phone", "Unknown")
        client_type = item.get("client_type", "telethon")
        was_frozen = item.get("frozen", False)

        try:
            client = await build_client(item)
            if client_type == "pyrogram":
                await client.start()
                authorized = await client.get_me() is not None
            else:
                await client.connect()
                authorized = await client.is_user_authorized()

            if not authorized:
                await mark_expired(item["phone"])
                result["expired"] += 1
                result["expired_ids"].append(phone)
                result["checked_ids"].append(phone)
                result["checked"] += 1
                status = "expired"
            else:
                # Session authorization alone does not prove the account can
                # send messages: Telegram frozen accounts remain authorized.
                await _send_saved_messages_probe(client)
                await mark_active(item["phone"])
                result["active"] += 1
                result["active_ids"].append(phone)
                result["checked_ids"].append(phone)
                result["checked"] += 1
                status = "active"
                if was_frozen:
                    result["newly_unfrozen"] += 1
                    result["newly_unfrozen_ids"].append(phone)

        except Exception as exc:
            if is_frozen_error(exc):
                try:
                    await mark_frozen(item["phone"])
                except Exception:
                    logging.exception("Could not persist frozen status for %s", phone)
                    result["errors"] += 1
                    result["error_ids"].append(phone)
                    status = "error"
                else:
                    result["frozen"] += 1
                    result["frozen_ids"].append(phone)
                    result["checked_ids"].append(phone)
                    result["checked"] += 1
                    status = "frozen"
            elif is_authentication_error(exc):
                try:
                    await mark_expired(item["phone"])
                except Exception:
                    logging.exception("Could not persist expired status for session %s", phone)
                    result["errors"] += 1
                    result["error_ids"].append(phone)
                    status = "error"
                else:
                    result["expired"] += 1
                    result["expired_ids"].append(phone)
                    result["checked_ids"].append(phone)
                    result["checked"] += 1
                    status = "expired"
            else:
                # Do not turn rate limits, connectivity problems, Telegram
                # server errors, or peer restrictions into false FROZEN IDs.
                # Also ensure an inconclusive record is not shown/used as ACTIVE.
                try:
                    await mark_check_error(item["phone"], f"{type(exc).__name__}: {exc}")
                except Exception:
                    logging.exception("Could not persist check-error status for %s", phone)
                result["errors"] += 1
                result["error_ids"].append(phone)
                status = "error"
                logging.warning("Temporary refresh failure for %s: %s", phone, exc)

        finally:
            if client is not None:
                try:
                    if client_type == "pyrogram":
                        await client.stop()
                    else:
                        await client.disconnect()
                except Exception:
                    pass

            if on_progress:
                try:
                    await on_progress(index, total, phone, status)
                except Exception:
                    logging.exception("Refresh progress callback failed for %s", phone)

    return result
