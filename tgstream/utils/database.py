from motor.motor_asyncio import (
    AsyncIOMotorClient,
    AsyncIOMotorDatabase,
)

from tgstream.config import Telegram
from tgstream.logger import get_logger

LOGGER = get_logger("tgstream.database")


class Database:
    _client: AsyncIOMotorClient | None = None
    _db: AsyncIOMotorDatabase | None = None

    def __init__(
        self,
        db_name: str = Telegram.DB_NAME,
        uri: str = Telegram.DB_URI,
    ):
        self.uri = uri
        self.db_name = db_name

    @property
    def client(self):
        return Database._client

    @property
    def db(self):
        return Database._db

    @property
    def playlists(self):
        return self.db.playlists

    async def connect(self):
        if Database._client:
            return
        try:
            Database._client = AsyncIOMotorClient(
                self.uri,
                maxPoolSize=100,
                minPoolSize=5,
                serverSelectionTimeoutMS=5000,
            )
            Database._db = Database._client[self.db_name]
            await Database._client.admin.command("ping")
            await self.create_indexes()
            LOGGER.info_debug(
                "MongoDB connected",
                db_name=self.db_name,
            )
        except Exception as e:
            LOGGER.error(
                f"MongoDB connection failed: {e}"
            )
            Database._client = None
            Database._db = None
            raise

    async def disconnect(self):
        if not Database._client:
            return
        Database._client.close()
        Database._client = None
        Database._db = None
        LOGGER.info_debug(
            "MongoDB disconnected",
            db_name=self.db_name,
        )

    async def create_indexes(self):
        try:
            await self.playlists.create_index(
                "chat_id",
                unique=True,
                background=True,
            )
            LOGGER.info_debug(
                "MongoDB indexes created"
            )
        except Exception as e:
            LOGGER.error(
                f"Index creation failed: {e}"
            )
            

    async def get_playlist(
        self,
        chat_id: int | str,
    ):
        return await self.playlists.find_one(
            {"chat_id": chat_id}
        )

    async def save_playlist(
        self,
        chat_id: int | str,
        data: dict,
    ):
        await self.playlists.update_one(
            {"chat_id": chat_id},
            {"$set": data},
            upsert=True,
        )

    async def delete_playlist(
        self,
        chat_id: int | str,
    ):
        await self.playlists.delete_one(
            {"chat_id": chat_id}
        )

    async def playlist_exists(
        self,
        chat_id: int | str,
    ) -> bool:
        data = await self.playlists.find_one(
            {"chat_id": chat_id},
            {"_id": 1},
        )
        return bool(data)

    async def update_current_index(
        self,
        chat_id: int | str,
        index: int,
    ):
        await self.playlists.update_one(
            {"chat_id": chat_id},
            {
                "$set": {
                    "player.current_index": index
                }
            }
        )

    async def append_playlist_items(
        self,
        chat_id: int | str,
        items: list[int],
    ):
        await self.playlists.update_one(
            {"chat_id": chat_id},
            {
                "$addToSet": {
                    "playlist": {
                        "$each": items
                    }
                }
            }
        )