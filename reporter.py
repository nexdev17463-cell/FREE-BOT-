import asyncio
import re
import logging
from telethon.tl.functions.account import ReportPeerRequest
from telethon.tl.functions.messages import ReportRequest
from telethon.tl.functions.channels import JoinChannelRequest, LeaveChannelRequest
from telethon.tl.functions.messages import ImportChatInviteRequest as TelethonImportInvite
from telethon.errors import (
    UserAlreadyParticipantError as TelethonAlreadyParticipant,
    UserNotParticipantError as TelethonNotParticipant,
    FloodWaitError, UserDeactivatedError,
    AuthKeyUnregisteredError, SessionRevokedError,
    InviteHashExpiredError, InviteHashInvalidError,
    ChannelPrivateError,
)
from telethon.tl.types import (
    InputReportReasonSpam, InputReportReasonViolence,
    InputReportReasonPornography, InputReportReasonChildAbuse,
    InputReportReasonCopyright, InputReportReasonOther,
    InputReportReasonFake, InputReportReasonIllegalDrugs,
    InputReportReasonPersonalDetails, PeerChannel,
)
from session_manager import mark_expired

logger = logging.getLogger(__name__)

# Telethon reason map
TELETHON_REASON_MAP = {
    "1":  InputReportReasonSpam(),
    "2a": InputReportReasonChildAbuse(), "2b": InputReportReasonChildAbuse(),
    "3a": InputReportReasonViolence(),   "3b": InputReportReasonViolence(),
    "3c": InputReportReasonViolence(),   "3d": InputReportReasonViolence(),
    "3e": InputReportReasonViolence(),   "3f": InputReportReasonViolence(),
    "4a": InputReportReasonOther(),      "4b": InputReportReasonIllegalDrugs(),
    "4c": InputReportReasonFake(),       "4d": InputReportReasonFake(),
    "4e": InputReportReasonOther(),      "4f": InputReportReasonOther(),
    "4g": InputReportReasonOther(),
    "5a": InputReportReasonChildAbuse(), "5b": InputReportReasonPornography(),
    "5c": InputReportReasonPornography(),"5d": InputReportReasonPornography(),
    "5e": InputReportReasonPornography(),"5f": InputReportReasonPornography(),
    "6a": InputReportReasonPersonalDetails(), "6b": InputReportReasonPersonalDetails(),
    "6c": InputReportReasonPersonalDetails(), "6d": InputReportReasonPersonalDetails(),
    "6e": InputReportReasonPersonalDetails(),
    "7a": InputReportReasonFake(),  "7b": InputReportReasonFake(),
    "7c": InputReportReasonOther(), "7d": InputReportReasonOther(),
    "8":  InputReportReasonCopyright(),
    "9":  InputReportReasonOther(),
    "10": InputReportReasonOther(),
}

# Pyrogram reason map
def get_pyro_reason(reason_key: str):
    from pyrogram.raw.types import (
        InputReportReasonSpam as PyroSpam,
        InputReportReasonViolence as PyroViolence,
        InputReportReasonPornography as PyroPorn,
        InputReportReasonChildAbuse as PyroChild,
        InputReportReasonCopyright as PyroCopy,
        InputReportReasonOther as PyroOther,
        InputReportReasonFake as PyroFake,
        InputReportReasonIllegalDrugs as PyroDrugs,
        InputReportReasonPersonalDetails as PyroPersonal,
    )
    pyro_map = {
        "1":  PyroSpam(),
        "2a": PyroChild(), "2b": PyroChild(),
        "3a": PyroViolence(), "3b": PyroViolence(),
        "3c": PyroViolence(), "3d": PyroViolence(),
        "3e": PyroViolence(), "3f": PyroViolence(),
        "4a": PyroOther(),   "4b": PyroDrugs(),
        "4c": PyroFake(),    "4d": PyroFake(),
        "4e": PyroOther(),   "4f": PyroOther(),
        "4g": PyroOther(),
        "5a": PyroChild(),   "5b": PyroPorn(),
        "5c": PyroPorn(),    "5d": PyroPorn(),
        "5e": PyroPorn(),    "5f": PyroPorn(),
        "6a": PyroPersonal(), "6b": PyroPersonal(),
        "6c": PyroPersonal(), "6d": PyroPersonal(),
        "6e": PyroPersonal(),
        "7a": PyroFake(),    "7b": PyroFake(),
        "7c": PyroOther(),   "7d": PyroOther(),
        "8":  PyroCopy(),
        "9":  PyroOther(),
        "10": PyroOther(),
    }
    return pyro_map.get(reason_key, PyroSpam())

