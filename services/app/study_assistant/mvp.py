import re
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from .fsrs_client import ReviewScheduler
from .generation import (
    GenerationError,
    StudyGenerator,
    TutorIntent,
    _matching_concepts,
    _parse_ru_date,
)
from .library import (
    BUNDLED_COURSE_NOTES,
    BUNDLED_COURSE_SYLLABUS,
    Evidence,
    Library,
    LibraryError,
)
from .mvp_jobs import Button, Reply, StudyRequest
from .review_flow import ReviewFlow
from .roadmap import (
    Answer,
    Concept,
    CourseSection,
    Goal,
    GoalRules,
    GoalSettings,
    Lesson,
    PlanIssue,
    RoadmapError,
    StudyEvent,
    build_roadmap,
    current_checkpoint,
    excluded_text,
    get_lesson,
    lesson_blockers,
    progress,
    publish_checkpoint,
    require_studyable,
    submit_attempt,
)
from .roadmap_graph import ROADMAP_STATUS_LABELS, RoadmapGraph, RoadmapGraphLesson
from .roadmap_store import GoalStore

QUESTIONS = {
    "target_outcome": "Что вы должны уметь объяснять или делать к дедлайну?",
    "starting_level": "Что вы уже знаете по этой теме?",
    "due_on": "Когда у вас дедлайн? Укажите ГГГГ-ММ-ДД или срок, например 4 недели.",
}
DEFAULT_WEEKLY_MINUTES = 360
SETTINGS_FIELDS = frozenset(GoalSettings.model_fields)
GOAL_PROMPT = (
    "К чему вы готовитесь и сколько у вас времени? Напишите своими словами. "
    "Например, «Через две недели собеседование, хочу разобраться в SQL»."
)
HELP = (
    "• /goal <тема> — начать постановку новой цели.\n"
    "• /demo nlp — загрузить встроенный пример по NLP.\n"
    "• /demo course — загрузить встроенный пример курса.\n"
    "• /roadmap — показать карту уроков и прогресс.\n"
    "• /library — посмотреть материалы.\n"
    "• /progress — показать прогресс.\n"
    "• /review — повторить изученное.\n"
    "• /next — перейти к следующему уроку.\n"
    "• Отправьте файл или /add <ссылка>, чтобы добавить материал.\n"
    "• /settings — изменить дедлайн, часы в неделю, часовой пояс или время напоминания.\n"
    "• /rules — задать исключения тем или режим «только курс».\n"
    "• /ask <вопрос> — задать вопрос по материалам.\n"
    "Команды можно писать обычными словами: «поставь цель», «что дальше», "
    "«покажи план», «проверь меня» и т.д."
)

_ACTION_LABELS = {
    "wait_for_plan": "ожидание плана",
    "adjust_goal": "уточнение цели",
    "add_sources": "добавление источников",
    "study": "изучение",
    "review": "повторение",
    "take_checkpoint": "контрольная работа",
    "goal_complete": "цель достигнута",
}
_CITATION_ID = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_CITATION_GROUP = re.compile(r"\[([^\[\]]*)\]")


