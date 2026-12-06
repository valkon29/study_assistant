"""Study goals, prerequisite planning, and checkpoint rules."""

import re
import unicodedata
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from graphlib import CycleError, TopologicalSorter
from typing import Literal, Self
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .review_types import ReviewAttempt, ReviewState

REVIEW_MINUTES = 15


class RoadmapError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ExcludedTopic(Record):
    label: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)


class GoalRules(Record):
    source_mode: Literal["mixed", "course_only"] = "mixed"
    excluded_topics: list[ExcludedTopic] = Field(default_factory=list)

    @property
    def exclusion_terms(self) -> list[str]:
        return [
            term
            for topic in self.excluded_topics
            for term in (topic.label, *topic.aliases)
            if term.strip()
        ]


class CourseSection(Record):
    key: str = Field(min_length=1)
    title: str = Field(min_length=1)
    chunk_ids: list[UUID] = Field(default_factory=list)


class GoalSettings(Record):
    topic: str = Field(min_length=1)
    target_outcome: str = Field(min_length=1)
    starting_level: str = Field(min_length=1)
    prior_knowledge: list[str] = Field(default_factory=list)
    required_topics: list[str] = Field(default_factory=list)
    start_on: date
    due_on: date
    weekly_minutes: int = Field(gt=0, le=7 * 24 * 60)
    timezone: str
    language: str = "en"
    rules: GoalRules = Field(default_factory=GoalRules)
    follow_course_order: bool = False

    @model_validator(mode="after")
    def validate_schedule(self) -> Self:
        if self.due_on < self.start_on:
            raise ValueError("Deadline must be on or after the start date.")
        try:
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Use an IANA time zone such as Europe/Moscow.") from exc
        return self


class ConceptRef(Record):
    label: str = Field(min_length=1)
    existing_key: str | None = None


class Concept(Record):
    key: str
    label: str


class DraftLesson(Record):
    key: str = Field(min_length=1)
    title: str = Field(min_length=1)
    objectives: list[str] = Field(min_length=1)
    concepts: list[ConceptRef] = Field(min_length=1, max_length=3)
    estimated_minutes: int = Field(gt=0)
    required: bool = True
    outline_section_keys: list[str] = Field(default_factory=list)
    existing_lesson_id: UUID | None = None
    required_topic_refs: list[str] = Field(default_factory=list)


class DraftStage(Record):
    title: str = Field(min_length=1)
    objectives: list[str] = Field(default_factory=list)
    lessons: list[DraftLesson] = Field(min_length=1)


class PrerequisiteDraft(Record):
    prerequisite_key: str
    lesson_key: str


class PlanIssue(Record):
    kind: str
    message: str


class PlanDraft(Record):
    stages: list[DraftStage] = Field(default_factory=list)
    prerequisites: list[PrerequisiteDraft] = Field(default_factory=list)
    issues: list[PlanIssue] = Field(default_factory=list)


class Stage(Record):
    key: str
    title: str
    objectives: list[str]


class Lesson(Record):
    id: UUID = Field(default_factory=uuid4)
    stage_key: str
    title: str
    objectives: list[str]
    concepts: list[Concept]
    estimated_minutes: int
    required: bool
    schedule_order: int | None = None
    due_on: date | None = None
    review_due_on: date | None = None
    material_status: Literal["needs_sources", "ready"] = "needs_sources"
    outline_section_keys: list[str] = Field(default_factory=list)
    source_matches: dict[UUID, list[str]] = Field(default_factory=dict)
    removed_at: AwareDatetime | None = None


class LessonPrerequisite(Record):
    prerequisite_lesson_id: UUID
    lesson_id: UUID


class Roadmap(Record):
    id: UUID = Field(default_factory=uuid4)
    goal_revision: int
    revision: int
    stages: list[Stage]
    lessons: list[Lesson]
    prerequisites: list[LessonPrerequisite]
    status: Literal["planning", "needs_input", "ready", "failed"] = "ready"
    estimated_minutes: int = 0
    available_minutes: int = 0
    planning_issue: PlanIssue | None = None
    updated_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))


class DraftQuestion(Record):
    concept_key: str
    prompt: str = Field(min_length=1, max_length=600)
    choices: list[str] = Field(min_length=2, max_length=4)
    correct_choice_index: int = Field(ge=0)
    explanation: str = Field(min_length=1, max_length=1500)
    evidence_chunk_ids: list[UUID] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_choices(self) -> Self:
        choices = {_normalise(choice) for choice in self.choices}
        if "" in choices or len(choices) != len(self.choices):
            raise ValueError("Choices must be distinct and nonempty.")
        if self.correct_choice_index >= len(self.choices):
            raise ValueError("The answer must reference one of the choices.")
        return self


