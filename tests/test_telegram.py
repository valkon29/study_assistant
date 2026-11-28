from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import AnswerCallbackQuery, SendMessage
from study_assistant.models import StudySession
from study_assistant.quiz import QuizGenerator
from study_assistant.telegram import make_router, parse_goal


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
    dispatcher.include_router(make_router(storage, quizzes))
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