class StudyApp:
    def __init__(
        self,
        goals: GoalStore,
        library: Library,
        generator: StudyGenerator,
        *,
        review_scheduler: ReviewScheduler | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.goals = goals
        self.library = library
        self.generator = generator
        self.clock = clock
        self.reviews = ReviewFlow(goals, library, generator, review_scheduler, clock) if review_scheduler else None

    async def handle(
        self,
        learner_id: int,
        request: StudyRequest,
        request_key: str,
        *,
        document: bytes | None = None,
    ) -> Reply:
        try:
            return await self._handle(learner_id, request, request_key, document)
        except RoadmapError as error:
            return Reply(text=str(error))
        except GenerationError as error:
            return Reply(text=f"{error}\nИспользуйте /retry, чтобы попробовать снова.")
        except LibraryError as error:
            return Reply(text=str(error))
        except (ValidationError, ValueError) as error:
            if isinstance(error, ValidationError):
                field = ".".join(map(str, error.errors()[0]["loc"]))
                return Reply(
                    text=f"Проверьте значение поля {field or 'цели'}. "
                    "Используйте /settings для форматов ввода."
                )
            return Reply(text=str(error))

    async def _handle(
        self,
        learner_id: int,
        request: StudyRequest,
        request_key: str,
        document: bytes | None,
    ) -> Reply:
        if request.kind == "review_reminder":
            goal = await self.goals.get(learner_id)
            if goal and goal.id == request.goal_id and self.reviews and self.reviews.reminder_day(goal) == request.due_on:
                return await self.reviews.reminder(goal)
            return Reply(text="")
        if request.kind == "reminder":
            return await self._reminder(learner_id, request)
        if request.kind == "coverage":
            await self._prefetch(learner_id, request)
            return Reply(text="")
        text = request.text.strip()
        command, _, arg = text.partition(" ")
        if command.startswith("/"):
            command = command.split("@", 1)[0].lower()
        goal = await self.goals.get(learner_id)
        if command == "/help":
            return Reply(text=HELP)
        if command == "/start" or request.action == "welcome:example":
            return self._welcome(goal, example=request.action == "welcome:example")
        if command == "/demo":
            return await self._demo(learner_id, goal, arg, request_key)
        if command == "/goal":
            return await self._start_goal(learner_id, goal, arg, request_key)
        if goal is None:
            if text and not command.startswith("/"):
                return await self._free_text(
                    learner_id, None, text, request_key
                )
            return Reply(
                text="Используйте /goal Тема, чтобы начать, "
                "или /demo nlp, чтобы попробовать пример."
            )
        if self.reviews and goal.status in {"active", "completed"}:
            previous_review = next(
                (attempt for attempt in goal.review_attempts if attempt.request_key == request_key),
                None,
            )
            if previous_review:
                return await self.reviews.feedback(goal, previous_review)
        if request.action:
            if self.reviews and request.action.startswith(("rv:", "rve:", "rvo:", "rvd:", "rvs:", "rvn:", "rvp:")):
                return await self.reviews.action(goal, request.action, request_key, received_at=request.received_at)
            return await self._action(goal, request.action, request_key)
        if command == "/archive":
            await self._save(
                goal, lambda current: setattr(current, "status", "archived")
            )
            return Reply(text="Цель архивирована. Используйте /goal, чтобы начать заново.")
        if document is not None or request.resource_id is not None:
            return await self._upload(goal, request, document)
        if command in {"/add", "/syllabus", "/coursefile"}:
            if not arg:
                return Reply(text=f"Используйте {command}, указав после него публичную ссылку.")
            return await self._upload(
                goal, StudyRequest(text=command), None, url=arg.strip()
            )
        if command == "/settings":
            return await self._settings(goal, arg)
        if command == "/rules":
            return await self._rules(goal, arg)
        if command == "/outline":
            return await self._set_outline(goal, arg)
        if command == "/library":
            return await self._library_view(goal)
        if command == "/confirm":
            return await self._confirm(goal)
        if command == "/retry":
            return await self._retry(goal)
        if goal.status == "draft":
            if command.startswith("/"):
                return self._intake_view(goal)
            return await self._draft_text(learner_id, goal, text, request_key)
        if command == "/roadmap":
            return self._roadmap_view(goal)
        if command in {"/progress", "/status"}:
            return await self._progress_reply(goal)
        if command == "/review" and self.reviews:
            return await self.reviews.open(goal)
        if command == "/stoppractice" and self.reviews:
            return await self.reviews.leave_practice(goal)
        if command in {"/next", "/continue"}:
            return await self._next(goal)
        if command == "/quiz":
            lesson_id = self._selected_lesson(goal)
            return (
                await self._quiz(goal, lesson_id)
                if lesson_id
                else await self._next(goal)
            )
        if command == "/ask" and arg:
            return await self._tutor(goal, arg)
        if text and not command.startswith("/"):
            if self.reviews and goal.status in {"active", "completed"} and (
                (goal.review.session and goal.review.session.active and goal.review.session.queue)
                or (goal.review.practice and goal.review.practice.result is None)
            ):
                return await self.reviews.answer(goal, text, request_key, received_at=request.received_at)
            return await self._free_text(
                learner_id, None if goal.status == "archived" else goal, text, request_key
            )
        return Reply(text=HELP)

    def _welcome(self, goal: Goal | None, *, example: bool) -> Reply:
        if goal and goal.status == "draft":
            return self._intake_view(goal)
        if goal and goal.status == "active":
            return Reply(
                text=(
                    f"Ваша цель — «{goal.topic}». Продолжите занятие или напишите "
                    "«Покажи план» или «Хочу повторить карточки»."
                ),
                buttons=[Button(label="Продолжить занятие", action=f"next:{goal.id.hex}")],
            )
        if goal and goal.status == "completed":
            return Reply(
                text=f"Цель «{goal.topic}» достигнута. Напишите «Покажи прогресс», "
                "«Повторим карточки» или расскажите, к чему хотите подготовиться дальше."
            )
        if example:
            return Reply(
                text=(
                    "Пример занятия по SQL\n\n"
                    "В столбце цены записаны 100, 0 и NULL. Что вернёт COUNT(цена)?\n\n"
                    "Ответ — 2. Ноль считается, а NULL означает, что значения нет. "
                    "Если ответили «3», попробуем похожую задачу с новыми числами.\n\n"
                    + GOAL_PROMPT
                )
            )
        return Reply(
            text=(
                "Я помогу составить план, разобраться в сложных темах и повторить "
                "их перед дедлайном. Можно прислать свой конспект, задать вопрос "
                "или попросить «Проверь меня».\n\n" + GOAL_PROMPT
            ),
            buttons=[Button(label="Посмотреть пример занятия", action="welcome:example")],
        )

    async def _free_text(
        self, learner_id: int, goal: Goal | None, text: str, request_key: str
    ) -> Reply:
        mid_quiz = (
            goal is not None
            and goal.status in {"active", "completed"}
            and bool(goal.draft.get("_quiz"))
        )
        intent = None
        if not mid_quiz:
            recent = (
                self._history_turns(await self._eligible_tutor_history(goal))
                if goal is not None
                else []
            )
            try:
                intent = await self.generator.classify_intent(
                    text,
                    has_goal=goal is not None,
                    goal_status=goal.status if goal else None,
                    recent_turns=recent,
                )
            except GenerationError:
                intent = None
        if intent is not None:
            if intent.kind == "start_goal":
                return await self._start_goal(
                    learner_id, goal, intent.argument or text, request_key
                )
            if intent.kind == "help":
                return Reply(text=HELP)
            if intent.kind == "demo":
                return await self._demo(
                    learner_id, goal, intent.argument or "", request_key
                )
        if goal is None:
            # Без цели любой содержательный текст начинает постановку цели,
            # а intake уточняет тему и детали.
            topic = (intent.argument if intent is not None else None) or text
            return await self._start_goal(learner_id, None, topic, request_key)
        if intent is not None:
            if intent.kind == "next":
                return await self._next(goal)
            if intent.kind == "roadmap":
                return self._roadmap_view(goal)
            if intent.kind == "library":
                return await self._library_view(goal)
            if intent.kind == "progress":
                return await self._progress_reply(goal)
            if intent.kind == "review" and self.reviews:
                return await self.reviews.open(goal)
            if intent.kind == "settings":
                return await self._settings(goal, intent.argument or "")
            if intent.kind == "rules":
                return await self._rules(goal, intent.argument or "")
            if intent.kind == "archive":
                await self._save(
                    goal, lambda current: setattr(current, "status", "archived")
                )
                return Reply(text="Цель архивирована. Используйте /goal, чтобы начать заново.")
            if intent.kind == "confirm":
                return await self._confirm(goal)
            if intent.kind == "retry":
                return await self._retry(goal)
            if intent.kind == "quiz":
                lesson_id = self._selected_lesson(goal)
                return (
                    await self._quiz(goal, lesson_id)
                    if lesson_id
                    else await self._next(goal)
                )
            if intent.kind == "outline":
                return await self._set_outline(goal, intent.argument or "")
            if intent.kind == "add":
                return await self._implicit_add(goal, intent.argument)
            if intent.kind == "ask":
                text = intent.argument or text
        if goal.status in {"active", "completed"}:
            return await self._tutor(goal, text)
        return Reply(text=HELP)

    async def _draft_text(
        self, learner_id: int, goal: Goal, text: str, request_key: str
    ) -> Reply:
        """Route free text during intake: implicit commands or an intake answer."""
        try:
            intent = await self.generator.classify_intent(
                text, has_goal=True, goal_status=goal.status
            )
        except GenerationError:
            intent = None
        if intent is not None:
            if intent.kind == "start_goal":
                return await self._start_goal(
                    learner_id, goal, intent.argument or text, request_key
                )
            if intent.kind == "help":
                return Reply(text=HELP)
            if intent.kind == "settings":
                return await self._settings(goal, intent.argument or "")
            if intent.kind == "rules":
                return await self._rules(goal, intent.argument or "")
            if intent.kind == "outline":
                return await self._set_outline(goal, intent.argument or "")
            if intent.kind == "confirm":
                return await self._confirm(goal)
            if intent.kind == "archive":
                await self._save(
                    goal, lambda current: setattr(current, "status", "archived")
                )
                return Reply(text="Цель архивирована. Используйте /goal, чтобы начать заново.")
        return await self._answer_intake(goal, text, request_key)

    async def _retry(self, goal: Goal) -> Reply:
        return (
            await self._plan(goal)
            if not self._valid_plan(goal)
            else await self._next(goal, refresh=True)
        )

    async def _implicit_add(self, goal: Goal, url: str | None) -> Reply:
        url = (url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            return Reply(text="Используйте /add, указав после него публичную ссылку.")
        return await self._upload(goal, StudyRequest(text="/add"), None, url=url)

    async def _save(self, goal: Goal, change: Callable[[Goal], None]) -> Goal:
        def update(current: Goal) -> None:
            if current.version != goal.version:
                raise RoadmapError(
                    "stale", "Цель изменилась. Откройте /progress и попробуйте снова."
                )
            change(current)

        saved = await self.goals.mutate(goal.learner_id, goal.id, update)
        if saved is None:
            raise RoadmapError("missing_goal", "Эта цель больше недоступна.")
        return saved

    async def _start_goal(
        self, learner_id: int, current: Goal | None, message: str, key: str
    ) -> Reply:
        if current and current.status in {"draft", "active"}:
            if current.status == "draft":
                return self._intake_view(current)
            return Reply(
                text="Используйте /progress, чтобы продолжить цель, "
                "или /archive, чтобы освободить место для новой."
            )
        topic = message.strip()
        if not topic:
            return Reply(text="Используйте /goal, указав после него тему для изучения.")
        due = None
        leading, _, remaining = topic.partition(" ")
        if remaining:
            try:
                due = date.fromisoformat(leading)
            except ValueError:
                pass
            else:
                topic = remaining
        goal = await self.goals.create(learner_id, topic)
        suggested = await self._suggest(goal, message)
        if due:
            suggested["due_on"] = due.isoformat()

        def start(current: Goal) -> None:
            current.draft.update(suggested, _started_request=key)

        goal = await self._save(goal, start)
        return self._intake_view(goal)

    async def _suggest(self, goal: Goal, message: str) -> dict:
        try:
            result = await self.generator.intake(
                goal.topic,
                {k: v for k, v in goal.draft.items() if k in SETTINGS_FIELDS},
                message=message,
                local_today=self._today(goal),
            )
        except GenerationError:
            return {}
        proposed = result.proposed_fields.model_dump(mode="json", exclude_none=True)
        fields = {
            key: value for key, value in proposed.items() if key in SETTINGS_FIELDS
        }
        if "timezone" in fields:
            try:
                ZoneInfo(fields["timezone"])
            except (ValueError, KeyError):
                fields.pop("timezone")
        if fields.get("weekly_minutes", 0) > 7 * 24 * 60:
            fields.pop("weekly_minutes")
        fields["_intake_questions"] = {
            item.field: item.prompt
            for item in result.questions
            if item.field in QUESTIONS
        }
        fields["_intake_conflicts"] = [message[:250] for message in result.conflicts]
        return fields

    def _today(self, goal: Goal) -> date:
        zone = (
            goal.settings.timezone
            if goal.settings
            else goal.draft.get("timezone", "UTC")
        )
        return self.clock().astimezone(ZoneInfo(zone)).date()

    @staticmethod
    def _intake_view(goal: Goal) -> Reply:
        lines = [goal.topic, *goal.draft.get("_intake_conflicts", [])]
        for field, question in QUESTIONS.items():
            if not goal.draft.get(field):
                prompt = goal.draft.get("_intake_questions", {}).get(field, question)
                return Reply(text="\n\n".join([*lines, prompt]))
        lines = [
            f"Цель · {goal.topic}",
            *goal.draft.get("_intake_conflicts", []),
            goal.draft["target_outcome"],
            f"Дедлайн: {goal.draft['due_on']}",
            "Время на занятия: "
            f"{goal.draft.get('weekly_minutes', DEFAULT_WEEKLY_MINUTES) / 60:g} часов в неделю "
            "(можно изменить через /settings hours)",
            f"Часовой пояс: {goal.draft.get('timezone', 'UTC')}",
            "Используйте /rules для исключений тем или режима «только курс», "
            "или /settings для правок.",
        ]
        return Reply(
            text="\n".join(lines),
            buttons=[Button(label="Подтвердить цель", action=f"confirm:{goal.id.hex}")],
        )

    async def _answer_intake(self, goal: Goal, text: str, key: str) -> Reply:
        if goal.draft.get("_last_intake_request") == key:
            return self._intake_view(goal)
        text_lower = text.casefold()
        course_only = any(
            phrase in text_lower
            for phrase in (
                "only course",
                "course only",
                "use only the course",
                "only use the course",
                "never use anything outside",
                "no outside sources",
                "don't use outside",
            )
        )
        if course_only or any(
            phrase in text_lower for phrase in ("skip ", "exclude ", "don't study ")
        ):
            suggestions = await self._suggest(goal, text)
            if course_only:
                rules = GoalRules.model_validate(goal.draft.get("rules", {}))
                suggestions.setdefault("rules", rules.model_dump(mode="json"))
                suggestions["rules"]["source_mode"] = "course_only"
            if "rules" not in suggestions and text.casefold().startswith(
                ("skip ", "exclude ")
            ):
                terms = text.split(" ", 1)[1]
                return await self._rules(goal, f"exclude {terms}")
            if "rules" in suggestions:
                rules = GoalRules.model_validate(suggestions["rules"]).model_dump(
                    mode="json"
                )
                goal = await self._save(
                    goal,
                    lambda current: current.draft.update(
                        rules=rules, _last_intake_request=key
                    ),
                )
                return self._intake_view(goal)
        field = next((field for field in QUESTIONS if not goal.draft.get(field)), None)
        if field is None:
            return self._intake_view(goal)
        try:
            value = self._parse_setting(goal, field, text)
        except ValueError:
            if field != "due_on":
                raise
            suggested = await self._suggest(goal, text)
            if "due_on" not in suggested:
                raise
            value = suggested["due_on"]
        goal = await self._save(
            goal,
            lambda current: current.draft.update(
                {field: value, "_last_intake_request": key}
            ),
        )
        return self._intake_view(goal)

    def _parse_setting(self, goal: Goal, field: str, value: str):
        value = value.strip()
        if not value:
            raise ValueError("Введите значение, чтобы продолжить.")
        if field == "due_on":
            count, _, unit = value.partition(" ")
            unit_cf = unit.casefold()
            if count.isdecimal() and (
                unit_cf in {"day", "days", "week", "weeks"}
                or unit_cf.startswith(("дн", "недел"))
            ):
                days = int(count) * (
                    7 if unit_cf.startswith(("week", "недел")) else 1
                )
                if not 1 <= days <= 3650:
                    raise ValueError("Выберите срок от одного дня до десяти лет.")
                return (self._today(goal) + timedelta(days=days - 1)).isoformat()
            try:
                return date.fromisoformat(value).isoformat()
            except ValueError:
                pass
            parsed = _parse_ru_date(value, self._today(goal))
            if parsed is not None:
                return parsed.isoformat()
            raise ValueError(
                "Укажите дедлайн, например 2027-01-31 или 10 декабря 2026, "
                "либо срок, например 4 недели."
            )
        if field == "weekly_minutes":
            try:
                minutes = round(
                    float(value.removesuffix(" hours").replace(",", ".")) * 60
                )
            except (ValueError, OverflowError) as error:
                raise ValueError(
                    "Укажите время на занятия в часах в неделю, например 6."
                ) from error
            if not 1 <= minutes <= 7 * 24 * 60:
                raise ValueError(
                    "Выберите недельный бюджет от одной минуты до 168 часов."
                )
            return minutes
        if field == "timezone":
            try:
                ZoneInfo(value)
            except (KeyError, ValueError) as error:
                raise ValueError(
                    "Укажите часовой пояс, например Europe/Moscow или UTC."
                ) from error
        if field == "prior_knowledge" or field == "required_topics":
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    async def _settings(self, goal: Goal, arg: str) -> Reply:
        field, _, value = arg.partition(" ")
        field = {
            "deadline": "due_on",
            "дедлайн": "due_on",
            "hours": "weekly_minutes",
            "часы": "weekly_minutes",
            "level": "starting_level",
            "уровень": "starting_level",
            "outcome": "target_outcome",
            "результат": "target_outcome",
            "пояс": "timezone",
            "язык": "language",
            "known": "prior_knowledge",
            "topics": "required_topics",
        }.get(field, field)
        value = re.sub(r"^(?:на|до|к|to)\s+", "", value, flags=re.IGNORECASE).strip()
        if field == "review_timezone":
            timezone = self._parse_setting(goal, "timezone", value)
            await self._save(
                goal, lambda current: current.draft.update(_review_timezone=timezone)
            )
            return Reply(text=f"Часовой пояс повторений — {timezone}.")
        if field == "review_reminders":
            if value not in {"on", "off"}:
                return Reply(text="Используйте /settings review_reminders on или off.")
            await self._save(
                goal, lambda current: current.draft.update(_review_reminders=value == "on")
            )
            return Reply(text=f"Напоминания о карточках {'включены' if value == 'on' else 'выключены'}.")
        if field == "reminders":
            if value not in {"on", "off"}:
                return Reply(
                    text="Используйте /settings reminders on или /settings reminders off."
                )
            await self._save(
                goal, lambda current: current.draft.update(_reminders=value == "on")
            )
            return Reply(
                text=f"Напоминания {'включены' if value == 'on' else 'выключены'}."
            )
        if field == "reminder":
            try:
                reminder_time = datetime.strptime(value, "%H:%M").strftime("%H:%M")
            except ValueError:
                return Reply(
                    text="Используйте /settings reminder ЧЧ:ММ в местном времени вашей цели."
                )
            await self._save(
                goal, lambda current: current.draft.update(_reminder_time=reminder_time)
            )
            return Reply(
                text=f"Напоминания будут отправляться в {reminder_time} по местному времени."
            )
        if field not in QUESTIONS and field not in {
            "weekly_minutes",
            "timezone",
            "language",
            "prior_knowledge",
            "required_topics",
        }:
            return Reply(
                text=(
                    "/settings deadline ГГГГ-ММ-ДД\n/settings hours 6\n/settings timezone Europe/Moscow"
                    "\n/settings language ru\n/settings outcome Опишите результат"
                    "\n/settings level Стартовый уровень"
                    "\n/settings known Python, базовый ML\n/settings topics Attention, embeddings"
                    "\n/settings reminders on или off\n/settings review_reminders on или off\n/settings review_timezone Europe/Moscow\n/settings reminder ЧЧ:ММ"
                )
            )
        try:
            parsed = self._parse_setting(goal, field, value)
        except ValueError:
            if field != "due_on":
                raise
            suggested = await self._suggest(goal, value)
            if "due_on" not in suggested:
                raise
            parsed = suggested["due_on"]
        return await self._edit_settings(goal, {field: parsed})

    async def _edit_settings(self, goal: Goal, changes: dict) -> Reply:
        if not goal.settings:
            goal = await self._save(goal, lambda current: current.draft.update(changes))
            return self._intake_view(goal)
        if goal.status != "active":
            return Reply(text="Используйте /goal, чтобы начать новую цель.")
        settings = GoalSettings.model_validate(goal.settings.model_dump() | changes)
        goal = await self._save(
            goal, lambda current: setattr(current, "settings", settings)
        )
        return await self._plan(goal)

    async def _rules(self, goal: Goal, arg: str) -> Reply:
        current = (
            goal.settings.rules
            if goal.settings
            else GoalRules.model_validate(goal.draft.get("rules", {}))
        )
        data = current.model_dump()
        arg = arg.strip()
        if arg in {"course-only", "только курс", "course only"}:
            data["source_mode"] = "course_only"
        elif arg == "mixed":
            data["source_mode"] = "mixed"
        elif arg.startswith(("exclude ", "исключи ", "убери тему ")):
            exclusions = data["excluded_topics"]
            spec = re.sub(r"^(?:exclude|исключи|убери тему)\s+", "", arg)
            for spec in spec.split(","):
                terms = [term.strip() for term in spec.split("|") if term.strip()]
                if terms:
                    exclusions.append({"label": terms[0], "aliases": terms[1:]})
        elif arg == "clear-exclusions":
            data["excluded_topics"] = []
        else:
            names = ", ".join(item.label for item in current.excluded_topics) or "нет"
            return Reply(
                text=(
                    f"Источники: {current.source_mode}. Исключения: {names}.\n"
                    "/rules course-only или /rules mixed\n"
                    "/rules exclude HMM | HMMs, CRF | CRFs\n/rules clear-exclusions"
                )
            )
        rules = GoalRules.model_validate(data)
        return await self._edit_settings(goal, {"rules": rules.model_dump(mode="json")})

    async def _confirm(self, goal: Goal) -> Reply:
        if goal.status == "active":
            return (
                self._roadmap_view(goal)
                if self._valid_plan(goal)
                else await self._plan(goal)
            )
        if goal.status != "draft":
            return Reply(text="Используйте /goal, чтобы начать новую цель.")
        if any(not goal.draft.get(field) for field in QUESTIONS):
            return self._intake_view(goal)
        fields = {
            key: value for key, value in goal.draft.items() if key in SETTINGS_FIELDS
        }
        fields.setdefault("topic", goal.topic)
        fields.setdefault("start_on", self._today(goal))
        fields.setdefault("timezone", "UTC")
        fields.setdefault("weekly_minutes", DEFAULT_WEEKLY_MINUTES)
        settings = GoalSettings.model_validate(fields)

        def confirm(current: Goal) -> None:
            current.status = "active"
            current.settings = settings

        return await self._plan(await self._save(goal, confirm))

    async def _demo(
        self, learner_id: int, current: Goal | None, mode: str, key: str
    ) -> Reply:
        if mode not in {"nlp", "course"}:
            return Reply(text="Используйте /demo nlp или /demo course.")
        if current and current.status in {"draft", "active"}:
            if current.draft.get("_started_request") == key:
                return await self._confirm(current)
            return Reply(text="Используйте /archive перед загрузкой другой цели.")
        topic = "NLP interview" if mode == "nlp" else "Introductory Probability Course"
        goal = await self.goals.create(learner_id, topic)
        if mode == "course":
            for name, data in (
                ("Probability syllabus.md", BUNDLED_COURSE_SYLLABUS),
                ("Probability notes.md", BUNDLED_COURSE_NOTES),
            ):
                resource = await self.library.register_upload(
                    learner_id, goal.id, name, data, course_material=True
                )
                await self.library.ingest(learner_id, goal.id, resource.id)
                if name == "Probability syllabus.md":
                    goal = await self._save(
                        goal,
                        lambda current: setattr(
                            current, "syllabus_resource_id", resource.id
                        ),
                    )

        def set_demo(current: Goal) -> None:
            nlp = mode == "nlp"
            current.draft.update(
                _started_request=key,
                target_outcome=(
                    "Explain attention, embeddings, retrieval and retrieval evaluation in an interview."
                    if nlp
                    else "Explain basic probability and apply Bayes' rule using the course notes."
                ),
                starting_level="Basic Python and machine learning"
                if nlp
                else "Basic arithmetic",
                due_on=(self._today(current) + timedelta(days=27)).isoformat(),
                weekly_minutes=DEFAULT_WEEKLY_MINUTES,
                follow_course_order=not nlp,
                rules={
                    "source_mode": "mixed" if nlp else "course_only",
                    "excluded_topics": [
                        {"label": "HMM", "aliases": ["HMMs"]},
                        {"label": "CRF", "aliases": ["CRFs"]},
                    ]
                    if nlp
                    else [],
                },
            )

        return await self._confirm(await self._save(goal, set_demo))

    @staticmethod
    def _valid_plan(goal: Goal) -> bool:
        return goal.roadmap is not None and goal.roadmap.goal_revision == goal.revision

    @staticmethod
    def _discovery_query(
        settings: GoalSettings, lesson: Lesson, concept: Concept
    ) -> str:
        # A bare label such as "Generators" finds power generators; the lesson
        # title and goal topic keep web search within the subject.
        parts = dict.fromkeys(
            part.strip()
            for part in (concept.label, lesson.title, settings.topic)
            if part.strip()
        )
        return " — ".join(parts)[:300]

    @staticmethod
    def _scope(goal: Goal) -> dict:
        rules = (
            goal.settings.rules
            if goal.settings
            else GoalRules.model_validate(goal.draft.get("rules", {}))
        )
        return {
            "course_only": rules.source_mode == "course_only",
            "excluded_terms": rules.exclusion_terms,
        }

    async def _set_outline(self, goal: Goal, arg: str) -> Reply:
        titles = [item.strip() for item in arg.split("|") if item.strip()]
        if not titles:
            return Reply(
                text="Используйте /outline, указав после него названия разделов по порядку, "
                "разделённые |."
            )
        if goal.status not in {"draft", "active"}:
            return Reply(text="Используйте /goal, чтобы начать новую цель.")
        outline = [
            CourseSection(key=f"section-{i}", title=title, chunk_ids=[])
            for i, title in enumerate(titles, 1)
        ]

        def update(current: Goal) -> None:
            current.course_outline = outline
            if current.settings is None:
                current.draft["follow_course_order"] = True
            else:
                current.settings = current.settings.model_copy(
                    update={"follow_course_order": True}
                )

        goal = await self._save(goal, update)
        return await self._plan(goal) if goal.settings else self._intake_view(goal)

    async def _syllabus(self, goal: Goal) -> list[Evidence]:
        if not goal.syllabus_resource_id:
            return []
        return await self.library.syllabus_evidence(
            goal.learner_id,
            goal.id,
            goal.syllabus_resource_id,
            excluded_terms=self._scope(goal)["excluded_terms"],
        )

    @staticmethod
    def _outline_from_syllabus(evidence: list[Evidence]) -> list[CourseSection]:
        headings: dict[str, list[UUID]] = {}
        for item in evidence:
            heading = item.locator.heading
            if heading and "syllabus" not in heading.casefold():
                headings.setdefault(heading, []).append(item.chunk_id)
        return [
            CourseSection(key=f"section-{i}", title=title, chunk_ids=ids)
            for i, (title, ids) in enumerate(headings.items(), 1)
        ]

    async def _plan(self, goal: Goal) -> Reply:
        if goal.status != "active" or not goal.settings:
            return (
                self._intake_view(goal)
                if goal.status == "draft"
                else Reply(text="Нет активной цели.")
            )
        syllabus = (
            await self._syllabus(goal) if goal.settings.follow_course_order else []
        )
        if goal.settings.follow_course_order and not goal.course_outline:
            outline = self._outline_from_syllabus(syllabus)
            if not outline and syllabus:
                outline = await self.generator.infer_outline(syllabus)
            if not outline:
                return Reply(
                    text="Отправьте программу с заголовками разделов или введите их "
                    "через /outline Название | Название."
                )
            goal = await self._save(
                goal, lambda current: setattr(current, "course_outline", outline)
            )
        previous = goal.roadmap
        draft = await self.generator.plan(
            goal.settings,
            course_outline=goal.course_outline,
            syllabus_evidence=syllabus,
            retained_lessons=previous.lessons if previous else [],
            current_prerequisites=previous.prerequisites if previous else [],
        )
        try:
            roadmap = build_roadmap(goal, draft, today=self._today(goal))
        except RoadmapError as error:
            issue = PlanIssue(kind=error.code, message=error.message)
            await self._save(
                goal, lambda current: setattr(current, "planning_issue", issue)
            )
            raise

        def publish(current: Goal) -> None:
            current.roadmap = roadmap
            current.planning_issue = None
            current.draft.pop("_quiz", None)

        goal = await self._save(goal, publish)
        # Give the learner a first available lesson while the rest of the graph is visible.
        action = progress(goal).next_action
        if action.lesson_id and action.kind == "add_sources":
            goal = await self._cover(goal, action.lesson_id)
        return self._roadmap_view(goal)

    async def _upload(
        self,
        goal: Goal,
        request: StudyRequest,
        document: bytes | None,
        *,
        url: str | None = None,
    ) -> Reply:
        if goal.status not in {"draft", "active"}:
            return Reply(text="Сначала создайте цель, затем добавляйте материалы.")
        caption = request.text.casefold().strip()
        syllabus = (
            caption.split(maxsplit=1)[0] in {"syllabus", "/syllabus"}
            if caption
            else False
        )
        course = (
            syllabus
            or caption.split(maxsplit=1)[0] in {"course", "coursefile", "/coursefile"}
            if caption
            else False
        )
        if request.resource_id:
            resource = await self.library.get_resource(
                goal.learner_id, goal.id, request.resource_id
            )
            if resource is None:
                return Reply(text="Этот ресурс недоступен.")
        elif url:
            resource = await self.library.register_url(
                goal.learner_id, goal.id, url, course_material=course
            )
        else:
            resource = await self.library.register_upload(
                goal.learner_id,
                goal.id,
                request.filename or "document.txt",
                document or b"",
                course_material=course,
            )
        resource = await self.library.ingest(goal.learner_id, goal.id, resource.id)
        if resource.status != "ready":
            return Reply(
                text=(
                    f"Не удалось прочитать {resource.title} "
                    f"({resource.error_code or resource.status}). "
                    "Отправьте текстовую версию или откройте /library, чтобы повторить."
                )
            )
        if syllabus:

            def link(current: Goal) -> None:
                current.syllabus_resource_id = resource.id
                current.course_outline = []
                if current.settings:
                    current.settings = current.settings.model_copy(
                        update={"follow_course_order": True}
                    )
                else:
                    current.draft["follow_course_order"] = True

            goal = await self._save(goal, link)
        if goal.status == "active":
            if not self._valid_plan(goal):
                plan_reply = await self._plan(goal)
                plan_reply.text = f"Добавлено: {resource.title}.\n\n{plan_reply.text}"
                return plan_reply
            for lesson in list(goal.roadmap.lessons):
                if lesson.removed_at is None and (
                    lesson.material_status == "needs_sources"
                    or (course and not syllabus)
                ):
                    goal = await self._cover(goal, lesson.id, discover=False)
        return Reply(
            text=f"Добавлено: {resource.title}. Используйте /library, чтобы посмотреть, "
            "или /next, чтобы продолжить."
        )

    async def _prefetch(self, learner_id: int, request: StudyRequest) -> None:
        if request.goal_id is None or request.lesson_id is None:
            return
        goal = await self.goals.get(learner_id, request.goal_id)
        if (
            goal is None
            or goal.status != "active"
            or not self._valid_plan(goal)
            or goal.roadmap.revision != request.roadmap_revision
        ):
            return
        lesson = get_lesson(goal, request.lesson_id)
        if lesson and lesson.material_status == "needs_sources":
            await self._cover(goal, lesson.id)

    async def _cover(
        self, goal: Goal, lesson_id: UUID, *, discover: bool = True
    ) -> Goal:
        lesson = get_lesson(goal, lesson_id)
        if not lesson or not goal.settings or not self._valid_plan(goal):
            return goal
        scope = self._scope(goal)

        async def candidates() -> list[Evidence]:
            found: dict[UUID, Evidence] = {}
            for query in [
                lesson.title,
                *(concept.label for concept in lesson.concepts),
            ]:
                for item in await self.library.retrieve(
                    goal.learner_id, goal.id, query, limit=6, **scope
                ):
                    if item.resource_id != goal.syllabus_resource_id:
                        found[item.chunk_id] = item
            return list(found.values())[:24]

        async def select(evidence: list[Evidence]) -> dict[UUID, list[str]]:
            if not evidence:
                return {}
            try:
                selection = await self.generator.select_evidence(
                    lesson, evidence, settings=goal.settings
                )
            except GenerationError:
                # Keep the lesson usable while the model is unavailable:
                # match concepts by keywords the way the demo mode does.
                return {
                    item.chunk_id: keys
                    for item in evidence
                    if (keys := _matching_concepts(lesson, item))
                }
            allowed = {item.chunk_id for item in evidence}
            return {
                match.chunk_id: match.concept_keys
                for match in selection.matches
                if match.chunk_id in allowed
            }

        matches = await select(await candidates())
        covered = {key for keys in matches.values() for key in keys}
        needed = {concept.key for concept in lesson.concepts}
        if discover and not scope["course_only"] and not needed <= covered:
            for concept in lesson.concepts:
                if concept.key not in covered:
                    await self.library.discover(
                        goal.learner_id,
                        goal.id,
                        self._discovery_query(goal.settings, lesson, concept),
                        language=goal.settings.language,
                        limit=2,
                    )
            matches = await select(await candidates())
            covered = {key for keys in matches.values() for key in keys}
        material_status = "ready" if needed and needed <= covered else "needs_sources"

        def link(current: Goal) -> None:
            saved_lesson = get_lesson(current, lesson_id)
            saved_lesson.source_matches = matches
            saved_lesson.material_status = material_status

        return await self._save(goal, link)

    async def _library_view(self, goal: Goal) -> Reply:
        rows = await self.library.list_resources(goal.learner_id, goal.id)
        if not rows:
            return Reply(
                text="Ваша библиотека пуста. Отправьте PDF или /add, указав ссылку."
            )
        lines = ["Библиотека"]
        buttons = []
        for resource in rows[:20]:
            membership = (
                " · курс"
                if resource.course_material
                else (" · дополнение" if resource.origin == "discovered" else "")
            )
            status = f" · {resource.error_code}" if resource.error_code else ""
            lines.append(f"• {resource.title} ({resource.status}{membership}{status})")
            if resource.status == "ready":
                buttons.append(
                    Button(label=resource.title[:55], action=f"r:{resource.id.hex}")
                )
            elif resource.status == "failed" and resource.retryable:
                buttons.append(
                    Button(
                        label=f"Повторить {resource.title[:42]}",
                        action=f"rr:{resource.id.hex}",
                    )
                )
        return Reply(text="\n".join(lines), buttons=buttons)

    @staticmethod
    def _selected_lesson(goal: Goal) -> UUID | None:
        lesson = goal.draft.get("_selected_lesson")
        return UUID(lesson) if lesson else None

    @staticmethod
    def _roadmap_view(goal: Goal) -> Reply:
        roadmap = goal.roadmap
        if roadmap is None:
            return Reply(
                text="Ваш план готовится. Используйте /retry, если планирование не удалось."
            )
        progress_by_lesson = {item.lesson_id: item for item in progress(goal).lessons}
        all_lessons = {
            lesson.id: lesson
            for lesson in roadmap.lessons
            if lesson.removed_at is None
        }
        lessons = sorted(
            all_lessons.values(),
            key=lambda lesson: (
                lesson.schedule_order is None,
                lesson.schedule_order or 0,
            ),
        )
        state = (
            " (план обновляется)"
            if roadmap.goal_revision != goal.revision
            else ""
        )
        graph_lessons = {}
        for lesson in lessons:
            item = progress_by_lesson[lesson.id]
            status = item.status
            if status == "pending" and item.material_status == "needs_sources":
                status = "needs_sources"
            graph_lessons[lesson.id] = RoadmapGraphLesson(
                id=lesson.id, title=lesson.title, status=status
            )

        heading = f"План · {goal.topic}{state}"
        lines = [heading]
        buttons = []
        for lesson in lessons[:25]:
            blockers = [
                all_lessons[key].title
                for key in progress_by_lesson[lesson.id].blocked_by_lesson_ids
                if key in all_lessons
            ]
            status = ROADMAP_STATUS_LABELS[graph_lessons[lesson.id].status]
            due = f" · дедлайн {lesson.due_on}" if lesson.due_on else ""
            lines.append(f"• {lesson.title} · {status}{due}")
            if blockers:
                lines.append("  Требуется: " + ", ".join(blockers))
            buttons.append(Button(label=lesson.title[:55], action=f"l:{lesson.id.hex}"))
        if len(lessons) > 25:
            lines.append(
                f"Показано 25 из {len(lessons)} уроков. Используйте /next, "
                "чтобы следовать полному расписанию."
            )
        graph = (
            RoadmapGraph(
                heading=heading,
                lessons=list(graph_lessons.values()),
                prerequisites=[
                    edge
                    for edge in roadmap.prerequisites
                    if edge.prerequisite_lesson_id in graph_lessons
                    and edge.lesson_id in graph_lessons
                ],
            )
            if graph_lessons
            else None
        )
        return Reply(text="\n".join(lines), buttons=buttons, roadmap_graph=graph)

    async def _progress_reply(self, goal: Goal) -> Reply:
        reply = self._progress_view(goal)
        if self.reviews and goal.status in {"active", "completed"}:
            review_status = await self.reviews.status(goal)
            reply.text += "\n\n" + review_status.text
            reply.buttons.extend(review_status.buttons)
        return reply

    def _progress_view(self, goal: Goal) -> Reply:
        data = progress(goal)
        action = data.next_action
        lesson = get_lesson(goal, action.lesson_id) if action.lesson_id else None
        next_step = (
            f"{_ACTION_LABELS.get(action.kind, action.kind)} {lesson.title}"
            if lesson
            else _ACTION_LABELS.get(action.kind, action.kind)
        )
        return Reply(
            text=(
                f"Прогресс · {goal.topic}\n"
                f"Пройдено {data.completed_count}/{data.required_count} обязательных уроков.\n"
                f"Далее: {next_step}.\n"
                "Используйте /roadmap для статусов уроков или /next, чтобы продолжить."
            )
        )

    async def _next(self, goal: Goal, *, refresh: bool = False) -> Reply:
        if goal.status == "completed":
            return self._progress_view(goal)
        if not self._valid_plan(goal):
            return Reply(
                text="Для текущей цели нужен корректный план. Используйте /retry или /settings."
            )
        action = progress(goal).next_action
        if action.lesson_id is None:
            return self._progress_view(goal)
        if action.kind == "take_checkpoint" and not refresh:
            return await self._quiz(goal, action.lesson_id)
        return await self._open_lesson(goal, action.lesson_id, refresh=refresh)

    async def _open_lesson(
        self, goal: Goal, lesson_id: UUID, *, refresh: bool = False
    ) -> Reply:
        lesson = get_lesson(goal, lesson_id)
        if lesson is None or not self._valid_plan(goal):
            return Reply(text="Этот урок больше недоступен. Откройте /roadmap.")
        blockers = lesson_blockers(goal, lesson_id)
        item = next(
            (row for row in progress(goal).lessons if row.lesson_id == lesson_id), None
        )
        if blockers and (item is None or item.status != "completed"):
            names = [get_lesson(goal, key).title for key in blockers]
            return Reply(
                text=f"{lesson.title}\nСначала пройдите эти пререквизиты: {', '.join(names)}."
            )
        if refresh or lesson.material_status == "needs_sources":
            goal = await self._cover(goal, lesson_id)
            lesson = get_lesson(goal, lesson_id)
        if lesson.material_status != "ready":
            suggestion = (
                "Добавьте материал курса для этого урока."
                if self._scope(goal)["course_only"]
                else "Добавьте материал или повторите поиск источников."
            )
            return Reply(
                text=f"{lesson.title}: нужны источники. {suggestion}",
                buttons=[]
                if self._scope(goal)["course_only"]
                else [Button(label="Повторить поиск", action=f"s:{lesson_id.hex}")],
            )
        citations = await self._lesson_evidence(goal, lesson)
        if not citations:
            return Reply(
                text="Источники урока нужно обновить с учётом ваших текущих правил. "
                "Используйте /retry."
            )

        def start(current: Goal) -> None:
            current.draft["_selected_lesson"] = str(lesson_id)
            if not any(
                event.lesson_id == lesson_id and event.kind == "lesson_started"
                for event in current.events
            ):
                current.events.append(
                    StudyEvent(
                        kind="lesson_started",
                        lesson_id=lesson_id,
                        occurred_at=self.clock(),
                    )
                )

        goal = await self._save(goal, start)
        try:
            explanation = await self._tutor(
                goal,
                f"Объясни тему «{lesson.title}».",
                lesson=lesson,
                evidence=citations[:16],
                mode="lesson",
            )
        except GenerationError:
            # Keep the lesson open while the model is overloaded: the learner
            # can read the sources and take the checkpoint, then ask again.
            explanation = Reply(
                text="Рассказ по теме сейчас не получилось подготовить: модель перегружена. "
                "Изучите материалы урока или откройте урок ещё раз чуть позже.\n\n"
                + "\n".join(self._citation_lines(citations[:16])),
                buttons=[Button(label="Повторить рассказ", action=f"l:{lesson_id.hex}")],
                markdown=True,
            )
        # Markdown structure renders as a real article in rich messages:
        # a heading, an objective list, then the narrative.
        header = "\n".join(
            [
                f"# {lesson.title}",
                *(f"- {objective}" for objective in lesson.objectives),
                "",
            ]
        )
        # The source list in the text already links every source; buttons for
        # each source only crowd the lesson.
        buttons = [
            Button(label="Отметить чтение изученным", action=f"m:{lesson_id.hex}"),
            Button(label="Начать контрольную", action=f"q:{lesson_id.hex}"),
        ] + [
            button
            for button in explanation.buttons
            if not button.action.startswith("r:")
        ]
        return Reply(
            text=header + "\n" + explanation.text,
            buttons=buttons,
            goal_id=explanation.goal_id,
            activity=explanation.activity,
            markdown=explanation.markdown,
        )

    async def _action(self, goal: Goal, action: str, key: str) -> Reply:
        kind, _, raw_id = action.partition(":")
        if kind == "confirm":
            if raw_id and raw_id != goal.id.hex:
                return Reply(text="Это подтверждение относится к прежней цели.")
            return await self._confirm(goal)
        if kind == "next":
            if raw_id and raw_id != goal.id.hex:
                return Reply(text="Эта кнопка относится к прежней цели. Используйте /next.")
            return await self._next(goal)
        record_id, _, choice = raw_id.partition(":")
        try:
            entity_id = UUID(record_id)
        except ValueError:
            return Reply(text="Эта кнопка устарела. Откройте /roadmap или /library.")
        if kind == "l":
            return await self._open_lesson(goal, entity_id)
        if kind == "s":
            return await self._open_lesson(goal, entity_id, refresh=True)
        if kind == "r":
            resource = await self.library.get_resource(
                goal.learner_id, goal.id, entity_id
            )
            if resource is None or resource.status != "ready":
                return Reply(text="Этот источник недоступен.")
            if resource.canonical_url and not resource.object_key:
                return Reply(text=f"{resource.title}\n{resource.canonical_url}")
            return Reply(
                text=resource.title, file_resource_id=entity_id, goal_id=goal.id
            )
        if kind == "rr":
            return await self._upload(goal, StudyRequest(resource_id=entity_id), None)
        if kind == "q":
            return await self._quiz(goal, entity_id)
        if kind == "a":
            return await self._choose(goal, entity_id, choice, key)
        if kind == "e":
            lesson = require_studyable(goal, entity_id)
            return await self._tutor(goal, f"Explain {lesson.title}.", lesson=lesson)
        if kind == "m":
            lesson = require_studyable(goal, entity_id)
            evidence = await self._lesson_evidence(goal, lesson)
            if not evidence:
                return Reply(
                    text="Это чтение недоступно. Используйте /next, чтобы обновить источники."
                )
            event = StudyEvent(
                kind="material_studied",
                lesson_id=entity_id,
                concept_keys=[concept.key for concept in lesson.concepts],
                chunk_ids=[item.chunk_id for item in evidence],
                occurred_at=self.clock(),
            )
            await self._record_event(goal, key, event)
            return Reply(
                text=f"Чтение по теме «{lesson.title}» отмечено.",
                buttons=[
                    *([Button(label="Закрепить за 3 минуты", action=f"rve:{entity_id.hex}")] if self.reviews else []),
                    Button(label="Пройти контрольную", action=f"q:{entity_id.hex}"),
                ],
            )
        if kind == "recall":
            lesson = get_lesson(goal, entity_id)
            if lesson:
                return await self._tutor(
                    goal, f"Explain {lesson.title} again.", lesson=lesson
                )
        return Reply(text="Эта кнопка устарела. Откройте /roadmap.")

    async def _lesson_evidence(self, goal: Goal, lesson: Lesson) -> list[Evidence]:
        return await self.library.evidence_by_ids(
            goal.learner_id, goal.id, list(lesson.source_matches), **self._scope(goal)
        )

    @staticmethod
    def _source_numbers(evidence: list[Evidence]) -> dict[UUID, int]:
        """Number sources, not chunks: passages of one page share a number."""
        by_resource: dict[UUID, int] = {}
        return {
            item.chunk_id: by_resource.setdefault(item.resource_id, len(by_resource) + 1)
            for item in evidence
        }

    @staticmethod
    def _citation_lines(evidence: list[Evidence]) -> list[str]:
        groups: dict[UUID, list[Evidence]] = {}
        for item in evidence:
            groups.setdefault(item.resource_id, []).append(item)
        lines = []
        for index, items in enumerate(groups.values(), 1):
            first = items[0]
            pages = list(dict.fromkeys(i.locator.page for i in items if i.locator.page))
            headings = list(
                dict.fromkeys(
                    i.locator.heading
                    for i in items
                    if i.locator.heading and not i.locator.page
                )
            )
            places = ([f"с. {', '.join(map(str, pages))}"] if pages else []) + headings
            line = f"{index}. {first.title}" + (f", {'; '.join(places)}" if places else "")
            url = first.url
            anchors = {i.locator.anchor for i in items}
            if url and first.locator.anchor and len(anchors) == 1:
                url = f"{url}#{first.locator.anchor}"
            if url:
                line = f"{line} — {url}"
            lines.append(line)
        return lines

    @staticmethod
    def _render_citations(
        text: str, citations: dict[UUID, int]
    ) -> tuple[str, set[UUID]]:
        """Rewrite inline [chunk-id, ...] markers to numbered [n, ...] citations.

        The model is asked to cite chunk IDs and sometimes writes them inline in
        the answer text; the source list and buttons use numbered references, so
        those markers are rewritten to match. Returns the rewritten text and the
        set of chunk IDs already cited inline (so they are not repeated).
        """
        cited: set[UUID] = set()

        def rewrite(match: re.Match[str]) -> str:
            ids = [UUID(token) for token in _CITATION_ID.findall(match.group(1))]
            numbers = list(dict.fromkeys(citations[key] for key in ids if key in citations))
            cited.update(key for key in ids if key in citations)
            return (
                f"[{', '.join(str(number) for number in numbers)}]"
                if numbers
                else match.group(0)
            )

        return _CITATION_GROUP.sub(rewrite, text), cited

    @staticmethod
    def _source_buttons(evidence: list[Evidence]) -> list[Button]:
        seen = set()
        buttons = []
        for item in evidence:
            if item.resource_id in seen:
                continue
            seen.add(item.resource_id)
            buttons.append(
                Button(
                    label=f"Источник: {item.title[:45]}",
                    action=f"r:{item.resource_id.hex}",
                )
            )
        return buttons[:8]

    async def _quiz(self, goal: Goal, lesson_id: UUID) -> Reply:
        lesson = require_studyable(goal, lesson_id)
        checkpoint = current_checkpoint(goal, lesson_id)
        if checkpoint is None:
            evidence = await self._lesson_evidence(goal, lesson)
            if not evidence:
                return Reply(
                    text="Добавьте подходящие источники урока перед созданием контрольной работы."
                )
            matching = [
                attempt
                for attempt in goal.attempts
                if any(
                    quiz.id == attempt.checkpoint_id and quiz.lesson_id == lesson_id
                    for quiz in goal.checkpoints
                )
            ]
            previous_sets = [
                item for item in goal.checkpoints if item.lesson_id == lesson_id
            ]
            draft = await self.generator.checkpoint(
                lesson,
                evidence,
                settings=goal.settings,
                missed_concept_keys=matching[-1].missed_concept_keys
                if matching
                else [],
                retry_number=len(matching),
                previous_questions=[
                    question.prompt for question in previous_sets[-1].questions
                ]
                if previous_sets
                else [],
            )
            goal = await self._save(
                goal, lambda current: publish_checkpoint(current, lesson_id, draft)
            )
            checkpoint = current_checkpoint(goal, lesson_id)
        if checkpoint is None:
            return Reply(text="Используйте /progress, чтобы посмотреть пройденную контрольную работу.")
        pending = goal.draft.get("_quiz", {})
        if pending.get("checkpoint") != str(checkpoint.id):
            pending = {"checkpoint": str(checkpoint.id), "answers": []}
            goal = await self._save(
                goal,
                lambda current: current.draft.update(
                    _quiz=pending, _selected_lesson=str(lesson_id)
                ),
            )
        return self._question(checkpoint, len(pending["answers"]))

    @staticmethod
    def _question(checkpoint, index: int) -> Reply:
        question = checkpoint.questions[index]
        options = "\n".join(
            f"{chr(ord('A') + i)}. {choice.text}"
            for i, choice in enumerate(question.choices)
        )
        return Reply(
            text=(
                f"Вопрос {index + 1} из {len(checkpoint.questions)}\n"
                f"{question.prompt}\n\n{options}"
            ),
            buttons=[
                Button(
                    label=chr(ord("A") + i),
                    action=f"a:{checkpoint.id.hex}:{index}:{choice.id}",
                )
                for i, choice in enumerate(question.choices)
            ],
        )

    async def _choose(
        self, goal: Goal, checkpoint_id: UUID, choice: str, key: str
    ) -> Reply:
        existing = next(
            (item for item in goal.attempts if item.request_key == key), None
        )
        if existing:
            return await self._feedback(goal, existing)
        pending = goal.draft.get("_quiz", {})
        checkpoint = next(
            (item for item in goal.checkpoints if item.id == checkpoint_id), None
        )
        if pending.get("checkpoint") != str(checkpoint_id) or checkpoint is None:
            return Reply(text="Используйте /next, чтобы открыть текущую контрольную работу.")
        require_studyable(goal, checkpoint.lesson_id)
        index, _, selected = choice.partition(":")
        answers = pending["answers"].copy()
        if (
            not index.isdecimal()
            or int(index) != len(answers)
            or not selected.isdecimal()
        ):
            return self._question(checkpoint, len(answers))
        question = checkpoint.questions[len(answers)]
        if int(selected) not in {option.id for option in question.choices}:
            return self._question(checkpoint, len(answers))
        answers.append({"question_id": str(question.id), "choice_id": int(selected)})
        if len(answers) < len(checkpoint.questions):
            await self._save(
                goal, lambda current: current.draft["_quiz"].update(answers=answers)
            )
            return self._question(checkpoint, len(answers))

        def score(current: Goal) -> None:
            submit_attempt(
                current,
                checkpoint_id,
                [Answer.model_validate(item) for item in answers],
                key,
                now=self.clock(),
            )
            current.draft.pop("_quiz", None)

        goal = await self._save(goal, score)
        return await self._feedback(
            goal, next(item for item in goal.attempts if item.request_key == key)
        )

    async def _feedback(self, goal: Goal, attempt) -> Reply:
        checkpoint = next(
            item for item in goal.checkpoints if item.id == attempt.checkpoint_id
        )
        evidence = await self.library.evidence_by_ids(
            goal.learner_id,
            goal.id,
            list(
                dict.fromkeys(
                    key
                    for question in checkpoint.questions
                    for key in question.evidence_chunk_ids
                )
            ),
            **self._scope(goal),
        )
        citations = self._source_numbers(evidence)
        lines = [
            f"{'Пройдено' if attempt.passed else 'Нужно повторить'} · "
            f"{attempt.correct_count}/{len(checkpoint.questions)}"
        ]
        submitted = {answer.question_id: answer.choice_id for answer in attempt.answers}
        for index, question in enumerate(checkpoint.questions, 1):
            outcome = (
                "Верно"
                if submitted.get(question.id) == question.correct_choice_id
                else "Неверно"
            )
            links = " ".join(
                f"[{number}]"
                for number in dict.fromkeys(
                    citations[key]
                    for key in question.evidence_chunk_ids
                    if key in citations
                )
            )
            lines.append(f"{index}. {outcome}. {question.explanation} {links}".rstrip())
        lines.extend(["", *self._citation_lines(evidence)])
        buttons = [Button(label="Продолжить", action=f"next:{goal.id.hex}")]
        if attempt.passed and self.reviews:
            buttons.append(Button(label="Закрепить за 3 минуты", action=f"rve:{checkpoint.lesson_id.hex}"))
        if not attempt.passed:
            buttons.append(
                Button(label="Повторить контрольную", action=f"q:{checkpoint.lesson_id.hex}")
            )
        if goal.status == "completed":
            lines.append("Все обязательные уроки пройдены.")
        else:
            recommended = progress(goal).next_action.lesson_id
            next_lesson = get_lesson(goal, recommended) if recommended else None
            if next_lesson:
                lines.append(f"Далее: {next_lesson.title}.")
        text = "\n".join(lines)
        event = StudyEvent(
            kind="chat_turn",
            lesson_id=checkpoint.lesson_id,
            message=(
                "Контрольная: "
                + " / ".join(
                    question.prompt for question in checkpoint.questions
                )[:400]
            ),
            reply=text[:1500],
            occurred_at=self.clock(),
        )
        return Reply(
            text=text,
            buttons=buttons + self._source_buttons(evidence),
            goal_id=goal.id,
            activity=event.model_dump(mode="json"),
        )

    async def _tutor(
        self,
        goal: Goal,
        message: str,
        *,
        lesson: Lesson | None = None,
        evidence: list[Evidence] | None = None,
        mode: Literal["question", "lesson"] = "question",
    ) -> Reply:
        if not goal.settings or goal.status not in {"active", "completed"}:
            return Reply(text="Сначала подтвердите учебную цель.")
        selected_id = self._selected_lesson(goal)
        lesson = lesson or (get_lesson(goal, selected_id) if selected_id else None)
        yesterday = self._today(goal) - timedelta(days=1)
        events = self._recall_events(goal)
        recent = self._history_turns(await self._eligible_tutor_history(goal))
        checkpoint_context = [
            *self._last_attempt_context(goal, lesson),
            *self._pending_quiz_context(goal, lesson),
        ]
        recalled = [event for event in events if event["studied_on"] == yesterday]
        if not recalled and "yesterday" in message.casefold() and events:
            topic = events[-1]
            return Reply(
                text=f"Вчера не записано занятий. Ваша последняя тема — {topic['label']} "
                f"({topic['studied_on']}).",
                buttons=[
                    Button(
                        label="Повторить эту тему",
                        action=f"recall:{topic['lesson_id'].hex}",
                    )
                ],
            )
        if mode == "lesson" and lesson is not None:
            # Opening a lesson already says what to explain; skip the model call
            # that would only classify the request.
            intent = TutorIntent(
                kind="lesson_question",
                lesson_id=lesson.id,
                concept_keys=[concept.key for concept in lesson.concepts],
            )
        else:
            intent = await self.generator.tutor_intent(
                goal.settings,
                message,
                selected_lesson=lesson,
                lessons=[item for item in goal.roadmap.lessons if item.removed_at is None]
                if goal.roadmap
                else [],
                yesterday_topics=recalled,
                latest_topic=events[-1] if events else None,
                recent_turns=recent,
                checkpoint_context=checkpoint_context,
                local_today=self._today(goal),
            )
        if intent.kind in {"clarify", "out_of_scope"}:
            choices = []
            if recalled and intent.kind == "clarify":
                for topic in recalled[:6]:
                    choices.append(
                        Button(
                            label=topic["label"][:50],
                            action=f"recall:{topic['lesson_id'].hex}",
                        )
                    )
            return Reply(
                text=intent.clarification or "Какую тему вы хотите изучить?",
                buttons=choices,
            )
        target = get_lesson(goal, intent.lesson_id) if intent.lesson_id else lesson
        if target and intent.kind != "recall":
            blockers = lesson_blockers(goal, target.id)
            if blockers and not any(
                item.lesson_id == target.id and item.status == "completed"
                for item in progress(goal).lessons
            ):
                return Reply(
                    text=f"Начните с: {', '.join(get_lesson(goal, key).title for key in blockers)}."
                )
        preferred = []
        if intent.kind == "recall":
            preferred.extend(
                key
                for item in recalled
                if intent.lesson_id is None or item["lesson_id"] == intent.lesson_id
                for key in item["chunk_ids"]
            )
        if target:
            preferred.extend(target.source_matches)
        preferred.extend(
            key for item in checkpoint_context for key in item["evidence_chunk_ids"]
        )
        if evidence is None:
            evidence = await self.library.retrieve(
                goal.learner_id,
                goal.id,
                intent.retrieval_query or (target.title if target else message),
                limit=8,
                preferred_chunk_ids=list(dict.fromkeys(preferred)),
                **self._scope(goal),
            )
            if not evidence and checkpoint_context:
                # Questions about a checkpoint often mention no source terms;
                # fall back to the chunks behind its questions.
                context_ids = list(
                    dict.fromkeys(
                        key
                        for item in checkpoint_context
                        for key in item["evidence_chunk_ids"]
                    )
                )
                if context_ids:
                    evidence = await self.library.evidence_by_ids(
                        goal.learner_id, goal.id, context_ids, **self._scope(goal)
                    )
        evidence = [
            item for item in evidence if item.resource_id != goal.syllabus_resource_id
        ]
        if not evidence:
            return Reply(
                text="Для этого вопроса нужны подходящие источники. Отправьте файл или используйте /library."
            )
        answer = await self.generator.answer(
            goal.settings,
            intent,
            message,
            evidence,
            recent_turns=recent,
            checkpoint_context=checkpoint_context,
            mode=mode,
            lesson=target if mode == "lesson" else None,
        )
        if answer.kind != "answer" or not answer.blocks:
            return Reply(
                text=answer.follow_up
                or "Добавьте источник по этой теме и попробуйте снова."
            )
        used_ids = list(
            dict.fromkeys(key for block in answer.blocks for key in block.chunk_ids)
        )
        lookup = {item.chunk_id: item for item in evidence}
        used = [lookup[key] for key in used_ids if key in lookup]
        citations = self._source_numbers(used)
        blocks = []
        for block in answer.blocks:
            text, cited = self._render_citations(block.text, citations)
            shown = {citations[key] for key in cited}
            remaining = dict.fromkeys(
                citations[key]
                for key in block.chunk_ids
                if key in citations and citations[key] not in shown
            )
            if remaining:
                text += " " + " ".join(f"[{number}]" for number in remaining)
            blocks.append(text)
        text = "\n\n".join(
            blocks + (["\n".join(self._citation_lines(used))] if used else [])
        )
        event = StudyEvent(
            kind="tutor_turn",
            lesson_id=target.id if target else None,
            concept_keys=answer.covered_concept_keys,
            chunk_ids=used_ids,
            message=message,
            reply=text,
            occurred_at=self.clock(),
        )
        return Reply(
            text=text,
            buttons=self._source_buttons(used),
            goal_id=goal.id,
            activity=event.model_dump(mode="json"),
            markdown=True,
        )

    @staticmethod
    def _select_chat_history(events: Sequence[StudyEvent]) -> list[StudyEvent]:
        return [
            event for event in events if event.kind in {"tutor_turn", "chat_turn"}
        ][-12:]

    @staticmethod
    def _history_turns(events: Sequence[StudyEvent]) -> list[dict]:
        return [
            {
                "kind": event.kind,
                "lesson_id": str(event.lesson_id) if event.lesson_id else None,
                "message": event.message,
                "reply": (event.reply or "")[:800],
            }
            for event in events
        ]

    async def _eligible_tutor_history(self, goal: Goal) -> list[StudyEvent]:
        records = self._select_chat_history(goal.events)
        ids = list(
            dict.fromkeys(
                chunk_id
                for event in records
                if event.kind == "tutor_turn"
                for chunk_id in event.chunk_ids
            )
        )
        allowed = {
            item.chunk_id
            for item in await self.library.evidence_by_ids(
                goal.learner_id, goal.id, ids, **self._scope(goal)
            )
        }
        return [
            event
            for event in records
            if (
                event.kind == "chat_turn"
                or (event.chunk_ids and set(event.chunk_ids) <= allowed)
            )
            and not self._is_excluded(
                goal, f"{event.message or ''} {event.reply or ''}"
            )
        ]

    def _pending_quiz_context(self, goal: Goal, lesson: Lesson | None) -> list[dict]:
        """The checkpoint the learner is answering right now, without the key."""
        if lesson is None or goal.status not in {"active", "completed"}:
            return []
        pending = goal.draft.get("_quiz", {})
        checkpoint = next(
            (
                item
                for item in goal.checkpoints
                if str(item.id) == pending.get("checkpoint")
                and item.lesson_id == lesson.id
            ),
            None,
        )
        if checkpoint is None:
            return []
        answers = {
            str(item.get("question_id")): int(item.get("choice_id"))
            for item in pending.get("answers", [])
        }
        context = []
        for index, question in enumerate(checkpoint.questions, 1):
            chosen_id = answers.get(str(question.id))
            chosen = next(
                (choice.text for choice in question.choices if choice.id == chosen_id),
                None,
            )
            context.append(
                {
                    "index": index,
                    "concept_key": question.concept_key,
                    "prompt": question.prompt,
                    "chosen_answer": chosen,
                    "evidence_chunk_ids": question.evidence_chunk_ids,
                    "pending": True,
                }
            )
        return context

    def _last_attempt_context(
        self, goal: Goal, lesson: Lesson | None
    ) -> list[dict]:
        if lesson is None:
            return []
        attempts = [
            attempt
            for attempt in goal.attempts
            if any(
                quiz.id == attempt.checkpoint_id and quiz.lesson_id == lesson.id
                for quiz in goal.checkpoints
            )
        ]
        if not attempts:
            return []
        attempt = attempts[-1]
        checkpoint = next(
            item for item in goal.checkpoints if item.id == attempt.checkpoint_id
        )
        submitted = {answer.question_id: answer.choice_id for answer in attempt.answers}
        context = []
        for index, question in enumerate(checkpoint.questions, 1):
            chosen_id = submitted.get(question.id)
            chosen = next(
                (c.text for c in question.choices if c.id == chosen_id), None
            )
            context.append(
                {
                    "index": index,
                    "concept_key": question.concept_key,
                    "prompt": question.prompt,
                    "chosen_answer": chosen,
                    "correct": chosen_id == question.correct_choice_id,
                    "explanation": question.explanation,
                    "evidence_chunk_ids": question.evidence_chunk_ids,
                }
            )
        return context

    def _recall_events(self, goal: Goal) -> list[dict]:
        zone = ZoneInfo(goal.settings.timezone)
        rows = [
            (event.occurred_at, event.lesson_id, event.concept_keys, event.chunk_ids)
            for event in goal.events
            if event.kind != "lesson_started"
        ]
        for attempt in goal.attempts:
            checkpoint = next(
                (item for item in goal.checkpoints if item.id == attempt.checkpoint_id),
                None,
            )
            if checkpoint:
                rows.append(
                    (
                        attempt.submitted_at,
                        checkpoint.lesson_id,
                        list(
                            dict.fromkeys(
                                question.concept_key
                                for question in checkpoint.questions
                            )
                        ),
                        list(
                            dict.fromkeys(
                                key
                                for question in checkpoint.questions
                                for key in question.evidence_chunk_ids
                            )
                        ),
                    )
                )
        topics = {}
        for occurred_at, lesson_id, keys, chunks in sorted(
            rows, key=lambda row: row[0]
        ):
            lesson = get_lesson(goal, lesson_id) if lesson_id else None
            if not lesson or not keys:
                continue
            if self._is_excluded(goal, lesson.title):
                continue
            concepts = [
                concept
                for concept in lesson.concepts
                if concept.key in keys and not self._is_excluded(goal, concept.label)
            ]
            if not concepts:
                continue
            day = occurred_at.astimezone(zone).date()
            index = (lesson_id, day)
            previous = topics.pop(index, None)
            if previous:
                chunks = list(dict.fromkeys([*previous["chunk_ids"], *chunks]))
                concepts = [
                    concept
                    for concept in lesson.concepts
                    if concept.key
                    in {*previous["concept_keys"], *(item.key for item in concepts)}
                ]
            topics[index] = {
                "label": ", ".join(item.label for item in concepts),
                "lesson_id": lesson_id,
                "concept_keys": [item.key for item in concepts],
                "chunk_ids": chunks,
                "studied_on": day,
            }
        return list(topics.values())

    @staticmethod
    def _is_excluded(goal: Goal, value: str) -> bool:
        return bool(goal.settings and excluded_text(value, goal.settings.rules))

    async def record_delivery(
        self, learner_id: int, reply: Reply, request_key: str
    ) -> None:
        if not reply.activity or reply.goal_id is None:
            return
        goal = await self.goals.get(learner_id, reply.goal_id)
        if goal:
            event = StudyEvent.model_validate(reply.activity)
            event.occurred_at = self.clock()
            await self._record_event(goal, request_key, event)

    async def _record_event(self, goal: Goal, key: str, event: StudyEvent) -> None:
        def record(current: Goal) -> None:
            delivered = current.draft.get("_study_requests", [])
            if key not in delivered:
                current.events.append(event)
                current.draft["_study_requests"] = [*delivered[-49:], key]

        await self._save(goal, record)

    async def _reminder(self, learner_id: int, request: StudyRequest) -> Reply:
        goal = await self.goals.get(learner_id, request.goal_id)
        if (
            not goal
            or not goal.settings
            or goal.status != "active"
            or not goal.draft.get("_reminders", True)
        ):
            return Reply(text="")
        if request.lesson_id:
            lesson = get_lesson(goal, request.lesson_id)
            if (
                not lesson
                or str(lesson.review_due_on or lesson.due_on) != request.due_on
            ):
                return Reply(text="")
            state = next(
                (
                    item
                    for item in progress(goal).lessons
                    if item.lesson_id == lesson.id
                ),
                None,
            )
            if not state or state.status == "completed":
                return Reply(text="")
            title = lesson.title
        else:
            if str(goal.settings.due_on) != request.due_on:
                return Reply(text="")
            title = goal.topic
        deadline = date.fromisoformat(request.due_on)
        due = "Просрочено" if deadline < self._today(goal) else "Дедлайн"
        return Reply(
            text=f"Напоминание об учёбе · {title}\n{due} {deadline}.",
            buttons=[Button(label="Продолжить", action=f"next:{goal.id.hex}")],
        )
