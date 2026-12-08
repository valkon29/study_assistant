from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from study_assistant.generation import (
    AppIntent,
    StudyGenerator,
    TutorIntent,
    _demo_intent,
    _matching_concepts,
    _parse_ru_date,
)
from study_assistant.library import Evidence, LibraryError, Locator, _extract
from study_assistant.mvp import StudyApp
from study_assistant.roadmap import (
    Answer,
    Checkpoint,
    CheckpointAttempt,
    Choice,
    Concept,
    Goal,
    GoalSettings,
    Lesson,
    Question,
    StudyEvent,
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


def test_demo_intent_preserves_argument_case():
    intent = _demo_intent("поставь цель выучить Python", has_goal=False)
    assert intent.kind == "start_goal"
    assert intent.argument == "выучить Python"


@pytest.mark.parametrize(
    "message, kind",
    [
        ("проверь меня", "quiz"),
        ("пройти тест по векторам", "quiz"),
        ("попробуй снова", "retry"),
        ("перепланируй план", "retry"),
        ("что ты умеешь", "help"),
        ("как пользоваться ботом", "help"),
        ("программа курса", "outline"),
        ("добавь материал https://example.com/notes", "add"),
        ("смени дедлайн на 2027-01-31", "settings"),
        ("исключи HMM", "rules"),
    ],
)
def test_demo_intent_recognizes_more_implicit_commands(message, kind):
    intent = _demo_intent(message, has_goal=True)
    assert intent.kind == kind


@pytest.mark.parametrize(
    "message",
    [
        "проверь меня",
        "попробуй снова",
        "смени дедлайн",
        "добавь материал https://example.com/x",
        "исключи HMM",
        "программа курса",
    ],
)
def test_demo_intent_ignores_all_goal_only_commands_without_a_goal(message):
    intent = _demo_intent(message, has_goal=False)
    assert intent.kind == "none"


def test_demo_intent_builds_cli_arguments():
    add = _demo_intent("добавь материал https://example.com/notes", has_goal=True)
    assert add.kind == "add"
    assert add.argument == "https://example.com/notes"
    rules = _demo_intent("исключи HMM", has_goal=True)
    assert rules.kind == "rules"
    assert rules.argument == "exclude HMM"
    settings = _demo_intent("дедлайн 2027-01-31", has_goal=True)
    assert settings.kind == "settings"
    assert settings.argument == "deadline 2027-01-31"
    course_only = _demo_intent("только курс", has_goal=True)
    assert course_only.kind == "rules"
    assert course_only.argument == "course-only"


def test_app_intent_supports_new_command_kinds():
    for kind in ("retry", "quiz", "outline", "add", "help"):
        assert AppIntent(kind=kind).kind == kind


def _evidence(
    url: str | None = None,
    page: int | None = None,
    heading: str | None = None,
    anchor: str | None = None,
) -> Evidence:
    return Evidence(
        chunk_id=uuid4(),
        resource_id=uuid4(),
        title="Vectors notes",
        text="Vectors combine magnitude and direction.",
        locator=Locator(page=page, heading=heading, anchor=anchor),
        url=url,
    )


def test_citation_lines_include_url_and_anchor():
    lines = StudyApp._citation_lines(
        [_evidence(url="https://example.com/notes", anchor="sec-2", page=3)]
    )
    assert lines == ["1. Vectors notes, с. 3 — https://example.com/notes#sec-2"]


def test_citation_lines_without_url_keep_current_format():
    lines = StudyApp._citation_lines([_evidence(page=3)])
    assert lines == ["1. Vectors notes, с. 3"]


def test_select_chat_history_keeps_dialog_turns_and_caps_window():
    events = [
        StudyEvent(kind="lesson_started"),
        StudyEvent(kind="chat_turn", message="вопрос", reply="ответ"),
        *[StudyEvent(kind="tutor_turn", message="q", reply="a") for _ in range(12)],
    ]
    selected = StudyApp._select_chat_history(events)
    assert len(selected) == 12
    assert all(event.kind in {"tutor_turn", "chat_turn"} for event in selected)
    assert selected[-1].kind == "chat_turn" or selected[-1].kind == "tutor_turn"


def test_pending_quiz_context_reports_questions_without_answer_key():
    lesson = _lesson()
    question = Question(
        concept_key="vectors",
        prompt="What is a vector?",
        choices=[Choice(id=1, text="A direction and magnitude"), Choice(id=2, text="A scalar")],
        correct_choice_id=1,
        explanation="Vectors have both magnitude and direction.",
        evidence_chunk_ids=[uuid4()],
    )
    checkpoint = Checkpoint(lesson_id=lesson.id, goal_revision=0, questions=[question])
    goal = _goal(status="active", checkpoints=[checkpoint])
    goal.draft["_quiz"] = {
        "checkpoint": str(checkpoint.id),
        "answers": [{"question_id": str(question.id), "choice_id": 2}],
    }

    context = StudyApp._pending_quiz_context(None, goal, lesson)

    assert len(context) == 1
    entry = context[0]
    assert entry["prompt"] == "What is a vector?"
    assert entry["chosen_answer"] == "A scalar"
    assert entry["pending"] is True
    assert "correct" not in entry
    assert "explanation" not in entry


def test_pending_quiz_context_empty_without_matching_quiz():
    lesson = _lesson()
    goal = _goal(status="active")
    assert StudyApp._pending_quiz_context(None, goal, lesson) == []


async def test_demo_answer_lesson_mode_builds_block_per_chunk():
    generator = StudyGenerator(model=None)
    evidence = [_evidence() for _ in range(7)]
    settings = GoalSettings(
        topic="Linear algebra",
        target_outcome="Explain vectors",
        starting_level="beginner",
        start_on=date(2026, 12, 1),
        due_on=date(2026, 12, 31),
        weekly_minutes=360,
        timezone="UTC",
    )
    intent = TutorIntent(kind="lesson_question", concept_keys=["vectors"])

    reply = await generator.answer(
        settings, intent, "Объясни тему", evidence, mode="lesson"
    )

    assert reply.kind == "answer"
    assert len(reply.blocks) == 7
    assert reply.blocks[0].chunk_ids == [evidence[0].chunk_id]
    assert reply.blocks[6].chunk_ids == [evidence[6].chunk_id]
    assert reply.covered_concept_keys == ["vectors"]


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


def test_keyword_fallback_matches_inflected_russian_concept_words():
    lesson = _lesson(
        title="Продвинутые типы данных и функции",
        concepts=[
            Concept(key="collections", label="Списки, словари, множества, генераторы коллекций"),
            Concept(key="args", label="Распаковка и аргументы функций *args и **kwargs"),
            Concept(key="oop", label="Наследование и полиморфизм"),
        ],
    )
    item = Evidence(
        chunk_id=uuid4(),
        resource_id=uuid4(),
        title="Вопросы на собеседовании",
        text="Генераторы списков и словарей создают коллекции. "
        "Функции принимают *args и **kwargs, чтобы передать любые аргументы.",
        locator=Locator(heading="Базовый Python"),
    )
    assert _matching_concepts(lesson, item) == ["collections", "args"]


def test_web_page_without_article_text_is_rejected():
    footer = b"<html><body><footer>About</footer><p>Press Copyright Contact us</p></body></html>"
    with pytest.raises(LibraryError) as error:
        _extract(footer, "web", "text/html; charset=utf-8")
    assert error.value.code == "no_text"

    article = f"<html><body><h1>Args</h1><p>{'Функция принимает *args и **kwargs. ' * 20}</p></body></html>"
    assert _extract(article.encode(), "web", "text/html; charset=utf-8")


def test_citation_lines_group_passages_of_one_source():
    page = uuid4()

    def section(heading: str, resource=page) -> Evidence:
        return Evidence(
            chunk_id=uuid4(),
            resource_id=resource,
            title="Включения в Python",
            text="Включения создают коллекции.",
            locator=Locator(heading=heading, anchor=heading.casefold()),
            url="https://example.com/posts/282",
        )

    evidence = [section("Списковые"), section("Словарные"), _evidence(page=3), section("Вложенные")]
    assert StudyApp._citation_lines(evidence) == [
        "1. Включения в Python, Списковые; Словарные; Вложенные — https://example.com/posts/282",
        "2. Vectors notes, с. 3",
    ]
    numbers = StudyApp._source_numbers(evidence)
    assert [numbers[item.chunk_id] for item in evidence] == [1, 1, 2, 1]
    text, _ = StudyApp._render_citations(
        f"Вывод [{evidence[0].chunk_id}, {evidence[1].chunk_id}]", numbers
    )
    assert text == "Вывод [1]"


def test_discovery_query_keeps_concept_within_lesson_and_goal_topic():
    settings = GoalSettings(
        topic="подготовиться к собеседованию на разработчика python",
        target_outcome="Junior",
        starting_level="базовый",
        start_on=date(2026, 12, 7),
        due_on=date(2026, 12, 22),
        weekly_minutes=360,
        timezone="Europe/Moscow",
    )
    concept = Concept(key="generators", label="Generators")
    lesson = _lesson(title="Итераторы и генераторы", concepts=[concept])
    assert StudyApp._discovery_query(settings, lesson, concept) == (
        "Generators — Итераторы и генераторы — "
        "подготовиться к собеседованию на разработчика python"
    )


async def test_discovery_skips_pages_that_fail_until_enough_are_ready():
    from types import SimpleNamespace

    from study_assistant.library import Library, SearchResult

    urls = [f"https://example.org/{index}" for index in range(6)]
    broken = {urls[0], urls[2]}
    requested = []

    class Search:
        async def search(self, query, language="en", limit=3):
            requested.append(limit)
            return [SearchResult(url=url, title=url, snippet="") for url in urls[:limit]]

    library = Library("", None, search=Search())
    ids = {url: uuid4() for url in urls}

    async def register_url(learner_id, goal_id, url, **kwargs):
        return SimpleNamespace(id=ids[url], url=url)

    async def ingest(learner_id, goal_id, resource_id):
        url = next(url for url, value in ids.items() if value == resource_id)
        return SimpleNamespace(
            id=resource_id, status="failed" if url in broken else "ready"
        )

    library.register_url = register_url
    library.ingest = ingest
    resources = await library.discover(1, uuid4(), "query", limit=2)
    assert requested == [6]
    assert [resource.id for resource in resources] == [ids[url] for url in urls[:4]]
    assert sum(resource.status == "ready" for resource in resources) == 2


def test_literal_line_breaks_become_real_outside_code():
    from study_assistant.generation import _real_line_breaks

    text = "## Iterators\\n\\n* Идея: `print('a\\nb')`\\n* Пример"
    assert _real_line_breaks(text) == "## Iterators\n\n* Идея: `print('a\\nb')`\n* Пример"


async def test_generation_waits_out_provider_demand_spikes(monkeypatch):
    from pydantic import BaseModel
    from pydantic_ai.exceptions import ModelHTTPError
    from pydantic_ai.messages import ModelResponse, ToolCallPart
    from pydantic_ai.models.function import FunctionModel
    from study_assistant import generation

    class Out(BaseModel):
        value: int

    calls = []

    def respond(messages, info):
        calls.append(1)
        if len(calls) <= 4:
            raise ModelHTTPError(503, "gemini", {"error": "high demand"})
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"value": 7})])

    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)

    monkeypatch.setattr(generation.asyncio, "sleep", sleep)
    monkeypatch.setitem(generation._INSTRUCTIONS, "probe", "Return value 7.")
    result = await StudyGenerator(FunctionModel(respond))._run("probe", {}, Out)
    assert result.value == 7
    assert pauses == [3, 6, 12, 24]