SESSION_ERRORS = (UserDeactivatedError, AuthKeyUnregisteredError, SessionRevokedError)


def parse_message_link(target: str):
    # Private FIRST — avoids 'c' being captured as username
    m = re.match(r"https?://t\.me/c/(\d+)/(\d+)", target)
    if m:
        return int("-100" + m.group(1)), int(m.group(2))
    m = re.match(r"https?://t\.me/([a-zA-Z0-9_]+)/(\d+)", target)
    if m:
        return m.group(1), int(m.group(2))
    return None, None


def is_invite_link(target: str) -> bool:
    return bool(re.match(r"https?://t\.me/\+[a-zA-Z0-9_-]+", target)) or \
           bool(re.match(r"https?://t\.me/joinchat/[a-zA-Z0-9_-]+", target))


def extract_invite_hash(target: str) -> str:
    m = re.match(r"https?://t\.me/\+([a-zA-Z0-9_-]+)", target)
    if m:
        return m.group(1)
    m = re.match(r"https?://t\.me/joinchat/([a-zA-Z0-9_-]+)", target)
    if m:
        return m.group(1)
    return target.lstrip("+")


def normalize_join_target(target: str) -> str:
    """
    Normalize a join target to the form Pyrogram/Telethon expects.

    Returns:
        - For invite links  : the raw invite hash string (e.g. "AbCdEfGh")
        - For URLs          : the @username extracted (e.g. "@durov")
        - For @username     : unchanged (e.g. "@telegram")
        - For plain username: adds @ prefix (e.g. "@durov")
        - For numeric ID    : string of the int (e.g. "-1001234567890")
        - Otherwise         : original string
    """
    t = target.strip()

    # Invite link
    if is_invite_link(t):
        return extract_invite_hash(t)

    # https://t.me/username  (not a message link, not invite)
    m = re.match(r"https?://t\.me/([a-zA-Z0-9_]{5,})", t)
    if m:
        uname = m.group(1)
        if uname.lower() not in ("joinchat",):
            return "@" + uname

    # Already @username
    if t.startswith("@"):
        return t

    # Pure numeric (chat ID)
    if re.match(r"^-?\d+$", t):
        return t

    # Plain word that looks like a username
    if re.match(r"^[a-zA-Z][a-zA-Z0-9_]{4,}$", t):
        return "@" + t

    return t


# ── Telethon entity resolution ───────────────────────────────────────────
async def _telethon_get_entity(client, chat_id):
    for attempt in range(2):
        try:
            return await client.get_entity(chat_id)
        except Exception:
            if attempt == 0:
                try:
                    await client.get_dialogs(limit=200)
                except Exception:
                    pass
    if isinstance(chat_id, int) and chat_id < 0:
        try:
            raw_id = int(str(abs(chat_id))[3:])
            return await client.get_entity(PeerChannel(raw_id))
        except Exception as e:
            raise ValueError(f"Cannot resolve private channel: {e}")
    raise ValueError(f"Cannot resolve entity: {chat_id}")


# ── Telethon report ────────────────────────────────────────────────
async def _report_telethon(client, target: str, reason_key: str, report_message: str) -> tuple[bool, str]:
    reason = TELETHON_REASON_MAP.get(reason_key, InputReportReasonSpam())
    try:
        chat_id, msg_id = parse_message_link(target)
        if chat_id is not None:
            entity = await _telethon_get_entity(client, chat_id)
            result = await client(ReportRequest(
                peer=entity, id=[msg_id], reason=reason, message=report_message
            ))
        else:
            entity = await _telethon_get_entity(client, target)
            result = await client(ReportPeerRequest(
                peer=entity, reason=reason, message=report_message
            ))
        return (True, "") if result else (False, "rejected_by_telegram")
    except SESSION_ERRORS as e:
        raise ConnectionError("session_expired") from e
    except FloodWaitError as e:
        await asyncio.sleep(e.seconds)
        return False, f"flood_wait_{e.seconds}s"
    except ConnectionError:
        raise
    except Exception as e:
        logger.error(f"telethon report error [{target}]: {type(e).__name__}: {e}")
        return False, f"{type(e).__name__}: {e}"


