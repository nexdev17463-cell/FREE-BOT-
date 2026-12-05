from motor.motor_asyncio import AsyncIOMotorClient
from config import MONGO_URI, OWNER_ID

_client = None

def _collection():
    global _client
    if _client is None:
        _client = AsyncIOMotorClient(MONGO_URI)
    return _client["reportbot"]["access"]

# ── Main owner (from env / Secret) ──────────────────────────────────────────
def is_owner(user_id: int) -> bool:
    """True only for the primary OWNER_ID set in deployment secrets."""
    return bool(OWNER_ID and int(user_id) == OWNER_ID)

# ── Added (secondary) owners stored in DB ───────────────────────────────────
async def is_added_owner(user_id: int) -> bool:
    doc = await _collection().find_one({"user_id": int(user_id), "role": "owner"})
    return bool(doc)

async def is_any_owner(user_id: int) -> bool:
    """True for primary owner OR any DB-added owner."""
    return is_owner(user_id) or await is_added_owner(user_id)

async def add_owner(user_id: int, actor_id: int) -> bool:
    """Add a secondary owner. Cannot promote the primary owner (already owner)."""
    if is_owner(user_id):
        return False
    result = await _collection().update_one(
        {"user_id": int(user_id)},
        {"$set": {"user_id": int(user_id), "role": "owner", "granted_by": int(actor_id)}},
        upsert=True,
    )
    return bool(result.acknowledged)

async def remove_owner(user_id: int) -> bool:
    """Remove a secondary owner. The primary OWNER_ID cannot be removed."""
    if is_owner(user_id):
        return False
    result = await _collection().delete_one({"user_id": int(user_id), "role": "owner"})
    return result.deleted_count > 0

async def remove_all_owners() -> int:
    """Remove ALL secondary owners from DB. Only call from primary owner."""
    result = await _collection().delete_many({"role": "owner"})
    return result.deleted_count

async def list_owners() -> list[dict]:
    return await _collection().find({"role": "owner"}).sort("user_id", 1).to_list(length=None)

# ── Sudo helpers ─────────────────────────────────────────────────────────────
async def remember_user(user, private_chat: bool = True) -> None:
    if not user or not private_chat:
        return
    await _collection().update_one(
        {"user_id": int(user.id)},
        {"$set": {"user_id": int(user.id), "first_name": user.first_name or "",
                  "last_name": user.last_name or "", "username": user.username or "",
                  "started_private": True},
         "$setOnInsert": {"role": "user"}},
        upsert=True,
    )

async def is_sudo(user_id: int) -> bool:
    doc = await _collection().find_one({"user_id": int(user_id), "role": "sudo"})
    return bool(doc)

async def add_sudo(user_id: int, actor_id: int) -> bool:
    if is_owner(user_id):
        return False
    result = await _collection().update_one(
        {"user_id": int(user_id)},
        {"$set": {"user_id": int(user_id), "role": "sudo", "granted_by": int(actor_id)}},
        upsert=True,
    )
    return bool(result.acknowledged)

async def remove_sudo(user_id: int) -> bool:
    result = await _collection().delete_one({"user_id": int(user_id), "role": "sudo"})
    return result.deleted_count > 0

async def remove_all_sudos() -> int:
    result = await _collection().delete_many({"role": "sudo"})
    return result.deleted_count

async def list_access_users() -> list[dict]:
    return await _collection().find({"role": "sudo"}).sort("user_id", 1).to_list(length=None)


# ── Broadcast audience registry ────────────────────────────────────────────
async def remember_broadcast_chat(chat) -> None:
    """Remember a group/supergroup when the bot is added to it."""
    if not chat or chat.type not in ("group", "supergroup"):
        return
    await _collection().update_one(
        {"chat_id": int(chat.id)},
        {"$set": {"chat_id": int(chat.id), "chat_title": chat.title or "",
                  "chat_type": chat.type, "broadcast_target": True}},
        upsert=True,
    )


async def forget_broadcast_chat(chat_id: int) -> None:
    """Stop broadcasting to a group after the bot is removed from it."""
    await _collection().delete_one({"chat_id": int(chat_id), "broadcast_target": True})


async def get_broadcast_targets() -> list[int]:
    """Return users who started the bot and groups where it is currently present."""
    user_docs = await _collection().find(
        {"user_id": {"$exists": True}, "started_private": True}, {"user_id": 1, "_id": 0}
    ).to_list(length=None)
    chat_docs = await _collection().find(
        {"chat_id": {"$exists": True}, "broadcast_target": True},
        {"chat_id": 1, "_id": 0},
    ).to_list(length=None)
    return list(dict.fromkeys(
        [int(doc["user_id"]) for doc in user_docs if doc.get("user_id") is not None]
        + [int(doc["chat_id"]) for doc in chat_docs if doc.get("chat_id") is not None]
    ))
