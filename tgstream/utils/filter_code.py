from pyrogram.filters import create

from tgstream.config import Telegram


class CustomFilters:
    async def owner_filter(_, __, update):
        user = update.from_user or update.sender_chat
        if not user:
            return False
        return user.id == Telegram.OWNER_ID
    
    owner = create(owner_filter)
    
    async def authorized_filter(_, __, update):
        user = update.from_user or update.sender_chat
        if not user:
            return False  
        return (
            user.id in Telegram.AUTHORIZED_USERS or
            user.id == Telegram.OWNER_ID
        )

    authorized = create(authorized_filter)