# ── Pyrogram report ────────────────────────────────────────────────
async def _report_pyrogram(client, target: str, reason_key: str, report_message: str) -> tuple[bool, str]:
    from pyrogram.raw.functions.account import ReportPeer
    from pyrogram.raw.functions.messages import Report as ReportMsg
    from pyrogram.errors import FloodWait, AuthKeyUnregistered, UserDeactivated, SessionRevoked
    try:
        reason = get_pyro_reason(reason_key)
        chat_id, msg_id = parse_message_link(target)

        if chat_id is not None:
            try:
                peer = await client.resolve_peer(chat_id)
            except Exception:
                try:
                    await client.get_dialogs()
                    peer = await client.resolve_peer(chat_id)
                except Exception as e:
                    return False, f"entity_error: {e}"

            result = await client.invoke(ReportMsg(
                peer=peer,
                id=[msg_id],
                reason=reason,
                message=report_message,
            ))
        else:
            try:
                peer = await client.resolve_peer(target)
            except Exception:
                try:
                    await client.get_dialogs()
                    peer = await client.resolve_peer(target)
                except Exception as e:
                    return False, f"entity_error: {e}"

            result = await client.invoke(ReportPeer(
                peer=peer,
                reason=reason,
                message=report_message,
            ))

        return (True, "") if result else (False, "rejected_by_telegram")

    except (AuthKeyUnregistered, UserDeactivated, SessionRevoked) as e:
        raise ConnectionError("session_expired") from e
    except FloodWait as e:
        await asyncio.sleep(e.value)
        return False, f"flood_wait_{e.value}s"
    except ConnectionError:
        raise
    except Exception as e:
        logger.error(f"pyrogram report error [{target}]: {type(e).__name__}: {e}")
        return False, f"{type(e).__name__}: {e}"


# ── Unified report_once ────────────────────────────────────────────────
async def report_once(client, target: str, reason_key: str, report_message: str) -> tuple[bool, str]:
    from pyrogram import Client as PyroClient
    if isinstance(client, PyroClient):
        return await _report_pyrogram(client, target, reason_key, report_message)
    return await _report_telethon(client, target, reason_key, report_message)


# ── mass_report ────────────────────────────────────────────────
async def mass_report(
    sessions: list[dict],
    target: str,
    reason_key: str,
    count_per_id: int,
    report_message: str,
    progress_cb=None,
) -> dict:
    from session_manager import build_client
    from pyrogram import Client as PyroClient

    results = {
        "success": 0, "failed": 0, "expired": 0,
        "total_expected": len(sessions) * count_per_id,
        "errors": [],
        "success_ids": [], "failed_ids_arr": [], "expired_ids_arr": [],
    }

    async def worker(sdata: dict):
        phone = sdata["phone"]
        client = None
        is_pyro = sdata.get("client_type", "telethon") == "pyrogram"
        try:
            client = await build_client(sdata)
            if is_pyro:
                await client.start()
                me = await client.get_me()
                authorized = me is not None
            else:
                await client.connect()
                authorized = await client.is_user_authorized()

            if not authorized:
                await mark_expired(phone)
                results["expired"] += 1
                results["expired_ids_arr"].append(phone)
                if progress_cb:
                    await progress_cb(results)
                return

            phone_success = False
            for _ in range(count_per_id):
                try:
                    ok, err = await report_once(client, target, reason_key, report_message)
                    if ok:
                        results["success"] += 1
                        phone_success = True
                    else:
                        results["failed"] += 1
                        if err and err not in results["errors"]:
                            results["errors"].append(err)
                except ConnectionError:
                    await mark_expired(phone)
                    results["expired"] += 1
                    results["expired_ids_arr"].append(phone)
                    break
                finally:
                    if progress_cb:
                        await progress_cb(results)
                await asyncio.sleep(1)

            if phone_success:
                if phone not in results["success_ids"]:
                    results["success_ids"].append(phone)
            else:
                if phone not in results["failed_ids_arr"] and phone not in results["expired_ids_arr"]:
                    results["failed_ids_arr"].append(phone)

        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            logger.error(f"worker failed [{phone}]: {err}")
            results["failed"] += count_per_id
            results["failed_ids_arr"].append(phone)
            if err not in results["errors"]:
                results["errors"].append(err)
            if progress_cb:
                await progress_cb(results)
        finally:
            if client:
                try:
                    if is_pyro:
                        await client.stop()
                    else:
                        await client.disconnect()
                except Exception:
                    pass

    await asyncio.gather(*[worker(s) for s in sessions])
    return results


