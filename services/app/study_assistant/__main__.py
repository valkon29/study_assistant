import asyncio
import logging
import os
import re
import sys
from datetime import UTC

import httpx
from aiogram import Bot, Dispatcher
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from psycopg.conninfo import make_conninfo
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.providers.google import GoogleProvider

from .quiz import QuizGenerator
from .reminders import send_due_reminders
from .storage import Storage
from .telegram import make_router


def parse_allowed_user_ids(value: str) -> frozenset[int]:
    if not value.strip():
        return frozenset()

    parts = [part.strip() for part in value.split(",")]
    if any(not re.fullmatch(r"[1-9][0-9]{0,15}", part) for part in parts):
        raise ValueError(
            "TELEGRAM_ALLOWED_USER_IDS должен быть списком числовых Telegram ID через запятую."
        )
    return frozenset(map(int, parts))


def configured_model(variable: str = "LLM_MODEL") -> str | GoogleModel | None:
    model = os.environ.get(variable, "").strip()
    if variable != "LLM_MODEL" and not model:
        return None
    if model and not model.startswith("google:"):
        return model

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        if model:
            raise ValueError("Задайте GEMINI_API_KEY для использования модели google:.")
        return None

    model_name = model.removeprefix("google:") if model else "gemma-4-31b-it"
    return GoogleModel(model_name, provider=GoogleProvider(api_key=api_key))


async def legacy_main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    allowed_user_ids = parse_allowed_user_ids(
        os.environ.get("TELEGRAM_ALLOWED_USER_IDS", "")
    )
    model = configured_model()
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
        quizzes = QuizGenerator(model, search if tavily_key else None)
        dispatcher = Dispatcher(disable_fsm=True)
        dispatcher.include_router(make_router(storage, quizzes, allowed_user_ids))

        scheduler = AsyncIOScheduler(timezone=UTC)
        scheduler.add_job(
            send_due_reminders,
            "interval",
            minutes=1,
            args=[bot, storage, allowed_user_ids],
            max_instances=1,
        )
        scheduler.start()
        try:
            await dispatcher.start_polling(
                bot, handle_as_tasks=False, close_bot_session=False
            )
        finally:
            scheduler.shutdown(wait=False)


async def main() -> None:
    from .mvp_runtime import run_bot, run_cli, run_worker

    logging.basicConfig(level=logging.INFO)
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    mode = sys.argv[1] if len(sys.argv) > 1 else "bot"
    if mode == "cli":
        await run_cli(sys.argv[2:])
        return
    if mode == "legacy":
        await legacy_main()
        return
    if mode not in {"bot", "worker"}:
        raise SystemExit("Используйте bot, worker, cli или legacy.")
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("Задайте TELEGRAM_BOT_TOKEN для Telegram или запустите команду cli.")
    allowed = parse_allowed_user_ids(os.environ.get("TELEGRAM_ALLOWED_USER_IDS", ""))
    if mode == "bot":
        await run_bot(token, allowed)
    else:
        await run_worker(
            token,
            allowed,
            configured_model(),
            fallback=configured_model("LLM_FALLBACK_MODEL"),
        )


if __name__ == "__main__":
    asyncio.run(main())
