import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

from .storage import Storage

logger = logging.getLogger(__name__)


async def send_due_reminders(bot: Bot, storage: Storage) -> None:
    for session in await storage.due_reminders():
        try:
            await bot.send_message(
                session.chat_id,
                f"Study reminder · {session.goal}\n"
                f"Deadline: {session.deadline.isoformat()} (UTC)\n"
                "Use /next to resume your quiz.",
            )
        except TelegramAPIError as exc:
            logger.warning("Reminder %d failed (%s)", session.id, type(exc).__name__)
            continue
        await storage.mark_reminder_sent(session.id)