# ── mass_join ────────────────────────────────────────────────
async def mass_join(sessions: list[dict], target: str, progress_cb=None) -> dict:
    from session_manager import build_client
    from pyrogram import Client as PyroClient
    from pyrogram.errors import (
        UserAlreadyParticipant as PyroAlreadyParticipant,
        AuthKeyUnregistered as PyroAuthKeyUnregistered,
        UserDeactivated as PyroUserDeactivated,
        SessionRevoked as PyroSessionRevoked,
        InviteHashExpired as PyroInviteHashExpired,
        InviteHashInvalid as PyroInviteHashInvalid,
    )

    results = {
        "joined": 0, "already": 0, "failed": 0,
        "joined_ids": [], "already_ids": [], "failed_ids_arr": [],
    }

    # Determine once whether target is an invite link
    _is_invite = is_invite_link(target)
    _invite_hash = extract_invite_hash(target) if _is_invite else None
    # Normalized non-invite target for Pyrogram/Telethon
    _norm_target = normalize_join_target(target)

    async def worker(sdata: dict):
        phone = sdata["phone"]
        client = None
        is_pyro = sdata.get("client_type", "telethon") == "pyrogram"
        try:
            client = await build_client(sdata)
            if is_pyro:
                await client.start()
                authorized = await client.get_me() is not None
            else:
                await client.connect()
                authorized = await client.is_user_authorized()

            if not authorized:
                await mark_expired(phone)
                results["failed"] += 1
                results["failed_ids_arr"].append(phone)
                if progress_cb:
                    await progress_cb(results)
                return

            try:
                if is_pyro:
                    # ── Pyrogram join ────────────────────────────────
                    if _is_invite:
                        # join_chat with the hash string directly
                        await client.join_chat(_invite_hash)
                    else:
                        # _norm_target is @username or numeric id string
                        await client.join_chat(_norm_target)
                else:
                    # ── Telethon join ────────────────────────────────
                    if _is_invite:
                        await client(TelethonImportInvite(_invite_hash))
                    else:
                        # Must resolve entity first; JoinChannelRequest needs InputChannel
                        try:
                            entity = await _telethon_get_entity(client, _norm_target)
                        except Exception:
                            # Fallback: try raw target string
                            entity = await _telethon_get_entity(client, target)
                        await client(JoinChannelRequest(entity))

                results["joined"] += 1
                results["joined_ids"].append(phone)

            except (TelethonAlreadyParticipant, PyroAlreadyParticipant):
                results["already"] += 1
                results["already_ids"].append(phone)
            except (PyroInviteHashExpired, PyroInviteHashInvalid,
                    InviteHashExpiredError, InviteHashInvalidError):
                results["failed"] += 1
                results["failed_ids_arr"].append(phone)
                logger.warning(f"join [{phone}]: invite hash expired/invalid")
            except (TelethonAlreadyParticipant,):
                results["already"] += 1
                results["already_ids"].append(phone)
            except (PyroAuthKeyUnregistered, PyroUserDeactivated, PyroSessionRevoked):
                await mark_expired(phone)
                results["failed"] += 1
                results["failed_ids_arr"].append(phone)
            except SESSION_ERRORS:
                await mark_expired(phone)
                results["failed"] += 1
                results["failed_ids_arr"].append(phone)
            except Exception as e:
                err_low = str(e).lower()
                if "already" in err_low or "participant" in err_low:
                    results["already"] += 1
                    results["already_ids"].append(phone)
                else:
                    results["failed"] += 1
                    results["failed_ids_arr"].append(phone)
                    logger.warning(f"join [{phone}]: {type(e).__name__}: {e}")

        except Exception as e:
            results["failed"] += 1
            results["failed_ids_arr"].append(phone)
            logger.warning(f"join worker [{phone}]: {type(e).__name__}: {e}")
        finally:
            if client:
                try:
                    if is_pyro:
                        await client.stop()
                    else:
                        await client.disconnect()
                except Exception:
                    pass
            if progress_cb:
                await progress_cb(results)

    await asyncio.gather(*[worker(s) for s in sessions])
    return results


