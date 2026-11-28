import asyncio
import os
import secrets
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from psycopg import AsyncConnection
from study_assistant.quiz import QuizGenerator
from study_assistant.reminders import send_due_reminders
from study_assistant.storage import Storage


async def test_postgres_preserves_pending_reminders_and_accepts_an_answer_once():
    conninfo = os.environ.get("TEST_POSTGRES_DSN")
    if conninfo is None:
        pytest.skip(
            "Set TEST_POSTGRES_DSN to a disposable PostgreSQL database with pgvector"
        )

    storage = Storage(conninfo)
    await storage.migrate()
    chat_id = secrets.randbelow(2**62)
    quiz = await QuizGenerator(None).generate("Learn how to learn")
    yesterday = datetime.now(UTC).date() - timedelta(days=1)
    try:
        old = await storage.create_session(chat_id, "Older goal", yesterday, quiz)
        current = await storage.create_session(chat_id, "Current goal", yesterday, quiz)
        restarted = Storage(conninfo)
        await restarted.migrate()
        assert await restarted.latest_session(chat_id) == current
        assert await restarted.record_answer(chat_id, old.id, 0) is None
        assert (
            await restarted.record_answer(chat_id, current.id, len(quiz.options))
            is None
        )
        assert await restarted.record_answer(chat_id + 1, current.id, 0) is None

        bot = AsyncMock()
        await send_due_reminders(bot, restarted, frozenset({chat_id + 1}))
        bot.send_message.assert_not_awaited()

        allowed_user_ids = frozenset({chat_id})
        await send_due_reminders(bot, restarted, allowed_user_ids)
        await send_due_reminders(bot, restarted, allowed_user_ids)
        sent_to = [call.args[0] for call in bot.send_message.await_args_list]
        assert sent_to.count(chat_id) == 1

        attempts = await asyncio.gather(
            restarted.record_answer(chat_id, current.id, 1),
            restarted.record_answer(chat_id, current.id, 1),
        )
        saved = [answer for answer in attempts if answer is not None]
        assert len(saved) == 1
        assert saved[0].answered_correctly
        assert await Storage(conninfo).latest_session(chat_id) == saved[0]
    finally:
        async with await AsyncConnection.connect(conninfo) as conn:
            await conn.execute(
                "DELETE FROM study_sessions WHERE chat_id = %s", (chat_id,)
            )
