import asyncio
import re
import logging
from telethon.tl.functions.account import ReportPeerRequest
from telethon.tl.functions.messages import ReportRequest, CheckChatInviteRequest, DeleteChatUserRequest
from telethon.tl.functions.channels import JoinChannelRequest, LeaveChannelRequest, GetParticipantRequest
from telethon.tl.functions.messages import ImportChatInviteRequest as TelethonImportInvite
from telethon.errors import (
    UserAlreadyParticipantError as TelethonAlreadyParticipant,
    UserNotParticipantError as TelethonNotParticipant,
    FloodWaitError, UserDeactivatedError,
    AuthKeyUnregisteredError, SessionRevokedError,
    InviteHashExpiredError, InviteHashInvalidError,
    InviteRequestSentError as TelethonInviteRequestSent,
    ChannelPrivateError,
)
from telethon.tl.types import (
    InputReportReasonSpam, InputReportReasonViolence,
    InputReportReasonPornography, InputReportReasonChildAbuse,
    InputReportReasonCopyright, InputReportReasonOther,
    InputReportReasonFake, InputReportReasonIllegalDrugs,
    InputReportReasonPersonalDetails, PeerChannel,
    ChatInviteAlready, ChatInvitePeek, Chat, Channel, PeerChat, InputUserSelf, InputChannel, InputPeerSelf,
)
from session_manager import mark_expired

logger = logging.getLogger(__name__)

# ── Telethon reason map ─────────────────────────────────────────────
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


# ── Link helpers ─────────────────────────────────────────────────────
def parse_message_link(target: str):
    """Return (chat_id, message_id) if target is a message link, else (None, None)."""
    m = re.match(r"https?://t\.me/c/(\d+)/(\d+)", target)
    if m:
        return int("-100" + m.group(1)), int(m.group(2))
    m = re.match(r"https?://t\.me/([a-zA-Z0-9_]+)/(\d+)", target)
    if m:
        return m.group(1), int(m.group(2))
    return None, None


def is_invite_link(target: str) -> bool:
    """True for t.me/+ and t.me/joinchat/ links (private group/channel)."""
    t = target.strip()
    return (
        bool(re.match(r"(?:https?://)?(?:www\.)?t\.me/\+[a-zA-Z0-9_-]+", t))
        or bool(re.match(r"(?:https?://)?(?:www\.)?t\.me/joinchat/[a-zA-Z0-9_-]+", t))
    )


def extract_invite_hash(target: str) -> str:
    """Extract the raw hash from a private invite link."""
    m = re.match(r"(?:https?://)?(?:www\.)?t\.me/\+([a-zA-Z0-9_-]+)", target.strip())
    if m:
        return m.group(1)
    m = re.match(r"(?:https?://)?(?:www\.)?t\.me/joinchat/([a-zA-Z0-9_-]+)", target.strip())
    if m:
        return m.group(1)
    return target.strip().lstrip("+")


def _is_already_member_error(error: Exception) -> bool:
    """Normalize already-member errors across Pyrogram/Telethon versions."""
    names = {cls.__name__.lower() for cls in type(error).__mro__}
    if names.intersection({
        "useralreadyparticipant",
        "useralreadyparticipanterror",
    }):
        return True

    values = (
        str(error),
        getattr(error, "MESSAGE", ""),
        getattr(error, "message", ""),
        getattr(error, "ID", ""),
        getattr(error, "name", ""),
    )
    text = " ".join(str(value) for value in values if value).lower()
    compact = re.sub(r"[^a-z0-9]+", "_", text)
    return any(token in compact for token in (
        "user_already_participant",
        "already_a_participant",
        "already_participant",
        "already_a_member",
        "already_joined",
        "have_already_joined",
    ))


