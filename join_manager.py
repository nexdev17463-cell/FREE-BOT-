from motor.motor_asyncio import AsyncIOMotorClient
from config import MONGO_URI

_client = None


def _collection():
    global _client
    if _client is None:
        _client = AsyncIOMotorClient(MONGO_URI)
    return _client["reportbot"]["join_links"]


async def list_join_link_records() -> list[dict]:
    return await _collection().find({}).sort("link", 1).to_list(length=None)


async def add_join_link(link: str, chat_id: int | str, actor_id: int,
                        title: str = "") -> bool:
    result = await _collection().update_one(
        {"link": link},
        {
            "$set": {
                "link": link,
                "chat_id": str(chat_id),
                "title": title or "",
                "source": "added",
                "active": True,
                "added_by": int(actor_id),
            },
            "$unset": {"secret_disabled": "", "removed_by": "", "removed_at": ""},
        },
        upsert=True,
    )
    return bool(result.acknowledged)


async def disable_join_link(link: str, actor_id: int) -> str:
    """Disable a DB link or suppress a matching JOIN_LINK secret entry."""
    current = await _collection().find_one({"link": link})
    if current and current.get("source") == "added":
        await _collection().update_one(
            {"link": link},
            {"$set": {"active": False, "removed_by": int(actor_id)}},
        )
        return "database"

    await _collection().update_one(
        {"link": link},
        {
            "$set": {
                "link": link,
                "source": "secret",
                "secret_disabled": True,
                "active": False,
                "removed_by": int(actor_id),
            }
        },
        upsert=True,
    )
    return "secret"
