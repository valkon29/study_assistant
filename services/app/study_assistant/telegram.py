import logging
from datetime import UTC, date, datetime

import httpx
from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from pydantic import ValidationError
from pydantic_ai.exceptions import AgentRunError

from .models import StudySession
from .quiz import QuizGenerator
from .storage import Storage

logger = logging.getLogger(__name__)
GOAL_USAGE = "Используйте /goal ГГГГ-ММ-ДД <что хотите изучить>."


class QuizAnswer(CallbackData, prefix="quiz"):
    session_id: int
    option: int


def parse_goal(value: str) -> tuple[date, str]:
    parts = value.strip().split(maxsplit=1)
    if len(parts) != 2 or len(parts[1]) > 500:
        raise ValueError(GOAL_USAGE)

    try:
        deadline = date.fromisoformat(parts[0])
    except ValueError as exc:
        raise ValueError(GOAL_USAGE) from exc

    if parts[0] != deadline.isoformat():
        raise ValueError(GOAL_USAGE)
    if deadline < datetime.now(UTC).date():
        raise ValueError("Выберите сегодняшнюю или будущую дату в UTC.")
    return deadline, parts[1]


async def send_quiz(message: Message, session: StudySession) -> None:
    choices = []
    buttons = []
    for index, option in enumerate(session.quiz.options):
        label = chr(ord("A") + index)
        choices.append(f"{label}. {option}")
        buttons.append(
            InlineKeyboardButton(
                text=label,
                callback_data=QuizAnswer(session_id=session.id, option=index).pack(),
            )
        )
    await message.answer(
        "\n\n".join([session.quiz.question, "\n".join(choices)]),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[buttons]),
    )


def make_router(
    storage: Storage, quizzes: QuizGenerator, allowed_user_ids: frozenset[int]
) -> Router:
    router = Router()
    router.message.filter(F.chat.type == ChatType.PRIVATE)
    router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

    @router.message(Command("start"))
    async def start(message: Message) -> None:
        if message.from_user is None:
            return
        user_id = message.from_user.id
        id_message = f"Ваш Telegram ID — {user_id}."
        if user_id not in allowed_user_ids:
            await message.answer(
                f"{id_message}\nПопросите администратора бота добавить вас."
            )
            return
        await message.answer(
            f"{GOAL_USAGE}\nИспользуйте /status, чтобы посмотреть прогресс, "
            f"или /next, чтобы продолжить.\n\n"
            f"{id_message}"
        )

    study = Router()
    allowed_sender = F.from_user.id.in_(allowed_user_ids)
    study.message.filter(allowed_sender)
    study.callback_query.filter(allowed_sender)
    router.include_router(study)

    @study.message(Command("goal"))
    async def set_goal(message: Message, command: CommandObject) -> None:
        try:
            deadline, goal = parse_goal(command.args or "")
        except ValueError as exc:
            await message.answer(str(exc))
            return

        try:
            quiz = await quizzes.generate(goal)
        except (AgentRunError, httpx.HTTPError, ValidationError) as exc:
            logger.warning("Quiz generation failed (%s)", type(exc).__name__)
            await message.answer(
                "Сейчас не удалось подготовить тест. Попробуйте /goal ещё раз."
            )
            return

        session = await storage.create_session(message.chat.id, goal, deadline, quiz)
        if quizzes.agent is None:
            await message.answer(
                "Цель сохранена. Вот пробный тест, чтобы попробовать ответы."
            )
        await send_quiz(message, session)

    @study.message(Command("status"))
    async def status(message: Message) -> None:
        session = await storage.latest_session(message.chat.id)
        if session is None:
            await message.answer(GOAL_USAGE)
            return

        progress = "Ожидаю ваш ответ. Используйте /next, чтобы увидеть вопрос."
        if session.selected_option is not None:
            progress = "Тест завершён · " + (
                "верно" if session.answered_correctly else "неверно"
            )
        await message.answer(
            f"{session.goal}\nДедлайн {session.deadline.isoformat()}\n\n{progress}"
        )

    @study.message(Command("next"))
    async def next_question(message: Message) -> None:
        session = await storage.latest_session(message.chat.id)
        if session is None:
            await message.answer(GOAL_USAGE)
        elif session.selected_option is not None:
            await message.answer(
                "Вы уже завершили этот тест. Используйте /status, "
                "чтобы посмотреть прогресс."
            )
        else:
            await send_quiz(message, session)

    @study.callback_query(QuizAnswer.filter())
    async def answer(callback: CallbackQuery, callback_data: QuizAnswer) -> None:
        if not isinstance(callback.message, Message):
            await callback.answer("Используйте /next, чтобы открыть текущий тест.")
            return

        session = await storage.record_answer(
            callback.message.chat.id, callback_data.session_id, callback_data.option
        )
        if session is None:
            await callback.answer(
                "Этот ответ недоступен. Используйте /status, чтобы посмотреть прогресс."
            )
            return

        await callback.answer("Ответ сохранён")
        quiz = session.quiz
        feedback = (
            "Верно!"
            if session.answered_correctly
            else f"Правильный ответ: {quiz.options[quiz.correct_option]}."
        )
        if quiz.source_url:
            feedback = f"{feedback}\n\n{quiz.explanation}\n\nИсточник: {quiz.source_url}"
        else:
            feedback = f"{feedback}\n\n{quiz.explanation}"
        await callback.message.answer(feedback)

    return router
