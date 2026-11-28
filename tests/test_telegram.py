from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import AnswerCallbackQuery, SendMessage
from study_assistant.__main__ import parse_allowed_user_ids
from study_assistant.models import StudySession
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
    assert "Explaining the idea from memory" in telegram.await_args.args[1].text

    storage.latest_session.return_value = storage.record_answer.return_value
    await dispatcher.feed_raw_update(
        bot, {"update_id": 3, "message": {**message, "text": "/status"}}
    )
    assert "Quiz complete · incorrect" in telegram.await_args.args[1].text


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
        == "Your Telegram user ID is 99.\nAsk the bot administrator to add you."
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