# ── mass_leave ────────────────────────────────────────────────
async def mass_leave(sessions: list[dict], target: str, progress_cb=None) -> dict:
    from session_manager import build_client
    from pyrogram import Client as PyroClient
    from pyrogram.errors import (
        UserNotParticipant as PyroNotParticipant,
        AuthKeyUnregistered as PyroAuthKeyUnregistered,
        UserDeactivated as PyroUserDeactivated,
        SessionRevoked as PyroSessionRevoked,
    )

    results = {
        "leaved": 0, "no_member": 0, "failed": 0,
        "leaved_ids": [], "no_member_ids": [], "failed_ids": [],
    }

    _is_invite = is_invite_link(target)
    _invite_hash = extract_invite_hash(target) if _is_invite else None
    _norm_target = normalize_join_target(target)

    async def worker(sdata: dict):
        phone = sdata["phone"]
        client = None
        is_pyro = sdata.get("client_type", "telethon") == "pyrogram"
        try:
            client = await build_client(sdata)
            if is_pyro:
                await client.start()
                me = await client.get_me()
                authorized = me is not None
            else:
                await client.connect()
                authorized = await client.is_user_authorized()

            if not authorized:
                await mark_expired(phone)
                results["failed"] += 1
                results["failed_ids"].append(phone)
                if progress_cb:
                    await progress_cb(results)
                return

            try:
                if is_pyro:
                    if _is_invite:
                        try:
                            chat = await client.get_chat(_invite_hash)
                            await client.leave_chat(chat.id)
                        except Exception as e:
                            err_low = str(e).lower()
                            if "not" in err_low and ("member" in err_low or "participant" in err_low):
                                raise PyroNotParticipant
                            raise
                    else:
                        await client.leave_chat(_norm_target)
                    results["leaved"] += 1
                    results["leaved_ids"].append(phone)
                else:
                    entity = await _telethon_get_entity(client, _norm_target)
                    await client(LeaveChannelRequest(entity))
                    results["leaved"] += 1
                    results["leaved_ids"].append(phone)

            except (TelethonNotParticipant, PyroNotParticipant):
                results["no_member"] += 1
                results["no_member_ids"].append(phone)
            except (PyroAuthKeyUnregistered, PyroUserDeactivated, PyroSessionRevoked):
                await mark_expired(phone)
                results["failed"] += 1
                results["failed_ids"].append(phone)
            except SESSION_ERRORS:
                await mark_expired(phone)
                results["failed"] += 1
                results["failed_ids"].append(phone)
            except Exception as e:
                err = str(e).lower()
                if "not" in err and ("member" in err or "participant" in err):
                    results["no_member"] += 1
                    results["no_member_ids"].append(phone)
                else:
                    results["failed"] += 1
                    results["failed_ids"].append(phone)
                    logger.warning(f"leave [{phone}]: {e}")

        except Exception as e:
            results["failed"] += 1
            results["failed_ids"].append(phone)
            logger.warning(f"leave worker [{phone}]: {e}")
        finally:
            if client:
                try:
                    if is_pyro:
                        await client.stop()
                    else:
                        await client.disconnect()
                except Exception:
                    pass
            if progress_cb:
                await progress_cb(results)

    await asyncio.gather(*[worker(s) for s in sessions])
    return results
