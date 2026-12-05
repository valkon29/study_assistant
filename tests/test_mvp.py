from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from study_assistant.generation import AppIntent, _demo_intent, _parse_ru_date
from study_assistant.mvp import StudyApp
from study_assistant.roadmap import (
    Answer,
    Checkpoint,
    CheckpointAttempt,
    Choice,
    Concept,
    Goal,
    Lesson,
    Question,
)


def _lesson(**overrides) -> Lesson:
    fields = dict(
        stage_key="stage-1",
        title="Vectors",
        objectives=["Understand vectors"],
        concepts=[Concept(key="vectors", label="Vectors")],
        estimated_minutes=30,
        required=True,
    )
    fields.update(overrides)
    return Lesson(**fields)


def _goal(**overrides) -> Goal:
    fields = dict(learner_id=1, topic="Linear algebra")
    fields.update(overrides)
    return Goal(**fields)


def test_last_attempt_context_returns_empty_without_lesson():
    goal = _goal()
    assert StudyApp._last_attempt_context(None, goal, None) == []


def test_last_attempt_context_returns_empty_without_attempt():
    goal = _goal()
    lesson = _lesson()
    assert StudyApp._last_attempt_context(None, goal, lesson) == []


def test_last_attempt_context_reports_latest_attempt_outcome():
    lesson = _lesson()
    chunk_id = uuid4()
    question = Question(
        concept_key="vectors",
        prompt="What is a vector?",
        choices=[Choice(id=1, text="A direction and magnitude"), Choice(id=2, text="A scalar")],
        correct_choice_id=1,
        explanation="Vectors have both magnitude and direction.",
        evidence_chunk_ids=[chunk_id],
    )
    checkpoint = Checkpoint(lesson_id=lesson.id, goal_revision=0, questions=[question])
    attempt = CheckpointAttempt(
        checkpoint_id=checkpoint.id,
        request_key="attempt-1",
        answers=[Answer(question_id=question.id, choice_id=2)],
        correct_count=0,
        passed=False,
        missed_concept_keys=["vectors"],
    )
    goal = _goal(checkpoints=[checkpoint], attempts=[attempt])

    context = StudyApp._last_attempt_context(None, goal, lesson)

    assert len(context) == 1
    entry = context[0]
    assert entry["concept_key"] == "vectors"
    assert entry["chosen_answer"] == "A scalar"
    assert entry["correct"] is False
    assert entry["evidence_chunk_ids"] == [chunk_id]


@pytest.mark.parametrize(
    "message, kind",
    [
        ("поставь цель выучить python", "start_goal"),
        ("set a goal to learn python", "start_goal"),
        ("покажи демо", "demo"),
        ("что дальше", "next"),
        ("покажи план обучения", "roadmap"),
    ],
)
def test_demo_intent_recognizes_implicit_commands(message, kind):
    intent = _demo_intent(message, has_goal=True)
    assert isinstance(intent, AppIntent)
    assert intent.kind == kind


def test_demo_intent_ignores_goal_only_commands_without_a_goal():
    intent = _demo_intent("что дальше", has_goal=False)
    assert intent.kind == "none"


@pytest.mark.parametrize(
    "message",
    [
        "can you explain how attention masking works",
        "можно изучить тему векторов подробнее",
    ],
)
def test_demo_intent_does_not_hijack_study_questions(message):
    intent = _demo_intent(message, has_goal=True)
    assert intent.kind != "start_goal"


def test_demo_intent_extracts_goal_argument():
    intent = _demo_intent("поставь цель выучить python", has_goal=False)
    assert intent.kind == "start_goal"
    assert intent.argument == "выучить python"


@pytest.mark.parametrize(
    "message, expected",
    [
        ("10ое декабря 2026", date(2026, 12, 10)),
        ("10 декабря 2026", date(2026, 12, 10)),
        ("10-ое декабря 2026", date(2026, 12, 10)),
        ("к 15 января", date(2027, 1, 15)),
        ("подготовиться до 3 марта 2027 года", date(2027, 3, 3)),
    ],
)
def test_parse_ru_date_recognizes_absolute_dates(message, expected):
    assert _parse_ru_date(message, date(2026, 12, 5)) == expected


@pytest.mark.parametrize(
    "message",
    [
        "подготовиться к собеседованию на младшего разработчика C++",
        "6 часов в неделю",
        "хочу изучить python за 4 недели",
    ],
)
def test_parse_ru_date_ignores_non_date_text(message):
    assert _parse_ru_date(message, date(2026, 12, 5)) is None


def test_parse_setting_accepts_russian_absolute_date():
    app = StudyApp(
        goals=None,
        library=None,
        generator=None,
        clock=lambda: datetime(2026, 12, 5, tzinfo=UTC),
    )
    goal = _goal()

    assert app._parse_setting(goal, "due_on", "10ое декабря 2026") == "2026-12-10"


def test_parse_setting_accepts_russian_duration():
    app = StudyApp(
        goals=None,
        library=None,
        generator=None,
        clock=lambda: datetime(2026, 12, 5, tzinfo=UTC),
    )
    goal = _goal()

    assert app._parse_setting(goal, "due_on", "2 недели") == "2026-12-18"