async def test_lesson_answer_with_only_an_overview_is_requested_again():
    from pydantic_ai.messages import ModelResponse, ToolCallPart
    from pydantic_ai.models.function import FunctionModel

    settings = GoalSettings(
        topic="Python",
        target_outcome="Junior",
        starting_level="базовый",
        start_on=date(2026, 12, 7),
        due_on=date(2026, 12, 22),
        weekly_minutes=360,
        timezone="Europe/Moscow",
    )
    lesson = _lesson(
        concepts=[Concept(key="classes", label="Классы"), Concept(key="dunder", label="Магические методы")]
    )
    evidence = _evidence()
    intent = TutorIntent(kind="lesson_question", lesson_id=lesson.id, concept_keys=["classes", "dunder"])
    chunk = str(evidence.chunk_id)
    replies = [
        [{"text": "Обзор ООП [", "chunk_ids": [chunk]}],
        [
            {"text": "Обзор ООП", "chunk_ids": [chunk]},
            {"text": "## Классы\n* Суть", "chunk_ids": [chunk]},
            {"text": "## Магические методы\n* Суть [", "chunk_ids": [chunk]},
        ],
    ]

    def respond(messages, info):
        blocks = replies.pop(0)
        return ModelResponse(
            parts=[
                ToolCallPart(
                    info.output_tools[0].name,
                    {"kind": "answer", "blocks": blocks, "covered_concept_keys": ["classes", "dunder"]},
                )
            ]
        )

    reply = await StudyGenerator(FunctionModel(respond)).answer(
        settings, intent, "Объясни тему", [evidence], mode="lesson", lesson=lesson
    )
    assert [block.text for block in reply.blocks] == [
        "Обзор ООП",
        "## Классы\n* Суть",
        "## Магические методы\n* Суть",
    ]
    assert replies == []


