import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

from .storage import Storage

logger = logging.getLogger(__name__)


async def send_due_reminders(
    bot: Bot, storage: Storage, allowed_user_ids: frozenset[int]
) -> None:
    if not allowed_user_ids:
        return

    for session in await storage.due_reminders():
        if session.chat_id not in allowed_user_ids:
            continue
        try:
            await bot.send_message(
                session.chat_id,
                f"Напоминание об учёбе · {session.goal}\n"
                f"Дедлайн: {session.deadline.isoformat()} (UTC)\n"
                "Используйте /next, чтобы продолжить тест.",
            )
        except TelegramAPIError as exc:
            logger.warning("Reminder %d failed (%s)", session.id, type(exc).__name__)
            continue
        await storage.mark_reminder_sent(session.id)
