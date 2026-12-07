from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery, SendMessage, SendRichMessage
from aiogram.types import InputRichMessage
from study_assistant.__main__ import parse_allowed_user_ids
from study_assistant.models import StudySession
from study_assistant.mvp_jobs import Button, Job, Reply, StudyRequest
from study_assistant.mvp_runtime import send_reply
from study_assistant.quiz import QuizGenerator
from study_assistant.telegram import make_router, parse_goal


def test_parses_telegram_allowlist():
    assert parse_allowed_user_ids("") == frozenset()
    assert parse_allowed_user_ids("  ") == frozenset()
    assert parse_allowed_user_ids("42, 4503599627370495,42") == {42, 4503599627370495}


@pytest.mark.parametrize("value", ["42,typo", "42,", "-42", "0", "@teammate"])
def test_rejects_invalid_telegram_allowlist(value):
    with pytest.raises(ValueError, match="TELEGRAM_ALLOWED_USER_IDS"):
        parse_allowed_user_ids(value)


@pytest.mark.parametrize(
    "value", ["Learn Python", "20261201 Learn Python", "2026-02-30 Python"]
)
def test_goal_requires_an_iso_deadline_and_topic(value):
    with pytest.raises(ValueError):
        parse_goal(value)


async def test_telegram_quiz_flow():
    now = datetime.now(UTC)
    deadline = (now + timedelta(days=1)).date()
    telegram = AsyncMock(return_value=True)
    bot = Bot("123:test-token", session=telegram)
    storage = Mock()
    quizzes = QuizGenerator(None)
    session = StudySession(
        id=1,
        chat_id=42,
        goal="Learn Python",
        deadline=deadline,
        quiz=await quizzes.generate("Learn Python"),
        selected_option=None,
    )
    storage.create_session = AsyncMock(return_value=session)
    storage.latest_session = AsyncMock(return_value=session)
    storage.record_answer = AsyncMock(
        return_value=session.model_copy(update={"selected_option": 0})
    )
    dispatcher = Dispatcher(disable_fsm=True)
    dispatcher.include_router(make_router(storage, quizzes, frozenset({42, 123})))
    user = {"id": 42, "is_bot": False, "first_name": "Learner"}
    message = {
        "message_id": 1,
        "date": int(now.timestamp()),
        "chat": {"id": 42, "type": "private"},
        "from": user,
    }

    await dispatcher.feed_raw_update(
        bot,
        {
            "update_id": 1,
            "message": {**message, "text": f"/goal {deadline} Learn Python"},
        },
    )

    storage.create_session.assert_awaited_once_with(
        42, "Learn Python", deadline, session.quiz
    )
    sent_quiz = telegram.await_args.args[1]
    assert isinstance(sent_quiz, SendMessage)
    button = sent_quiz.reply_markup.inline_keyboard[0][0]

    telegram.reset_mock()
    await dispatcher.feed_raw_update(
        bot,
        {
            "update_id": 2,
            "callback_query": {
                "id": "answer",
                "from": user,
                "message": {**message, "text": sent_quiz.text},
                "chat_instance": "test-chat",
                "data": button.callback_data,
            },
        },
    )

    storage.record_answer.assert_awaited_once_with(42, 1, 0)
    assert isinstance(telegram.await_args_list[0].args[1], AnswerCallbackQuery)
    assert "Объяснение идеи по памяти" in telegram.await_args.args[1].text

    storage.latest_session.return_value = storage.record_answer.return_value
    await dispatcher.feed_raw_update(
        bot, {"update_id": 3, "message": {**message, "text": "/status"}}
    )
    assert "Тест завершён · неверно" in telegram.await_args.args[1].text