class CheckpointDraft(Record):
    questions: list[DraftQuestion] = Field(min_length=3, max_length=3)


class Choice(Record):
    id: int
    text: str


class Question(Record):
    id: UUID = Field(default_factory=uuid4)
    concept_key: str
    prompt: str
    choices: list[Choice]
    correct_choice_id: int
    explanation: str
    evidence_chunk_ids: list[UUID]


class Checkpoint(Record):
    id: UUID = Field(default_factory=uuid4)
    lesson_id: UUID
    goal_revision: int
    retry_of_attempt_id: UUID | None = None
    pass_correct_count: int = 2
    questions: list[Question]
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))
    model_id: str | None = None


class Answer(Record):
    question_id: UUID
    choice_id: int


class CheckpointAttempt(Record):
    id: UUID = Field(default_factory=uuid4)
    checkpoint_id: UUID
    request_key: str = Field(min_length=1)
    answers: list[Answer]
    correct_count: int
    passed: bool
    missed_concept_keys: list[str]
    submitted_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))


class StudyEvent(Record):
    id: UUID = Field(default_factory=uuid4)
    kind: Literal["lesson_started", "material_studied", "tutor_turn", "chat_turn"]
    lesson_id: UUID | None = None
    concept_keys: list[str] = Field(default_factory=list)
    chunk_ids: list[UUID] = Field(default_factory=list)
    message: str | None = None
    reply: str | None = None
    occurred_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))


class Goal(Record):
    id: UUID = Field(default_factory=uuid4)
    learner_id: int
    topic: str = Field(min_length=1)
    draft: dict = Field(default_factory=dict)
    settings: GoalSettings | None = None
    status: Literal["draft", "active", "completed", "archived"] = "draft"
    version: int = 0
    revision: int = 0
    syllabus_resource_id: UUID | None = None
    course_outline: list[CourseSection] = Field(default_factory=list)
    roadmap: Roadmap | None = None
    planning_issue: PlanIssue | None = None
    checkpoints: list[Checkpoint] = Field(default_factory=list)
    attempts: list[CheckpointAttempt] = Field(default_factory=list)
    events: list[StudyEvent] = Field(default_factory=list)
    review: ReviewState = Field(default_factory=ReviewState)
    review_attempts: list[ReviewAttempt] = Field(default_factory=list)


class LessonProgress(Record):
    lesson_id: UUID
    status: Literal["locked", "pending", "in_progress", "review_needed", "completed"]
    blocked_by_lesson_ids: list[UUID]
    material_status: Literal["needs_sources", "ready"]
    last_attempt_at: AwareDatetime | None = None
    best_score: int | None = None
    missed_concept_keys: list[str] = Field(default_factory=list)


class NextAction(Record):
    kind: Literal[
        "wait_for_plan",
        "adjust_goal",
        "add_sources",
        "study",
        "review",
        "take_checkpoint",
        "goal_complete",
    ]
    lesson_id: UUID | None = None
    due_on: date | None = None
    reason: str | None = None


class Progress(Record):
    goal_id: UUID
    roadmap_revision: int | None = None
    required_count: int = 0
    completed_count: int = 0
    completion_percent: int = 0
    lessons: list[LessonProgress] = Field(default_factory=list)
    next_action: NextAction
    updated_at: AwareDatetime | None = None