async def test_lesson_opens_with_sources_when_the_model_is_overloaded(monkeypatch):
    from types import SimpleNamespace

    from study_assistant import mvp
    from study_assistant.generation import GenerationUnavailable

    lesson = _lesson(material_status="ready")
    goal = _goal()
    evidence = _evidence(url="https://example.com/notes")
    app = StudyApp(goals=None, library=None, generator=None)

    async def lesson_evidence(goal, lesson):
        return [evidence]

    async def save(goal, change):
        return goal

    async def tutor(*args, **kwargs):
        raise GenerationUnavailable("503")

    monkeypatch.setattr(mvp, "get_lesson", lambda goal, lesson_id: lesson)
    monkeypatch.setattr(mvp, "lesson_blockers", lambda goal, lesson_id: [])
    monkeypatch.setattr(mvp, "progress", lambda goal: SimpleNamespace(lessons=[]))
    monkeypatch.setattr(app, "_valid_plan", lambda goal: True)
    monkeypatch.setattr(app, "_lesson_evidence", lesson_evidence)
    monkeypatch.setattr(app, "_save", save)
    monkeypatch.setattr(app, "_tutor", tutor)

    reply = await app._open_lesson(goal, lesson.id)

    assert "модель перегружена" in reply.text
    assert "1. Vectors notes — https://example.com/notes" in reply.text
    labels = [button.label for button in reply.buttons]
    assert labels == ["Отметить чтение изученным", "Начать контрольную", "Повторить рассказ"]


