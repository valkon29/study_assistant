from datetime import UTC, datetime
from shutil import which
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendDocument, SendMessage, SendPhoto
from study_assistant.generation import StudyGenerator
from study_assistant.mvp import StudyApp
from study_assistant.mvp_jobs import Job, Reply, StudyRequest
from study_assistant.mvp_runtime import send_reply
from study_assistant.roadmap import (
    Checkpoint,
    CheckpointAttempt,
    Goal,
    Lesson,
    LessonPrerequisite,
    Roadmap,
    StudyEvent,
)
from study_assistant.roadmap_graph import _roadmap_dot


def _lesson(title: str, order: int, **kwargs) -> Lesson:
    return Lesson(
        title=title,
        stage_key="stage",
        objectives=[],
        concepts=[],
        estimated_minutes=30,
        required=True,
        schedule_order=order,
        **kwargs,
    )


@pytest.fixture
def goal() -> Goal:
    completed = _lesson("Эмбеддинги & <поиск>", 1)
    started = _lesson("Оценка выдачи", 2, material_status="ready")
    locked = _lesson("Сравнение моделей", 3)
    independent = _lesson("Механизм внимания", 4)
    removed = _lesson("Удалённый урок", 5, removed_at=datetime.now(UTC))
    checkpoint = Checkpoint(
        lesson_id=completed.id, goal_revision=1, questions=[], pass_correct_count=2
    )
    return Goal(
        learner_id=42,
        topic="Подготовка по NLP",
        status="active",
        revision=1,
        roadmap=Roadmap(
            goal_revision=1,
            revision=1,
            stages=[],
            lessons=[completed, started, locked, independent, removed],
            prerequisites=[
                LessonPrerequisite(prerequisite_lesson_id=lesson.id, lesson_id=locked.id)
                for lesson in [completed, started, removed]
            ],
        ),
        events=[StudyEvent(kind="lesson_started", lesson_id=started.id)],
        checkpoints=[checkpoint],
        attempts=[
            CheckpointAttempt(
                checkpoint_id=checkpoint.id,
                request_key="first",
                answers=[],
                correct_count=2,
                passed=True,
                missed_concept_keys=[],
                submitted_at=datetime.now(UTC),
            )
        ],
    )


async def test_roadmap_command_keeps_progress_edges_and_lesson_buttons(goal):
    app = StudyApp(AsyncMock(), Mock(), StudyGenerator())
    app.goals.get.return_value = goal

    reply = await app.handle(42, StudyRequest(text="/roadmap"), "m:42:1")
    reply = Reply.model_validate_json(reply.model_dump_json())

    completed, started, locked, independent, removed = goal.roadmap.lessons
    graph = reply.roadmap_graph
    assert [(lesson.id, lesson.status) for lesson in graph.lessons] == [
        (completed.id, "completed"),
        (started.id, "in_progress"),
        (locked.id, "locked"),
        (independent.id, "needs_sources"),
    ]
    assert graph.prerequisites == goal.roadmap.prerequisites[:2]
    assert [button.action for button in reply.buttons] == [
        f"l:{lesson.id.hex}" for lesson in [completed, started, locked, independent]
    ]
    dot = _roadmap_dot(graph)
    assert "Эмбеддинги &amp; &lt;поиск&gt;" in dot
    assert "lesson_0 -> lesson_2;" in dot
    assert "lesson_1 -> lesson_2;" in dot
    assert "lesson_3 [label=" in dot
    assert removed.title not in dot


def _job() -> Job:
    return Job(
        id=1,
        request_key="m:42:1",
        learner_id=42,
        chat_id=42,
        request=StudyRequest(text="/roadmap"),
        result=None,
        attempts=0,
    )


@pytest.mark.skipif(which("dot") is None, reason="Graphviz is installed in the app image")
async def test_telegram_sends_rendered_graph_before_lesson_buttons(goal):
    session = AsyncMock(return_value=True)
    reply = StudyApp._roadmap_view(goal)

    await send_reply(Bot("123:test-token", session=session), Mock(), _job(), reply)

    photo, text = [call.args[1] for call in session.await_args_list]
    assert isinstance(photo, SendPhoto)
    assert photo.chat_id == 42
    assert photo.photo.data.startswith(b"\x89PNG\r\n\x1a\n")
    assert "Подготовка по NLP" in photo.caption
    assert isinstance(text, SendMessage)
    assert text.reply_markup.inline_keyboard[0][0].callback_data == reply.buttons[0].action
    assert "завершено" in text.text


async def test_large_roadmap_is_sent_as_a_file(goal, monkeypatch):
    session = AsyncMock(return_value=True)
    monkeypatch.setattr(
        "study_assistant.mvp_runtime.render_roadmap_graph",
        lambda graph: (b"png", 2000, 600),
    )

    reply = StudyApp._roadmap_view(goal)
    await send_reply(Bot("123:test-token", session=session), Mock(), _job(), reply)

    document = session.await_args_list[0].args[1]
    assert isinstance(document, SendDocument)
    assert document.document.filename == "roadmap.png"


async def test_roadmap_remains_usable_if_telegram_rejects_the_image(goal, monkeypatch):
    session = AsyncMock()
    session.side_effect = [
        TelegramBadRequest(method=SendPhoto(chat_id=42, photo="image"), message="rejected"),
        TelegramBadRequest(
            method=SendDocument(chat_id=42, document="image"), message="rejected"
        ),
        True,
    ]
    monkeypatch.setattr(
        "study_assistant.mvp_runtime.render_roadmap_graph",
        lambda graph: (b"png", 600, 400),
    )
    reply = StudyApp._roadmap_view(goal)

    await send_reply(Bot("123:test-token", session=session), Mock(), _job(), reply)

    text = session.await_args.args[1]
    assert isinstance(text, SendMessage)
    assert text.text == reply.text
    assert text.reply_markup.inline_keyboard[0][0].callback_data == reply.buttons[0].action


async def test_roadmap_remains_usable_without_graphviz(goal, monkeypatch):
    session = AsyncMock(return_value=True)

    def missing_renderer(*args, **kwargs):
        raise FileNotFoundError("dot")

    monkeypatch.setattr("study_assistant.roadmap_graph.run", missing_renderer)
    reply = StudyApp._roadmap_view(goal)

    await send_reply(Bot("123:test-token", session=session), Mock(), _job(), reply)

    session.assert_awaited_once()
    assert isinstance(session.await_args.args[1], SendMessage)