@pytest.mark.parametrize("allowed_user_ids", [frozenset(), frozenset({42})])
async def test_unlisted_sender_gets_only_their_id(allowed_user_ids):
    telegram = AsyncMock(return_value=True)
    bot = Bot("123:test-token", session=telegram)
    storage = AsyncMock()
    quizzes = AsyncMock()
    dispatcher = Dispatcher(disable_fsm=True)
    dispatcher.include_router(make_router(storage, quizzes, allowed_user_ids))
    user = {"id": 99, "is_bot": False, "first_name": "Visitor"}
    message = {
        "message_id": 1,
        "date": int(datetime.now(UTC).timestamp()),
        "chat": {"id": 42, "type": "private"},
        "from": user,
    }

    await dispatcher.feed_raw_update(
        bot, {"update_id": 1, "message": {**message, "text": "/start"}}
    )
    telegram.assert_awaited_once()
    response = telegram.await_args.args[1]
    assert (
        response.text
        == "Ваш Telegram ID — 99.\nПопросите администратора бота добавить вас."
    )
    telegram.reset_mock()

    deadline = (datetime.now(UTC) + timedelta(days=1)).date()
    for update_id, command in enumerate(
        (f"/goal {deadline} Learn Python", "/status", "/next"), start=2
    ):
        await dispatcher.feed_raw_update(
            bot, {"update_id": update_id, "message": {**message, "text": command}}
        )
    await dispatcher.feed_raw_update(
        bot,
        {
            "update_id": 5,
            "callback_query": {
                "id": "answer",
                "from": user,
                "message": {**message, "text": "Quiz"},
                "chat_instance": "test-chat",
                "data": "quiz:1:0",
            },
        },
    )

    telegram.assert_not_awaited()
    assert not quizzes.mock_calls
    assert not storage.mock_calls


def _job_and_markdown_reply() -> tuple[Job, Reply]:
    job = Job(
        id=1,
        request_key="m:1:1",
        learner_id=42,
        chat_id=42,
        request=StudyRequest(text="hello"),
        result=None,
        attempts=0,
    )
    reply = Reply(
        text="# Embeddings\n\nEmbeddings map items to vectors.\n\n- point one\n- point two",
        buttons=[Button(label="Далее", action="next:abc")],
        markdown=True,
    )
    return job, reply


async def test_send_reply_uses_rich_message_for_markdown():
    session = AsyncMock(return_value=True)
    bot = Bot("123:test-token", session=session)
    job, reply = _job_and_markdown_reply()

    await send_reply(bot, Mock(), job, reply)

    method = session.await_args.args[1]
    assert isinstance(method, SendRichMessage)
    assert method.chat_id == 42
    assert method.rich_message.markdown == reply.text
    assert method.reply_markup.inline_keyboard[0][0].callback_data == "next:abc"


async def test_send_reply_falls_back_to_plain_text_when_rich_message_fails():
    session = AsyncMock(return_value=True)
    session.side_effect = [
        TelegramBadRequest(
            method=SendRichMessage(
                chat_id=42, rich_message=InputRichMessage(markdown="x")
            ),
            message="unsupported",
        ),
        True,
    ]
    bot = Bot("123:test-token", session=session)
    job, reply = _job_and_markdown_reply()

    await send_reply(bot, Mock(), job, reply)

    method = session.await_args.args[1]
    assert isinstance(method, SendMessage)
    assert method.chat_id == 42
    assert "Embeddings" in method.text


def test_code_after_a_list_item_is_separated_by_blank_lines():
    from study_assistant.mvp_runtime import separate_code_blocks

    text = (
        "- **Пример**:\n```python\ndef a():\n    yield 1\n\ndef b():\n    yield 2\n```\n"
        "- **Нюанс**: текст"
    )
    assert separate_code_blocks(text) == (
        "- **Пример**:\n\n```python\ndef a():\n    yield 1\n\ndef b():\n    yield 2\n```\n\n"
        "- **Нюанс**: текст"
    )
    assert separate_code_blocks("Текст\n\n```\nx\n```\n") == "Текст\n\n```\nx\n```\n"