def normalize_public_target(target: str) -> str | int:
    """
    Convert any public-group/channel target to the canonical form
    expected by Pyrogram/Telethon:
      https://t.me/username  →  @username
      @username              →  @username  (unchanged)
      username               →  @username
      -1001234567890         →  -1001234567890  (numeric, unchanged)
    Only call this for NON-invite targets.
    """
    t = target.strip()
    # https://t.me/username  (may also have a trailing /msgid we ignore here)
    m = re.match(r"https?://t\.me/([a-zA-Z0-9_]{5,})", t)
    if m:
        slug = m.group(1)
        if slug.lower() not in ("joinchat",):
            return "@" + slug
    if t.startswith("@"):
        return t
    if re.match(r"^-?\d+$", t):
        # Libraries expect numeric chat IDs as integers, not username-like strings.
        return int(t)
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
            if str(chat_id).startswith("-100"):
                raw_id = int(str(abs(chat_id))[3:])
                return await client.get_entity(PeerChannel(raw_id))
            return await client.get_entity(PeerChat(abs(chat_id)))
        except Exception as e:
            raise ValueError(f"Cannot resolve numeric chat ID (the session may not have its peer cached): {e}")
    raise ValueError(f"Cannot resolve entity: {chat_id}")


async def _telethon_resolve_invite(client, invite_hash: str):
    """
    Resolve a private invite hash to a Telethon entity.
    Returns the chat entity if the user is already a member,
    or raises TelethonNotParticipant if they are not.
    """
    info = await client(CheckChatInviteRequest(hash=invite_hash))
    if isinstance(info, ChatInviteAlready):
        # Only ChatInviteAlready confirms current membership.
        return info.chat
    # ChatInvite and ChatInvitePeek do not confirm membership.
    raise TelethonNotParticipant(request=None)


