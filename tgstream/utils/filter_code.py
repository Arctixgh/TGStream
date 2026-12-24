from typing import Optional
from pyrogram.filters import create

from tgstream.config import Telegram


class CustomFilters:
    @staticmethod
    def is_owner(user_id: Optional[int]) -> bool:
        return bool(user_id and Telegram.OWNER_ID and int(user_id) == int(Telegram.OWNER_ID))

    async def owner_filter(_, __, update):
        user = getattr(update, "from_user", None) or getattr(update, "sender_chat", None)
        if not user:
            return False
        return CustomFilters.is_owner(user.id)
    
    owner = create(owner_filter)
    
    async def authorized_filter(_, __, update):
        user = getattr(update, "from_user", None) or getattr(update, "sender_chat", None)
        if not user:
            return False  
        return (
            user.id in Telegram.AUTHORIZED_USERS or
            CustomFilters.is_owner(user.id)
        )

    authorized = create(authorized_filter)