async def test_generation_switches_to_the_fallback_model_on_demand_spikes(monkeypatch):
    from pydantic import BaseModel
    from pydantic_ai.exceptions import ModelHTTPError
    from pydantic_ai.messages import ModelResponse, ToolCallPart
    from pydantic_ai.models.function import FunctionModel
    from study_assistant import generation

    class Out(BaseModel):
        value: int

    def busy(messages, info):
        raise ModelHTTPError(503, "main", {"error": "high demand"})

    def spare(messages, info):
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"value": 3})])

    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)

    monkeypatch.setattr(generation.asyncio, "sleep", sleep)
    monkeypatch.setitem(generation._INSTRUCTIONS, "probe", "Return value 3.")
    generator = StudyGenerator(FunctionModel(busy), fallback=FunctionModel(spare))
    assert (await generator._run("probe", {}, Out)).value == 3
    assert pauses == []


def test_fallback_model_is_optional(monkeypatch):
    from study_assistant.__main__ import configured_model

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("LLM_FALLBACK_MODEL", raising=False)
    assert configured_model("LLM_FALLBACK_MODEL") is None
    monkeypatch.setenv("LLM_FALLBACK_MODEL", "google:gemini-3.6-flash")
    assert configured_model("LLM_FALLBACK_MODEL").model_name == "gemini-3.6-flash"



async def test_lesson_article_has_no_source_buttons(monkeypatch):
    from types import SimpleNamespace

    from study_assistant import mvp
    from study_assistant.mvp_jobs import Button, Reply

    lesson = _lesson(material_status="ready")
    evidence = _evidence(url="https://example.com/notes")
    app = StudyApp(goals=None, library=None, generator=None)

    async def lesson_evidence(goal, lesson):
        return [evidence]

    async def save(goal, change):
        return goal

    async def tutor(*args, **kwargs):
        return Reply(
            text="Статья\n\n1. Vectors notes — https://example.com/notes",
            buttons=[Button(label="Источник: Vectors notes", action=f"r:{evidence.resource_id.hex}")],
            markdown=True,
        )

    monkeypatch.setattr(mvp, "get_lesson", lambda goal, lesson_id: lesson)
    monkeypatch.setattr(mvp, "lesson_blockers", lambda goal, lesson_id: [])
    monkeypatch.setattr(mvp, "progress", lambda goal: SimpleNamespace(lessons=[]))
    monkeypatch.setattr(app, "_valid_plan", lambda goal: True)
    monkeypatch.setattr(app, "_lesson_evidence", lesson_evidence)
    monkeypatch.setattr(app, "_save", save)
    monkeypatch.setattr(app, "_tutor", tutor)

    reply = await app._open_lesson(_goal(), lesson.id)

    assert [button.label for button in reply.buttons] == [
        "Отметить чтение изученным",
        "Начать контрольную",
    ]
    assert "https://example.com/notes" in reply.text