# ── Telethon report ────────────────────────────────────────────────
async def _report_telethon(client, target: str, reason_key: str,
                           report_message: str) -> tuple[bool, str]:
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
async def _report_pyrogram(client, target: str, reason_key: str,
                           report_message: str) -> tuple[bool, str]:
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
                await client.get_dialogs()
                peer = await client.resolve_peer(chat_id)
            result = await client.invoke(ReportMsg(
                peer=peer, id=[msg_id], reason=reason, message=report_message,
            ))
        else:
            try:
                peer = await client.resolve_peer(target)
            except Exception:
                await client.get_dialogs()
                peer = await client.resolve_peer(target)
            result = await client.invoke(ReportPeer(
                peer=peer, reason=reason, message=report_message,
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


async def report_once(client, target: str, reason_key: str,
                      report_message: str) -> tuple[bool, str]:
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
                authorized = await client.get_me() is not None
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
            logger.error(f"report worker [{phone}]: {err}")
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
        UserNotParticipant    as PyroNotParticipant,
        AuthKeyUnregistered   as PyroAuthKey,
        UserDeactivated       as PyroDeactivated,
        SessionRevoked        as PyroSessionRevoked,
        InviteHashExpired     as PyroInviteHashExpired,
        InviteHashInvalid     as PyroInviteHashInvalid,
    )
    from pyrogram.raw.functions.messages import ImportChatInvite as PyroImportChatInvite

    results = {
        "joined": 0, "already": 0, "request_sent": 0, "failed": 0,
        "joined_ids": [], "already_ids": [], "request_sent_ids": [], "failed_ids_arr": [],
    }

    _is_invite   = is_invite_link(target)
    _invite_hash = extract_invite_hash(target) if _is_invite else None
    _pub_target  = normalize_public_target(target) if not _is_invite else None

    async def worker(sdata: dict):
        phone  = sdata["phone"]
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
                    # ── Pyrogram ────────────────────────────────────
                    if _is_invite:
                        # Private group/channel: use raw ImportChatInvite API
                        # join_chat(hash) is unreliable — raw API is the correct way
                        await client.invoke(PyroImportChatInvite(hash=_invite_hash))
                    else:
                        # Check membership first; public join APIs can return
                        # different results/errors across group and channel types.
                        try:
                            me = await client.get_me()
                            await client.get_chat_member(_pub_target, me.id)
                            results["already"] += 1
                            results["already_ids"].append(phone)
                            return
                        except PyroNotParticipant:
                            pass
                        except Exception:
                            pass
                        await client.join_chat(_pub_target)
                else:
                    # ── Telethon ────────────────────────────────────
                    if _is_invite:
                        # Private group/channel: ImportChatInviteRequest(hash)
                        await client(TelethonImportInvite(hash=_invite_hash))
                    else:
                        # Check membership first, matching the private-invite
                        # path's explicit membership detection.
                        entity = await _telethon_get_entity(client, _pub_target)
                        try:
                            await client(GetParticipantRequest(
                                channel=entity,
                                participant=InputPeerSelf(),
                            ))
                            results["already"] += 1
                            results["already_ids"].append(phone)
                            return
                        except TelethonNotParticipant:
                            pass
                        except Exception:
                            pass
                        await client(JoinChannelRequest(entity))

                results["joined"] += 1
                results["joined_ids"].append(phone)

            except (TelethonAlreadyParticipant, PyroAlreadyParticipant):
                results["already"] += 1
                results["already_ids"].append(phone)
            except TelethonInviteRequestSent:
                results["request_sent"] += 1
                results["request_sent_ids"].append(phone)
            except (PyroInviteHashExpired, PyroInviteHashInvalid,
                    InviteHashExpiredError, InviteHashInvalidError):
                results["failed"] += 1
                results["failed_ids_arr"].append(phone)
                logger.warning(f"join [{phone}]: invite hash expired or invalid")
            except (PyroAuthKey, PyroDeactivated, PyroSessionRevoked):
                await mark_expired(phone)
                results["failed"] += 1
                results["failed_ids_arr"].append(phone)
            except SESSION_ERRORS:
                await mark_expired(phone)
                results["failed"] += 1
                results["failed_ids_arr"].append(phone)
            except Exception as e:
                # Pyrogram surfaces INVITE_REQUEST_SENT as an RPC error class;
                # Telethon is handled explicitly above. Keep this fallback
                # before the already-member check so it can never be miscounted.
                error_name = type(e).__name__.lower()
                err_low = str(e).lower()
                if error_name in ("inviterequestsent", "inviterequestsenterror") or "invite_request_sent" in err_low:
                    results["request_sent"] += 1
                    results["request_sent_ids"].append(phone)
                elif _is_already_member_error(e):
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


# ── Leave helpers ──────────────────────────────────────────────
async def _telethon_leave_entity(client, entity):
    """Leave either a channel/supergroup or a basic group."""
    if isinstance(entity, Channel):
        # Use the explicit InputChannel form so Telethon does not need to
        # re-resolve the entity while executing the leave request.
        await client(LeaveChannelRequest(
            InputChannel(channel_id=entity.id, access_hash=entity.access_hash)
        ))
    elif isinstance(entity, Chat):
        await client(DeleteChatUserRequest(chat_id=entity.id, user_id=InputUserSelf()))
    else:
        raise TypeError(f"Unsupported Telegram chat type: {type(entity).__name__}")


async def _pyrogram_leave_invite_chat(client, invite_chat):
    """Leave a private invite chat using its raw peer data."""
    from pyrogram.raw.functions.channels import LeaveChannel as PyroLeaveChannel
    from pyrogram.raw.functions.messages import DeleteChatUser as PyroDeleteChatUser
    from pyrogram.raw.types import (
        Channel as PyroRawChannel,
        Chat as PyroRawChat,
        InputChannel as PyroInputChannel,
        InputUserSelf as PyroInputUserSelf,
    )

    if isinstance(invite_chat, PyroRawChannel):
        try:
            await client.invoke(PyroLeaveChannel(
                channel=PyroInputChannel(
                    channel_id=invite_chat.id,
                    access_hash=invite_chat.access_hash,
                )
            ))
            return
        except Exception as raw_error:
            # Fall back to Pyrogram's high-level leave method if the raw
            # peer request is rejected by a library/version-specific wrapper.
            chat_id = int(f"-100{invite_chat.id}")
            try:
                await client.leave_chat(chat_id)
                return
            except Exception:
                raise raw_error
    elif isinstance(invite_chat, PyroRawChat):
        try:
            await client.invoke(PyroDeleteChatUser(
                chat_id=invite_chat.id,
                user_id=PyroInputUserSelf(),
            ))
            return
        except Exception as raw_error:
            try:
                await client.leave_chat(-invite_chat.id)
                return
            except Exception:
                raise raw_error
    else:
        raise TypeError(f"Unsupported Pyrogram invite chat type: {type(invite_chat).__name__}")


# ── mass_leave ────────────────────────────────────────────────
async def mass_leave(sessions: list[dict], target: str, progress_cb=None) -> dict:
    from session_manager import build_client
    from pyrogram.errors import (
        UserNotParticipant as PyroNotParticipant,
        AuthKeyUnregistered as PyroAuthKey,
        UserDeactivated     as PyroDeactivated,
        SessionRevoked      as PyroSessionRevoked,
    )
    from pyrogram.raw.functions.messages import CheckChatInvite as PyroCheckInvite
    from pyrogram.raw.types import ChatInviteAlready as PyroInviteAlready

    results = {
        "leaved": 0, "no_member": 0, "failed": 0,
        "leaved_ids": [], "no_member_ids": [], "failed_ids": [],
    }

    _is_invite   = is_invite_link(target)
    _invite_hash = extract_invite_hash(target) if _is_invite else None
    _pub_target  = normalize_public_target(target) if not _is_invite else None

    async def worker(sdata: dict):
        phone  = sdata["phone"]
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
                results["failed_ids"].append(phone)
                return

            try:
                if is_pyro:
                    if _is_invite:
                        invite_info = await client.invoke(PyroCheckInvite(hash=_invite_hash))
                        if not isinstance(invite_info, PyroInviteAlready):
                            raise PyroNotParticipant()
                        await _pyrogram_leave_invite_chat(client, invite_info.chat)
                    else:
                        # Pyrogram handles public @username and numeric chat IDs.
                        await client.leave_chat(_pub_target)
                else:
                    if _is_invite:
                        # Check only; never import the invite while leaving.
                        entity = await _telethon_resolve_invite(client, _invite_hash)
                    else:
                        entity = await _telethon_get_entity(client, _pub_target)
                    await _telethon_leave_entity(client, entity)

                results["leaved"] += 1
                results["leaved_ids"].append(phone)

            except (TelethonNotParticipant, PyroNotParticipant):
                results["no_member"] += 1
                results["no_member_ids"].append(phone)
            except (PyroAuthKey, PyroDeactivated, PyroSessionRevoked):
                await mark_expired(phone)
                results["failed"] += 1
                results["failed_ids"].append(phone)
            except SESSION_ERRORS:
                await mark_expired(phone)
                results["failed"] += 1
                results["failed_ids"].append(phone)
            except Exception as e:
                err_low = str(e).lower()
                error_name = type(e).__name__.lower()
                if (
                    "not participant" in err_low
                    or "not a member" in err_low
                    or "user_not_participant" in err_low
                    or error_name in ("usernotparticipant", "usernotparticipanterror")
                ):
                    results["no_member"] += 1
                    results["no_member_ids"].append(phone)
                else:
                    results["failed"] += 1
                    results["failed_ids"].append(phone)
                    logger.warning(f"leave [{phone}]: {type(e).__name__}: {e}")

        except Exception as e:
            results["failed"] += 1
            results["failed_ids"].append(phone)
            logger.warning(f"leave worker [{phone}]: {type(e).__name__}: {e}")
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