def _normalise(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _term_in_text(term: str, text: str) -> bool:
    term = _normalise(term)
    return bool(
        term and re.search(rf"(?<!\w){re.escape(term)}(?!\w)", _normalise(text))
    )


def excluded_text(text: str, rules: GoalRules) -> bool:
    return any(_term_in_text(term, text) for term in rules.exclusion_terms)


def _safe_key(label: str) -> str:
    key = re.sub(r"[^\w]+", "-", _normalise(label)).strip("-")
    if not key:
        raise RoadmapError(
            "invalid_concept", "Дайте описательное имя каждой теме урока."
        )
    return key


def local_day(goal: Goal) -> date:
    return (
        datetime.now(ZoneInfo(goal.settings.timezone)).date()
        if goal.settings
        else date.today()
    )


def active_lessons(goal: Goal) -> list[Lesson]:
    return (
        [lesson for lesson in goal.roadmap.lessons if lesson.removed_at is None]
        if goal.roadmap
        else []
    )


def get_lesson(goal: Goal, lesson_id: UUID) -> Lesson | None:
    return next(
        (lesson for lesson in active_lessons(goal) if lesson.id == lesson_id), None
    )


def _attempts_per_lesson(goal: Goal) -> dict[UUID, list[CheckpointAttempt]]:
    checkpoint_lessons = {
        checkpoint.id: checkpoint.lesson_id for checkpoint in goal.checkpoints
    }
    attempts = defaultdict(list)
    for attempt in goal.attempts:
        attempts[checkpoint_lessons[attempt.checkpoint_id]].append(attempt)
    return dict(attempts)


def _passed_lessons(attempts: dict[UUID, list[CheckpointAttempt]]) -> set[UUID]:
    return {
        lesson_id
        for lesson_id, records in attempts.items()
        if any(r.passed for r in records)
    }


def _unmet_prerequisites(
    roadmap: Roadmap, lesson_id: UUID, passed: set[UUID]
) -> list[UUID]:
    return [
        edge.prerequisite_lesson_id
        for edge in roadmap.prerequisites
        if edge.lesson_id == lesson_id and edge.prerequisite_lesson_id not in passed
    ]


def lesson_blockers(goal: Goal, lesson_id: UUID) -> list[UUID]:
    if goal.roadmap is None:
        return []
    passed = _passed_lessons(_attempts_per_lesson(goal))
    return (
        []
        if lesson_id in passed
        else _unmet_prerequisites(goal.roadmap, lesson_id, passed)
    )


def _concepts(draft: DraftLesson, existing: dict[str, Concept]) -> list[Concept]:
    concepts = []
    for ref in draft.concepts:
        key = ref.existing_key if ref.existing_key is not None else _safe_key(ref.label)
        known = existing.get(key)
        if ref.existing_key is not None and known is None:
            raise RoadmapError(
                "unknown_concept", f"Неизвестная ссылка на тему в {draft.title}."
            )
        if known is not None and _normalise(known.label) != _normalise(ref.label):
            raise RoadmapError(
                "invalid_concept", f"Разные имена ссылаются на тему {key}."
            )
        concept = known or Concept(key=key, label=ref.label)
        existing[key] = concept
        concepts.append(concept)
    if len({concept.key for concept in concepts}) != len(concepts):
        raise RoadmapError(
            "duplicate_concept", f"{draft.title} дважды перечисляет одну и ту же тему."
        )
    return concepts


def _sort_draft(
    lessons: dict[str, DraftLesson],
    prerequisites: list[PrerequisiteDraft],
    sections: dict[str, int],
) -> tuple[list[str], dict[str, set[str]]]:
    parents: dict[str, set[str]] = {key: set() for key in lessons}
    for edge in prerequisites:
        before, after = edge.prerequisite_key, edge.lesson_key
        if before not in lessons or after not in lessons:
            raise RoadmapError(
                "missing_prerequisite",
                "Пререквизит ссылается на урок вне плана.",
            )
        if before == after:
            raise RoadmapError(
                "self_prerequisite", f"{lessons[after].title} требует сам себя."
            )
        if before in parents[after]:
            raise RoadmapError(
                "duplicate_prerequisite",
                f"Повторяющийся пререквизит для {lessons[after].title}.",
            )
        parents[after].add(before)
    graph = TopologicalSorter(parents)
    try:
        graph.prepare()
    except CycleError as exc:
        names = " → ".join(lessons[key].title for key in exc.args[1])
        raise RoadmapError(
            "prerequisite_cycle", f"Устраните циклические пререквизиты: {names}."
        ) from exc

    order = {key: i for i, key in enumerate(lessons)}
    section_for = {}
    if sections:
        for key, lesson in lessons.items():
            try:
                slots = [sections[section] for section in lesson.outline_section_keys]
                if slots and slots == sorted(set(slots)):
                    section_for[key] = slots[0]
            except KeyError:
                pass
            if key not in section_for:
                raise RoadmapError(
                    "syllabus_conflict",
                    f"Выберите корректный раздел программы для {lesson.title}.",
                )
        for after, dependencies in parents.items():
            for before in sorted(dependencies):
                if section_for[before] > section_for[after]:
                    raise RoadmapError(
                        "syllabus_conflict",
                        f"{lessons[after].title} требует {lessons[before].title} из более позднего "
                        "раздела. Подтвердите совместимый порядок курса или пререквизит.",
                    )
    ready = list(graph.get_ready())
    ordered = []
    while ready:
        key = min(ready, key=lambda item: (section_for.get(item, 0), order[item]))
        ready.remove(key)
        ordered.append(key)
        graph.done(key)
        ready.extend(graph.get_ready())
    return ordered, parents


def _check_required_topics(
    lessons: dict[str, DraftLesson], required: set[str], settings: GoalSettings
) -> None:
    declared = {
        _normalise(topic) for topic in settings.required_topics if topic.strip()
    }
    for lesson in lessons.values():
        if any(
            _normalise(reference) not in declared
            for reference in lesson.required_topic_refs
        ):
            raise RoadmapError(
                "unknown_required_topic",
                f"{lesson.title} ссылается на неизвестную тему цели.",
            )
    missing = []
    for topic in settings.required_topics:
        if not topic.strip():
            continue
        if excluded_text(topic, settings.rules):
            raise RoadmapError(
                "excluded_topic",
                f"{topic} одновременно обязательна и исключена. Обновите цель.",
            )
        if not any(
            _normalise(topic)
            in {_normalise(reference) for reference in lessons[key].required_topic_refs}
            or any(
                _term_in_text(topic, text)
                for text in [
                    lessons[key].title,
                    *lessons[key].objectives,
                    *(ref.label for ref in lessons[key].concepts),
                ]
            )
            for key in required
        ):
            missing.append(topic)
    if missing:
        raise RoadmapError(
            "missing_required_topic",
            f"Добавьте уроки для обязательных тем: {', '.join(missing)}.",
        )


def _completed_dates(
    attempts: dict[UUID, list[CheckpointAttempt]], timezone: str
) -> dict[UUID, date]:
    zone = ZoneInfo(timezone)
    result = {}
    for lesson_id, records in attempts.items():
        for attempt in records:
            if attempt.passed:
                result[lesson_id] = attempt.submitted_at.astimezone(zone).date()
                break
    return result


def _schedule(
    settings: GoalSettings,
    lessons: list[Lesson],
    attempts: dict[UUID, list[CheckpointAttempt]],
    today: date,
) -> tuple[int, int, dict[UUID, date]]:
    """Allocate minutes in graph order and keep completed lessons out of future work."""
    from_day = max(today, settings.start_on)
    days = (settings.due_on - settings.start_on).days + 1
    elapsed = (from_day - settings.start_on).days
    completion_dates = _completed_dates(attempts, settings.timezone)
    blocks = []
    for offset in range((elapsed // 7) * 7, days, 7):
        end = min(offset + 7, days)
        remaining_days = end - max(offset, elapsed)
        if remaining_days <= 0:
            continue
        capacity = remaining_days * settings.weekly_minutes // 7
        if offset <= elapsed < end:
            used = sum(
                lesson.estimated_minutes
                for lesson in lessons
                if lesson.id in completion_dates
                and offset
                <= (completion_dates[lesson.id] - settings.start_on).days
                < end
            )
            capacity = min(
                capacity, max(0, (end - offset) * settings.weekly_minutes // 7 - used)
            )
        if capacity:
            blocks.append((settings.start_on + timedelta(days=end - 1), capacity))

    active = [
        lesson
        for lesson in lessons
        if lesson.required and lesson.id not in completion_dates
    ]
    minutes = [
        REVIEW_MINUTES if attempts.get(lesson.id) else lesson.estimated_minutes
        for lesson in active
    ]
    total, available = sum(minutes), sum(capacity for _, capacity in blocks)
    if total > available:
        raise RoadmapError(
            "schedule_conflict",
            f"Оставшийся план требует {total} минут, а у вас {available}. "
            "Сократите объём, добавьте время в неделю или перенесите дедлайн.",
        )
    due_dates = {}
    if not active:
        return total, available, due_dates
    block_iter = iter(blocks)
    due_on, capacity = next(block_iter)
    for lesson, remaining in zip(active, minutes, strict=True):
        while remaining > capacity:
            remaining -= capacity
            due_on, capacity = next(block_iter)
        capacity -= remaining
        due_dates[lesson.id] = due_on
    return total, available, due_dates


def build_roadmap(goal: Goal, draft: PlanDraft, today: date | None = None) -> Roadmap:
    settings = goal.settings
    if settings is None:
        raise RoadmapError(
            "goal_unconfirmed", "Подтвердите цель перед построением плана."
        )
    if draft.issues:
        issue = draft.issues[0]
        raise RoadmapError(issue.kind, issue.message)
    if not draft.stages:
        raise RoadmapError("empty_plan", "Добавьте хотя бы один урок для этой цели.")
    if settings.follow_course_order and not goal.course_outline:
        raise RoadmapError(
            "outline_required", "Загрузите программу или подтвердите упорядоченный план."
        )
    sections = {section.key: i for i, section in enumerate(goal.course_outline)}
    if len(sections) != len(goal.course_outline):
        raise RoadmapError(
            "syllabus_conflict", "В плане программы есть повторяющийся ключ раздела."
        )
    display_sections = sections if settings.follow_course_order else {}
    draft_lessons: dict[str, DraftLesson] = {}
    stage_keys: dict[str, str] = {}
    stages = []
    for index, stage in enumerate(draft.stages, start=1):
        stage_key = f"stage-{index}"
        stages.append(
            Stage(key=stage_key, title=stage.title, objectives=stage.objectives)
        )
        if excluded_text(" ".join((stage.title, *stage.objectives)), settings.rules):
            raise RoadmapError(
                "excluded_topic",
                f"{stage.title} содержит исключённую тему. Скорректируйте план.",
            )
        for lesson in stage.lessons:
            if lesson.key in draft_lessons:
                raise RoadmapError(
                    "duplicate_lesson", f"Повторяющийся ключ урока в плане: {lesson.key}."
                )
            if any(key not in sections for key in lesson.outline_section_keys):
                raise RoadmapError(
                    "syllabus_conflict",
                    f"{lesson.title} ссылается на неизвестный раздел программы.",
                )
            draft_lessons[lesson.key] = lesson
            stage_keys[lesson.key] = stage_key

    ordered_keys, parents = _sort_draft(
        draft_lessons, draft.prerequisites, display_sections
    )
    required = {key for key, lesson in draft_lessons.items() if lesson.required}
    if not required:
        raise RoadmapError(
            "empty_required_plan", "Добавьте уроки, соответствующие подтверждённому результату."
        )
    for key in reversed(ordered_keys):
        if key in required:
            required.update(parents[key])
    _check_required_topics(draft_lessons, required, settings)

    old_roadmap = goal.roadmap
    old_lessons = old_roadmap.lessons if old_roadmap else []
    active_by_id = {
        lesson.id: lesson for lesson in old_lessons if lesson.removed_at is None
    }
    existing_concepts = {
        concept.key: concept for lesson in old_lessons for concept in lesson.concepts
    }
    passed = _passed_lessons(_attempts_per_lesson(goal))
    lessons_by_key: dict[str, Lesson] = {}
    used_ids: set[UUID] = set()
    explicit_ids = [
        item.existing_lesson_id
        for item in draft_lessons.values()
        if item.existing_lesson_id is not None
    ]
    if len(explicit_ids) != len(set(explicit_ids)):
        raise RoadmapError(
            "unknown_lesson", "Черновик использует один и тот же урок более одного раза."
        )
    for index, key in enumerate(ordered_keys, start=1):
        item = draft_lessons[key]
        concepts = _concepts(item, existing_concepts)
        if excluded_text(
            " ".join((item.title, *item.objectives, *(c.label for c in concepts))),
            settings.rules,
        ):
            raise RoadmapError(
                "excluded_topic",
                f"{item.title} требует исключённую тему. Выберите другой путь или обновите цель.",
            )
        explicit_id = item.existing_lesson_id
        if explicit_id is not None and explicit_id not in active_by_id:
            raise RoadmapError(
                "unknown_lesson", f"{item.title} ссылается на неизвестный ID урока."
            )
        candidates = (
            [active_by_id[explicit_id]]
            if explicit_id is not None
            else [old for old in active_by_id.values() if old.id not in explicit_ids]
        )
        previous = next(
            (
                old
                for old in candidates
                if old.id not in used_ids
                and {_normalise(s) for s in old.objectives}
                == {_normalise(s) for s in item.objectives}
                and {concept.key for concept in old.concepts}
                == {concept.key for concept in concepts}
            ),
            None,
        )
        lesson = Lesson(
            stage_key=stage_keys[key],
            title=item.title,
            objectives=item.objectives,
            concepts=concepts,
            estimated_minutes=item.estimated_minutes,
            required=key in required,
            schedule_order=index,
            outline_section_keys=item.outline_section_keys,
        )
        if previous is not None:
            lesson.id = previous.id
            if previous.id in passed:
                lesson.due_on = previous.due_on
                lesson.estimated_minutes = previous.estimated_minutes
            if old_roadmap and old_roadmap.goal_revision == goal.revision:
                lesson.material_status = previous.material_status
                lesson.source_matches = previous.source_matches.copy()
        used_ids.add(lesson.id)
        lessons_by_key[key] = lesson

    now = datetime.now(UTC)
    active = list(lessons_by_key.values())
    attempts = _attempts_per_lesson(goal)
    total, available, dates = _schedule(
        settings, active, attempts, today or local_day(goal)
    )
    for lesson in active:
        if lesson.id in dates:
            lesson.due_on = dates[lesson.id]
            if attempts.get(lesson.id):
                lesson.review_due_on = dates[lesson.id]

    return Roadmap(
        id=old_roadmap.id if old_roadmap else uuid4(),
        revision=old_roadmap.revision + 1 if old_roadmap else 1,
        goal_revision=goal.revision,
        stages=stages,
        lessons=[
            *active,
            *(
                lesson.model_copy(update={"removed_at": lesson.removed_at or now})
                for lesson in old_lessons
                if lesson.id not in used_ids
            ),
        ],
        prerequisites=[
            LessonPrerequisite(
                prerequisite_lesson_id=lessons_by_key[edge.prerequisite_key].id,
                lesson_id=lessons_by_key[edge.lesson_key].id,
            )
            for edge in draft.prerequisites
            if lessons_by_key[edge.lesson_key].id not in passed
        ],
        estimated_minutes=total,
        available_minutes=available,
        updated_at=now,
    )


def require_studyable(goal: Goal, lesson_id: UUID) -> Lesson:
    if goal.status not in {"active", "completed"} or goal.settings is None:
        raise RoadmapError(
            "inactive_goal", "Подтвердите или откройте текущую цель перед началом обучения."
        )
    if goal.roadmap is None or goal.roadmap.goal_revision != goal.revision:
        raise RoadmapError(
            "plan_pending", "Дождитесь текущего плана перед изучением этого урока."
        )
    lesson = get_lesson(goal, lesson_id)
    if lesson is None:
        raise RoadmapError(
            "lesson_unavailable", "Этого урока больше нет в плане."
        )
    blocked = lesson_blockers(goal, lesson_id)
    if blocked:
        titles = {item.id: item.title for item in active_lessons(goal)}
        raise RoadmapError(
            "lesson_locked",
            f"Сначала завершите эти пререквизиты: {', '.join(titles[i] for i in blocked)}.",
        )
    if lesson.material_status == "needs_sources":
        raise RoadmapError(
            "needs_sources", f"Сначала добавьте материал для «{lesson.title}»."
        )
    return lesson


def _latest_attempt(goal: Goal, lesson_id: UUID) -> CheckpointAttempt | None:
    attempts = _attempts_per_lesson(goal).get(lesson_id, [])
    return attempts[-1] if attempts else None


def current_checkpoint(goal: Goal, lesson_id: UUID) -> Checkpoint | None:
    previous = _latest_attempt(goal, lesson_id)
    retry = previous.id if previous else None
    return next(
        (
            item
            for item in goal.checkpoints
            if item.lesson_id == lesson_id
            and item.goal_revision == goal.revision
            and item.retry_of_attempt_id == retry
        ),
        None,
    )


def publish_checkpoint(
    goal: Goal, lesson_id: UUID, draft: CheckpointDraft, *, model_id: str | None = None
) -> Checkpoint:
    lesson = require_studyable(goal, lesson_id)
    existing = current_checkpoint(goal, lesson_id)
    if existing is not None:
        return existing
    concept_keys = {concept.key for concept in lesson.concepts}
    previous = _latest_attempt(goal, lesson_id)
    required_keys = (
        set(previous.missed_concept_keys)
        if previous is not None and not previous.passed
        else concept_keys
    )
    if not required_keys.issubset({item.concept_key for item in draft.questions}):
        raise RoadmapError(
            "invalid_checkpoint",
            "Контрольная работа не покрывает обязательные темы урока.",
        )
    if goal.settings is None:
        raise RoadmapError(
            "goal_unconfirmed", "Подтвердите цель перед публикацией контрольной работы."
        )
    questions = []
    for item in draft.questions:
        if item.concept_key not in concept_keys or any(
            item.concept_key not in lesson.source_matches.get(chunk_id, [])
            for chunk_id in item.evidence_chunk_ids
        ):
            raise RoadmapError(
                "invalid_checkpoint",
                "Вопросу не хватает подтверждения для его темы урока.",
            )
        if excluded_text(
            " ".join((item.prompt, *item.choices, item.explanation)),
            goal.settings.rules,
        ):
            raise RoadmapError(
                "excluded_topic", "Вопрос контрольной работы содержит исключённую тему."
            )
        questions.append(
            Question(
                concept_key=item.concept_key,
                prompt=item.prompt,
                choices=[
                    Choice(id=index, text=text)
                    for index, text in enumerate(item.choices)
                ],
                correct_choice_id=item.correct_choice_index,
                explanation=item.explanation,
                evidence_chunk_ids=item.evidence_chunk_ids,
            )
        )
    checkpoint = Checkpoint(
        lesson_id=lesson_id,
        goal_revision=goal.revision,
        retry_of_attempt_id=previous.id if previous else None,
        questions=questions,
        model_id=model_id,
    )
    goal.checkpoints.append(checkpoint)
    return checkpoint


def submit_attempt(
    goal: Goal,
    checkpoint_id: UUID,
    answers: list[Answer],
    request_key: str,
    now: datetime | None = None,
) -> CheckpointAttempt:
    previous = next(
        (attempt for attempt in goal.attempts if attempt.request_key == request_key),
        None,
    )
    if previous is not None:
        if previous.checkpoint_id != checkpoint_id or set(
            (a.question_id, a.choice_id) for a in previous.answers
        ) != set((a.question_id, a.choice_id) for a in answers):
            raise RoadmapError(
                "request_conflict",
                "Этот ключ отправки был использован для других ответов.",
            )
        return previous
    checkpoint = next(
        (item for item in goal.checkpoints if item.id == checkpoint_id), None
    )
    if checkpoint is None or checkpoint.goal_revision != goal.revision:
        raise RoadmapError(
            "checkpoint_stale", "Откройте текущую контрольную работу перед отправкой ответов."
        )
    if current_checkpoint(goal, checkpoint.lesson_id) != checkpoint or any(
        attempt.checkpoint_id == checkpoint_id for attempt in goal.attempts
    ):
        raise RoadmapError(
            "checkpoint_stale",
            "На эту контрольную работу уже есть ответы. Откройте следующую.",
        )
    lesson = require_studyable(goal, checkpoint.lesson_id)
    selected = {answer.question_id: answer.choice_id for answer in answers}
    if len(answers) != len(checkpoint.questions) or selected.keys() != {
        q.id for q in checkpoint.questions
    }:
        raise RoadmapError(
            "incomplete_answers",
            "Выберите по одному ответу на каждый вопрос перед отправкой.",
        )
    wrong = []
    for question in checkpoint.questions:
        choice = selected[question.id]
        if choice not in {option.id for option in question.choices}:
            raise RoadmapError(
                "invalid_answer", "Ответ не входит в доступные варианты."
            )
        if choice != question.correct_choice_id:
            wrong.append(question)
    correct = len(checkpoint.questions) - len(wrong)
    when = now or datetime.now(UTC)
    attempt = CheckpointAttempt(
        checkpoint_id=checkpoint_id,
        request_key=request_key,
        answers=answers,
        correct_count=correct,
        passed=correct >= checkpoint.pass_correct_count,
        missed_concept_keys=list(
            dict.fromkeys(question.concept_key for question in wrong)
        ),
        submitted_at=when,
    )
    already_passed = any(
        earlier.passed for earlier in _attempts_per_lesson(goal).get(lesson.id, [])
    )
    goal.attempts.append(attempt)
    reschedule = (
        lesson.required
        and not already_passed
        and (
            not attempt.passed
            or lesson.review_due_on is not None
            or bool(goal.roadmap and goal.roadmap.planning_issue)
        )
    )
    if attempt.passed:
        lesson.review_due_on = None
    _update_schedule_after_assessment(goal, when, reschedule=reschedule)
    return attempt


def _update_schedule_after_assessment(
    goal: Goal, when: datetime, *, reschedule: bool
) -> None:
    if goal.roadmap is None or goal.settings is None:
        return
    roadmap = goal.roadmap
    lessons = active_lessons(goal)
    attempts = _attempts_per_lesson(goal)
    passed = _passed_lessons(attempts)
    required = {lesson.id for lesson in lessons if lesson.required}
    if required and required.issubset(passed):
        goal.status = "completed"
    roadmap.updated_at = when
    if not reschedule:
        return
    today = when.astimezone(ZoneInfo(goal.settings.timezone)).date()
    try:
        total, available, dates = _schedule(goal.settings, lessons, attempts, today)
    except RoadmapError as exc:
        roadmap.planning_issue = PlanIssue(kind=exc.code, message=exc.message)
    else:
        roadmap.planning_issue = None
        roadmap.available_minutes = available
        roadmap.estimated_minutes = total
        for lesson in lessons:
            if lesson.id in dates:
                lesson.due_on = dates[lesson.id]
                if attempts.get(lesson.id):
                    lesson.review_due_on = dates[lesson.id]
    roadmap.revision += 1


def progress(goal: Goal) -> Progress:
    roadmap = goal.roadmap
    if roadmap is None:
        issue = goal.planning_issue
        return Progress(
            goal_id=goal.id,
            next_action=NextAction(kind="adjust_goal", reason=issue.message)
            if issue
            else NextAction(kind="wait_for_plan"),
        )
    lessons = active_lessons(goal)
    attempts = _attempts_per_lesson(goal)
    passed = _passed_lessons(attempts)
    started = {event.lesson_id for event in goal.events if event.lesson_id is not None}
    lesson_states = []
    required = [lesson for lesson in lessons if lesson.required]
    completed_count = sum(lesson.id in passed for lesson in required)
    for lesson in lessons:
        records = attempts.get(lesson.id, [])
        last = records[-1] if records else None
        blockers = (
            []
            if lesson.id in passed
            else _unmet_prerequisites(roadmap, lesson.id, passed)
        )
        if lesson.id in passed:
            status = "completed"
        elif blockers:
            status = "locked"
        elif last:
            status = "review_needed"
        else:
            status = "in_progress" if lesson.id in started else "pending"
        lesson_states.append(
            LessonProgress(
                lesson_id=lesson.id,
                status=status,
                blocked_by_lesson_ids=blockers,
                material_status=lesson.material_status,
                last_attempt_at=last.submitted_at if last else None,
                best_score=max(
                    (record.correct_count for record in records), default=None
                ),
                missed_concept_keys=last.missed_concept_keys if last else [],
            )
        )
    return Progress(
        goal_id=goal.id,
        roadmap_revision=roadmap.revision,
        required_count=len(required),
        completed_count=completed_count,
        completion_percent=completed_count * 100 // len(required) if required else 0,
        lessons=lesson_states,
        next_action=_next_action(goal, required, lesson_states),
        updated_at=roadmap.updated_at,
    )


def _next_action(
    goal: Goal, required: list[Lesson], lesson_states: list[LessonProgress]
) -> NextAction:
    roadmap = goal.roadmap
    if roadmap is None or roadmap.goal_revision != goal.revision:
        if goal.planning_issue:
            return NextAction(kind="adjust_goal", reason=goal.planning_issue.message)
        return NextAction(kind="wait_for_plan")
    states = {state.lesson_id: state for state in lesson_states}
    remaining = [
        lesson for lesson in required if states[lesson.id].status != "completed"
    ]
    if not remaining:
        return NextAction(kind="goal_complete")
    if goal.settings and goal.settings.follow_course_order:
        first_section = remaining[0].outline_section_keys[0]
        remaining = [
            lesson
            for lesson in remaining
            if lesson.outline_section_keys[0] == first_section
        ]
    unlocked = [
        lesson for lesson in remaining if not states[lesson.id].blocked_by_lesson_ids
    ]
    next_lesson = next(
        (lesson for lesson in unlocked if lesson.material_status == "ready"), None
    )
    if next_lesson is None:
        if unlocked:
            return NextAction(
                kind="add_sources", lesson_id=unlocked[0].id, due_on=unlocked[0].due_on
            )
        return NextAction(
            kind="adjust_goal",
            reason="No required lesson can be started. Review the roadmap.",
        )
    state = states[next_lesson.id]
    kind = (
        "review"
        if state.status == "review_needed"
        else (
            "take_checkpoint" if current_checkpoint(goal, next_lesson.id) else "study"
        )
    )
    return NextAction(
        kind=kind,
        lesson_id=next_lesson.id,
        due_on=next_lesson.review_due_on or next_lesson.due_on,
        reason=roadmap.planning_issue.message if roadmap.planning_issue else None,
    )
