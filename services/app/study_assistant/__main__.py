import asyncio
import logging
import os
from datetime import UTC

import httpx
from aiogram import Bot, Dispatcher
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from psycopg.conninfo import make_conninfo

from .quiz import QuizGenerator
from .reminders import send_due_reminders
from .storage import Storage
from .telegram import make_router


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    storage = Storage(
        make_conninfo(
            host=os.environ.get("POSTGRES_HOST", "db"),
            dbname=os.environ.get("POSTGRES_DB", "study_assistant"),
            user=os.environ.get("POSTGRES_USER", "study_assistant"),
            password=os.environ["POSTGRES_PASSWORD"],
            connect_timeout=5,
        )
    )
    await storage.migrate()

    tavily_key = os.environ.get("TAVILY_API_KEY")
    headers = {"Authorization": f"Bearer {tavily_key}"} if tavily_key else {}
    async with (
        Bot(token) as bot,
        httpx.AsyncClient(
            base_url="https://api.tavily.com", headers=headers, timeout=10
        ) as search,
    ):
        quizzes = QuizGenerator(
            os.environ.get("LLM_MODEL"), search if tavily_key else None
        )
        dispatcher = Dispatcher(disable_fsm=True)
        dispatcher.include_router(make_router(storage, quizzes))

        scheduler = AsyncIOScheduler(timezone=UTC)
        scheduler.add_job(
            send_due_reminders,
            "interval",
            minutes=1,
            args=[bot, storage],
            max_instances=1,
        )
        scheduler.start()
        try:
            await dispatcher.start_polling(
                bot, handle_as_tasks=False, close_bot_session=False
            )
        finally:
            scheduler.shutdown(wait=False)


if __name__ == "__main__":
    asyncio.run(main())
