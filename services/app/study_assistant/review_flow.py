"""Lesson practice and review sessions over learner-scoped goal state."""

from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime
from hashlib import sha256
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from .fsrs_client import ReviewScheduler, SchedulerUnavailable
from .generation import GenerationError, StudyGenerator
from .library import Evidence, Library
from .mvp_jobs import Button, Reply
from .review_types import (
    PendingReview,
    PracticeFeedback,
    PracticeState,
    RatingName,
    ReviewAttempt,
    ReviewCard,
    ReviewSession,
)
from .roadmap import Goal, RoadmapError, excluded_text, get_lesson, require_studyable
from .roadmap_store import GoalStore

STALE = "Эта кнопка относится к другому вопросу. Откройте /review."


def _digest(evidence: Evidence) -> str:
    return sha256(evidence.text.encode()).hexdigest()


def _open_button(goal: Goal) -> Button:
    return Button(label="Повторить сегодня", action=f"rvo:{goal.id.hex}")


class ReviewFlow:
    def __init__(
        self,
        goals: GoalStore,
        library: Library,
        generator: StudyGenerator,
        scheduler: ReviewScheduler,
        clock: Callable[[], datetime],
    ) -> None:
        self.goals = goals
        self.library = library
        self.generator = generator
        self.scheduler = scheduler
        self.clock = clock

    async def _save(self, goal: Goal, update: Callable[[Goal], None]) -> Goal:
        def change(current: Goal) -> None:
            if current.version != goal.version:
                raise RoadmapError(
                    "stale", "Состояние изменилось. Продолжите через /review."
                )
            update(current)

        saved = await self.goals.mutate(goal.learner_id, goal.id, change)
        if saved is None:
            raise RoadmapError("missing_goal", "Эта цель больше недоступна.")
        return saved

    async def _evidence(self, goal: Goal, ids: Iterable[UUID]) -> dict[UUID, Evidence]:
        if not goal.settings:
            return {}
        rules = goal.settings.rules
        rows = await self.library.evidence_by_ids(
            goal.learner_id,
            goal.id,
            list(dict.fromkeys(ids)),
            course_only=rules.source_mode == "course_only",
            excluded_terms=rules.exclusion_terms,
        )
        return {row.chunk_id: row for row in rows}

    async def _eligible(
        self, goal: Goal, cards: Iterable[ReviewCard]
    ) -> dict[UUID, Evidence]:
        if goal.status not in {"active", "completed"} or goal.settings is None:
            return {}
        candidates = []
        for card in cards:
            lesson = get_lesson(goal, card.lesson_id)
            if (
                card.suspended
                or not lesson
                or card.concept_key not in lesson.source_matches.get(card.chunk_id, [])
            ):
                continue
            concept = next(
                (item for item in lesson.concepts if item.key == card.concept_key), None
            )
            if concept and not excluded_text(
                " ".join(
                    [
                        lesson.title,
                        concept.label,
                        card.question,
                        card.variant or "",
                        card.answer,
                        card.hint,
                        card.criterion,
                        card.misconception,
                        *card.alternatives,
                    ]
                ),
                goal.settings.rules,
            ):
                candidates.append(card)
        evidence = await self._evidence(goal, (card.chunk_id for card in candidates))
        return {
            card.id: evidence[card.chunk_id]
            for card in candidates
            if card.chunk_id in evidence
            and _digest(evidence[card.chunk_id]) == card.source_hash
        }

    async def _due(self, goal: Goal, now: datetime) -> list[ReviewCard]:
        candidates = [
            card
            for card in goal.review.cards.values()
            if card.schedule and card.schedule.card.dueAt <= now
        ]
        eligible = await self._eligible(goal, candidates)
        return [card for card in candidates if card.id in eligible]

    async def reminder(self, goal: Goal) -> Reply:
        local = self.reminder_day(goal)
        if local is None:
            return Reply(text="")
        due = await self._due(goal, self.clock())
        if not due:
            return Reply(text="")
        return Reply(
            text=f"К повторению по теме «{goal.topic}» — {len(due)}.",
            buttons=[_open_button(goal)],
        )

    @staticmethod
    def _timezone(goal: Goal) -> ZoneInfo:
        return ZoneInfo(goal.draft.get("_review_timezone", goal.settings.timezone))

    def reminder_day(self, goal: Goal) -> str | None:
        if (
            goal.status not in {"active", "completed"}
            or not goal.settings
            or not goal.draft.get("_review_reminders")
        ):
            return None
        local = self.clock().astimezone(self._timezone(goal))
        if local.strftime("%H:%M") < goal.draft.get("_reminder_time", "09:00"):
            return None
        return local.date().isoformat()

    @staticmethod
    def _studied_chunks(goal: Goal, lesson_id: UUID) -> set[UUID]:
        studied = {
            chunk
            for event in goal.events
            if event.lesson_id == lesson_id and event.kind == "material_studied"
            for chunk in event.chunk_ids
        }
        passed = {attempt.checkpoint_id for attempt in goal.attempts if attempt.passed}
        studied.update(
            chunk
            for checkpoint in goal.checkpoints
            if checkpoint.id in passed and checkpoint.lesson_id == lesson_id
            for question in checkpoint.questions
            for chunk in question.evidence_chunk_ids
        )
        return studied

    async def enroll(self, goal: Goal, lesson_id: UUID) -> Reply:
        lesson = require_studyable(goal, lesson_id)
        studied = self._studied_chunks(goal, lesson_id)
        if not studied:
            return Reply(
                text="Сначала отметьте чтение изученным или пройдите контрольную."
            )
        if goal.review.session and goal.review.session.queue:
            return await self.open(goal)
        existing = list(goal.review.cards.values())
        eligible = await self._eligible(goal, existing)
        lesson_keys = {concept.key for concept in lesson.concepts}
        covered = {
            card.concept_key
            for card in existing
            if card.id in eligible
            or (
                card.suspended
                and card.report
                and card.lesson_id == lesson_id
                and card.chunk_id in lesson.source_matches
            )
        }
        new = [
            card
            for card in existing
            if card.concept_key in lesson_keys
            and card.schedule is None
            and card.id in eligible
        ]
        if lesson_keys - covered:
            evidence = await self._evidence(
                goal, [key for key in lesson.source_matches if key in studied]
            )
            if not evidence:
                return Reply(
                    text="Добавьте доступный источник к уроку, чтобы создать вопросы."
                )
            missing = lesson.model_copy(
                update={
                    "concepts": [
                        concept
                        for concept in lesson.concepts
                        if concept.key not in covered
                    ],
                }
            )
            drafts = await self.generator.review_cards(
                missing, list(evidence.values()), goal.settings
            )
            new.extend(
                ReviewCard(
                    **draft.model_dump(),
                    lesson_id=lesson_id,
                    source_hash=_digest(evidence[draft.chunk_id]),
                )
                for draft in drafts
            )
        if not new:
            return Reply(
                text="Новых карточек по уроку сейчас нет.", buttons=[_open_button(goal)]
            )
        session = ReviewSession(
            queue=[card.id for card in new[:3]], total=len(new), size=min(len(new), 3)
        )

        def update(current: Goal) -> None:
            current.review.cards.update({card.id: card for card in new})
            current.review.session = session

        return await self.show(await self._save(goal, update))

    async def open(self, goal: Goal) -> Reply:
        if goal.status not in {"active", "completed"}:
            return Reply(text="Откройте действующую цель для повторения.")
        session = goal.review.session
        if session and session.queue:
            if not session.active:
                goal = await self._save(
                    goal,
                    lambda current: setattr(current.review.session, "active", True),
                )
            return await self.show(goal)
        now = self.clock()
        due = await self._due(goal, now)
        if not due:
            return Reply(
                text="Сейчас нет карточек к повторению. После урока можно выбрать «Закрепить»."
            )
        try:
            queue = await self.scheduler.plan(due, now)
        except SchedulerUnavailable:
            return Reply(
                text="Планировщик временно недоступен. Попробуйте /review позже."
            )
        due_ids = {card.id for card in due}
        if (
            not queue.cardIds
            or not set(queue.cardIds) <= due_ids
            or len(queue.cardIds) != min(5, len(due))
            or len(set(queue.cardIds)) != len(queue.cardIds)
            or queue.dueCount != len(due)
        ):
            return Reply(text="Не удалось загрузить очередь. Попробуйте /review позже.")
        session = ReviewSession(
            queue=queue.cardIds, total=queue.dueCount, size=len(queue.cardIds)
        )
        return await self.show(
            await self._save(
                goal, lambda current: setattr(current.review, "session", session)
            )
        )

    async def show(self, goal: Goal) -> Reply:
        session = goal.review.session
        if not session or not session.queue:
            return await self.summary(goal)
        available = await self._eligible(
            goal, (goal.review.cards[key] for key in session.queue)
        )
        if session.queue[0] not in available:

            def remove(current: Goal) -> None:
                active = current.review.session
                active.queue = [key for key in active.queue if key in available]
                active.prompt_id = uuid4()
                active.helped = active.choices = False
                active.clarification = active.judgment = active.self_grade = (
                    active.pending
                ) = None
                active.active = bool(active.queue)

            return await self.show(await self._save(goal, remove))
        card = goal.review.cards[session.queue[0]]
        action = f"rv:{session.prompt_id.hex}"
        if session.pending:
            return Reply(
                text="Ответ сохранён. Нажмите, чтобы рассчитать срок.",
                buttons=[Button(label="Рассчитать срок", action=f"{action}:retry")],
            )
        if session.self_grade:
            labels = [
                ("Вспомнил сам", "good"),
                ("Вспомнил с трудом", "hard"),
                ("Вспомнил сразу", "easy"),
                ("Не вспомнил", "again"),
            ]
            if session.helped:
                labels = [("Ответил с помощью", "helped"), ("Не вспомнил", "again")]
            return Reply(
                text=f"Сверьте первоначальный ответ.\n\n{card.answer}\n{card.criterion}",
                buttons=[
                    Button(label=label, action=f"{action}:{grade}")
                    for label, grade in labels
                ]
                + [Button(label="Пауза", action=f"{action}:pause")],
            )
        if session.judgment:
            labels = [("Подтвердить", "good")]
            if session.judgment.rating == "Good":
                labels += [("Вспомнил с трудом", "hard"), ("Вспомнил сразу", "easy")]
            return Reply(
                text=session.judgment.feedback,
                buttons=[
                    *[
                        Button(label=label, action=f"{action}:{grade}")
                        for label, grade in labels
                    ],
                    Button(label="Оценить самому", action=f"{action}:self"),
                    Button(label="Пауза", action=f"{action}:pause"),
                ],
            )
        labels = [
            ("Подсказка", "hint"),
            ("Варианты ответа", "choices"),
            ("Не знаю", "reveal"),
            ("Пропустить", "skip"),
            ("Пауза", "pause"),
            ("Убрать знакомую", "known"),
            ("Сообщить о проблеме", "problem"),
        ]
        if session.clarification:
            question = session.clarification[1]
        else:
            index = session.size - len(session.queue) + 1
            header = f"Вопрос {index} из {session.size}"
            if session.total > session.size:
                header += f" · в очереди было {session.total}"
            question = f"{header}\n\n{card.prompt}"
        if session.helped and not session.choices:
            question += f"\n\nПодсказка. {card.hint}"
        if session.choices:
            question += "\n\n" + "\n".join(
                f"{index}. {choice}"
                for index, choice in enumerate(self._options(card), 1)
            )
        return Reply(
            text=question,
            buttons=[
                Button(label=label, action=f"{action}:{name}") for label, name in labels
            ],
        )

    @staticmethod
    def _options(card: ReviewCard) -> list[str]:
        options = card.alternatives.copy()
        options.insert(card.id.int % (len(options) + 1), card.answer)
        return options

    async def answer(
        self, goal: Goal, text: str, key: str, *, received_at: datetime | None = None
    ) -> Reply:
        session = goal.review.session
        practice = goal.review.practice
        if not (session and session.active and session.queue):
            if practice and practice.result is None:
                return await self._practice_answer(goal, practice, text)
            return Reply(text=STALE)
        if session.pending:
            return await self._finish(goal, key)
        if session.judgment or session.self_grade:
            return await self.show(goal)
        card = goal.review.cards[session.queue[0]]
        evidence = (await self._eligible(goal, [card])).get(card.id)
        if evidence is None:
            return await self.show(goal)
        now = received_at or self.clock()
        options = self._options(card) if session.choices else []
        if text.isdecimal() and 0 < int(text) <= len(options):
            equal = options[int(text) - 1] == card.answer
            return await self._commit(
                goal,
                PendingReview(
                    rating="Again",
                    outcome="assisted" if equal else "missed",
                    reviewed_at=now,
                    mode="self",
                    answer=options[int(text) - 1],
                    feedback=(
                        "Верно с помощью." if equal else "Выбран другой вариант."
                    ),
                ),
                key,
            )
        answer = (
            f"{session.clarification[0]}\nУточнение: {text}"
            if session.clarification
            else text
        )
        try:
            grade = await self.generator.grade_review(
                card.prompt, card, evidence, answer
            )
        except GenerationError:
            return await self._self_grade(goal, answer, now)
        if goal.settings and excluded_text(grade.message, goal.settings.rules):
            return await self._self_grade(goal, answer, now)
        if grade.verdict == "clarify":
            if session.clarification:
                return await self._self_grade(goal, answer, now)
            goal = await self._save(
                goal,
                lambda current: setattr(
                    current.review.session, "clarification", (answer, grade.message)
                ),
            )
            return await self.show(goal)
        correct = grade.verdict == "correct"
        judgment = PendingReview(
            rating="Good" if correct and not session.helped else "Again",
            outcome=("assisted" if session.helped else "recalled")
            if correct
            else "missed",
            reviewed_at=now,
            mode="model",
            answer=answer,
            feedback=grade.message,
        )
        # Offer an override before the grade reaches FSRS, including after a disputed failure.
        if not correct or not session.helped:
            goal = await self._save(
                goal,
                lambda current: setattr(current.review.session, "judgment", judgment),
            )
            return await self.show(goal)
        return await self._commit(goal, judgment, key)

    async def _self_grade(self, goal: Goal, answer: str, now: datetime) -> Reply:
        goal = await self._save(
            goal,
            lambda current: setattr(
                current.review.session, "self_grade", (answer, now)
            ),
        )
        return await self.show(goal)

    async def action(
        self, goal: Goal, action: str, key: str, *, received_at: datetime | None = None
    ) -> Reply:
        kind, _, suffix = action.partition(":")
        raw, _, choice = suffix.partition(":")
        try:
            entity = UUID(raw)
        except ValueError:
            return Reply(text=STALE)
        if goal.status not in {"active", "completed"}:
            return Reply(text=STALE)
        if kind == "rvo":
            return await self.open(goal) if entity == goal.id else Reply(text=STALE)
        if kind == "rve":
            return await self.enroll(goal, entity)
        if kind == "rvp":
            return await self.practice(goal, entity)
        if kind in {"rvd", "rvs"}:
            card = goal.review.cards.get(entity)
            evidence = (
                (await self._eligible(goal, [card])).get(entity) if card else None
            )
            if evidence is None:
                return Reply(text="Источник больше недоступен.")
            if kind == "rvs":
                if evidence.url:
                    return Reply(text=evidence.url)
                return Reply(
                    text=evidence.title,
                    goal_id=goal.id,
                    file_resource_id=evidence.resource_id,
                )
            return self._breakdown(card, evidence)
        session = goal.review.session
        if not session:
            return Reply(text=STALE)
        if kind == "rvn" and session.id == entity:
            if not session.queue:
                return await self.summary(goal)
            return await self.open(goal)
        if kind != "rv":
            return Reply(text=STALE)
        existing = next(
            (attempt for attempt in goal.review_attempts if attempt.id == entity), None
        )
        if existing:
            return await self.feedback(goal, existing)
        if entity != session.prompt_id or not session.queue or not session.active:
            return Reply(text=STALE)
        card = goal.review.cards[session.queue[0]]
        if card.id not in await self._eligible(goal, [card]):
            return await self.show(goal)
        if choice == "pause":
            await self._save(
                goal, lambda current: setattr(current.review.session, "active", False)
            )
            return Reply(text="Место сохранено.", buttons=[_open_button(goal)])
        if session.pending:
            if choice in {"retry", "good", "hard", "easy", "again", "helped", "reveal"}:
                return await self._finish(goal, key)
            return await self.show(goal)
        if session.self_grade:
            allowed = (
                {"helped", "again"}
                if session.helped
                else {"good", "hard", "easy", "again"}
            )
            if choice not in allowed:
                return await self.show(goal)
            answer, now = session.self_grade
            rating: RatingName = {"hard": "Hard", "easy": "Easy", "good": "Good"}.get(
                choice, "Again"
            )
            return await self._commit(
                goal,
                PendingReview(
                    rating=rating,
                    outcome={"helped": "assisted", "again": "missed"}.get(
                        choice, "recalled"
                    ),
                    reviewed_at=now,
                    mode="self",
                    answer=answer,
                    feedback="Оценка сохранена.",
                ),
                key,
            )
        if session.judgment:
            judgment = session.judgment
            if choice == "self":
                return await self._self_grade(
                    goal, judgment.answer, judgment.reviewed_at
                )
            if (
                choice == "good"
                or choice in {"hard", "easy"}
                and judgment.rating == "Good"
            ):
                rating = {"hard": "Hard", "easy": "Easy"}.get(choice, judgment.rating)
                return await self._commit(
                    goal, judgment.model_copy(update={"rating": rating}), key
                )
            return await self.show(goal)
        if choice == "reveal":
            return await self._commit(
                goal,
                PendingReview(
                    rating="Again",
                    outcome="missed",
                    reviewed_at=received_at or self.clock(),
                    mode="reveal",
                    feedback="Разберём и повторим этот вопрос.",
                ),
                key,
            )
        if choice in {"hint", "choices"}:

            def help_with(current: Goal) -> None:
                active = current.review.session
                active.helped = True
                active.choices |= choice == "choices"

            return await self.show(await self._save(goal, help_with))
        if choice in {"skip", "known", "problem"}:

            def dismiss(current: Goal) -> None:
                if choice != "skip":
                    current.review.cards[card.id].suspended = True
                    current.review.cards[card.id].report = choice
                current.review.session.advance()
                current.review.session.active = bool(current.review.session.queue)

            goal = await self._save(goal, dismiss)
            return await self.show(goal)
        return Reply(text=STALE)

    async def _commit(self, goal: Goal, grade: PendingReview, key: str) -> Reply:
        prompt_id = goal.review.session.prompt_id
        try:
            goal = await self._save(
                goal, lambda current: setattr(current.review.session, "pending", grade)
            )
        except RoadmapError as error:
            if error.code != "stale":
                raise
            current = await self.goals.get(goal.learner_id, goal.id)
            replayed = self._find_attempt(current, prompt_id)
            if replayed:
                return await self.feedback(current, replayed)
            session = current.review.session if current else None
            if session and session.prompt_id == prompt_id and session.pending:
                return await self._finish(current, key)
            raise
        return await self._finish(goal, key)

    @staticmethod
    def _find_attempt(goal: Goal | None, prompt_id: UUID) -> ReviewAttempt | None:
        return (
            next((row for row in goal.review_attempts if row.id == prompt_id), None)
            if goal
            else None
        )

    async def _finish(self, goal: Goal, key: str) -> Reply:
        session = goal.review.session
        card = goal.review.cards[session.queue[0]]
        if card.id not in await self._eligible(goal, [card]):
            return await self.show(goal)
        pending = session.pending
        try:
            scheduled = await self.scheduler.schedule(
                card, pending.rating, pending.reviewed_at
            )
        except SchedulerUnavailable:
            return await self.show(goal)
        attempt = ReviewAttempt(
            **pending.model_dump(),
            id=session.prompt_id,
            card_id=card.id,
            session_id=session.id,
            request_key=key,
            schedule=scheduled,
        )

        def complete(current: Goal) -> None:
            current.review.cards[card.id].schedule = scheduled
            current.review_attempts.append(attempt)
            current.review.session.advance()

        try:
            saved = await self._save(goal, complete)
        except RoadmapError as error:
            if error.code != "stale":
                raise
            current = await self.goals.get(goal.learner_id, goal.id)
            replayed = self._find_attempt(current, attempt.id)
            if replayed:
                return await self.feedback(current, replayed)
            raise
        return await self.feedback(saved, attempt)

    @staticmethod
    def _breakdown(card: ReviewCard, evidence: Evidence) -> Reply:
        location = (
            f"с. {evidence.locator.page}"
            if evidence.locator.page
            else evidence.locator.heading
        )
        citation = f"{evidence.title}" + (f" · {location}" if location else "")
        return Reply(
            text=f"{card.answer}\n{card.criterion}\n\nИсточник. {citation}",
            buttons=[Button(label="Открыть источник", action=f"rvs:{card.id.hex}")],
        )

    async def feedback(self, goal: Goal, attempt: ReviewAttempt) -> Reply:
        card = goal.review.cards[attempt.card_id]
        evidence = (await self._eligible(goal, [card])).get(card.id)
        if evidence is None:
            return Reply(
                text="Источник карточки больше недоступен.",
                buttons=[_open_button(goal)],
            )
        reply = self._breakdown(card, evidence)
        due = attempt.schedule.card.dueAt.astimezone(self._timezone(goal))
        feedback = attempt.feedback
        if excluded_text(feedback, goal.settings.rules):
            feedback = "Оценка сохранена."
        reply.text = f"{feedback}\n\n{reply.text}\n\nСледующее повторение — {due:%d.%m.%Y %H:%M}."
        session = goal.review.session
        if session and session.id == attempt.session_id:
            reply.buttons.insert(
                0,
                Button(
                    label="Следующий вопрос" if session.queue else "Итог сессии",
                    action=f"rvn:{session.id.hex}",
                ),
            )
        else:
            reply.buttons.insert(0, _open_button(goal))
        return reply

    async def status(self, goal: Goal) -> Reply:
        now = self.clock()
        due = await self._due(goal, now)
        text = f"Карточки к повторению — {len(due)}."
        buttons = (
            [_open_button(goal)]
            if due or (goal.review.session and goal.review.session.queue)
            else []
        )
        if goal.review_attempts:
            latest = goal.review_attempts[-1]
            card = goal.review.cards[latest.card_id]
            evidence = await self._eligible(goal, [card])
            if card.id in evidence:
                labels = {
                    "recalled": "вспомнили самостоятельно",
                    "assisted": "с помощью",
                    "missed": "нужно повторить",
                }
                due_at = latest.schedule.card.dueAt.astimezone(self._timezone(goal))
                text += f"\nПоследняя карточка · {labels[latest.outcome]}. Срок — {due_at:%d.%m.%Y %H:%M}."
        if (
            goal.review.practice
            and goal.review.practice.result
            and goal.review.practice.goal_revision == goal.revision
        ):
            practice = goal.review.practice
            if (
                set(practice.question.chunk_ids)
                <= (await self._evidence(goal, practice.question.chunk_ids)).keys()
            ):
                text += f"\nПоследнее задание на применение. {practice.result.feedback}"
        return Reply(text=text, buttons=buttons)

    async def summary(self, goal: Goal) -> Reply:
        session = goal.review.session
        attempts = [
            row
            for row in goal.review_attempts
            if session and row.session_id == session.id
        ]
        counts = Counter(row.outcome for row in attempts)
        due = await self._due(goal, self.clock())
        buttons = [_open_button(goal)] if due else []
        available = await self._eligible(
            goal,
            [goal.review.cards[row.card_id] for row in attempts],
        )
        for row in attempts:
            card = goal.review.cards[row.card_id]
            if card.id in available and row.outcome != "recalled":
                buttons.append(
                    Button(label="Открыть разбор", action=f"rvd:{card.id.hex}")
                )
        useful = next(
            (
                goal.review.cards[row.card_id]
                for row in reversed(attempts)
                if row.card_id in available
            ),
            None,
        )
        if useful:
            buttons.append(
                Button(
                    label="Попробовать новую задачу",
                    action=f"rvp:{useful.lesson_id.hex}",
                )
            )
        return Reply(
            text=(
                f"Вспомнили самостоятельно — {counts['recalled']}. "
                f"С помощью — {counts['assisted']}. Нужно повторить — {counts['missed']}.\n"
                f"Сейчас в очереди — {len(due)}."
            ),
            buttons=buttons,
        )

    async def practice(self, goal: Goal, lesson_id: UUID) -> Reply:
        lesson = require_studyable(goal, lesson_id)
        if not any(
            goal.review.cards.get(row.card_id)
            and goal.review.cards[row.card_id].lesson_id == lesson_id
            for row in goal.review_attempts
        ):
            return Reply(text="Сначала ответьте на карточку по этому уроку.")
        previous = goal.review.practice
        if (
            previous
            and previous.result is None
            and previous.lesson_id == lesson_id
            and previous.goal_revision == goal.revision
        ):
            current = await self._evidence(goal, previous.question.chunk_ids)
            if set(previous.question.chunk_ids) <= current.keys():
                if goal.review.session and goal.review.session.active:
                    await self._save(
                        goal,
                        lambda current: setattr(
                            current.review.session, "active", False
                        ),
                    )
                return Reply(
                    text=(
                        previous.clarification[1]
                        if previous.clarification
                        else previous.question.prompt
                    )
                    + "\n\n/stoppractice — выйти из задания."
                )
        studied = self._studied_chunks(goal, lesson_id)
        evidence = await self._evidence(
            goal, [key for key in lesson.source_matches if key in studied]
        )
        if not evidence:
            return Reply(text="Для новой задачи нужен доступный изученный материал.")
        question = await self.generator.practice_question(
            lesson,
            list(evidence.values()),
            goal.settings,
            previous_prompt=previous.question.prompt
            if previous and previous.lesson_id == lesson_id
            else "",
        )
        state = PracticeState(
            question=question, lesson_id=lesson_id, goal_revision=goal.revision
        )

        def start(current: Goal) -> None:
            if current.review.session:
                current.review.session.active = False
            current.review.practice = state

        await self._save(goal, start)
        return Reply(text=question.prompt + "\n\n/stoppractice — выйти из задания.")

    async def leave_practice(self, goal: Goal) -> Reply:
        if goal.review.practice and goal.review.practice.result is None:
            await self._save(
                goal, lambda current: setattr(current.review, "practice", None)
            )
        return Reply(
            text="Можно вернуться к карточкам или открыть урок.",
            buttons=[_open_button(goal)],
        )

    async def _practice_answer(
        self, goal: Goal, practice: PracticeState, text: str
    ) -> Reply:
        sources = await self._evidence(goal, practice.question.chunk_ids)
        if (
            practice.goal_revision != goal.revision
            or not set(practice.question.chunk_ids) <= sources.keys()
        ):
            await self._save(
                goal, lambda current: setattr(current.review, "practice", None)
            )
            return Reply(
                text="Источники задачи изменились. Откройте повторение и выберите новую задачу."
            )
        try:
            result = await self.generator.grade_practice(
                practice.question,
                list(sources.values()),
                practice.clarification[0] if practice.clarification else text,
                clarification=text if practice.clarification else None,
            )
        except GenerationError:
            result = PracticeFeedback(
                feedback=f"Сверьте ответ с критериями.\n{practice.question.criterion}"
            )
        if goal.settings and excluded_text(result.feedback, goal.settings.rules):
            result = PracticeFeedback(
                feedback=f"Сверьте ответ с критериями.\n{practice.question.criterion}"
            )
        if (
            result.clarification
            and practice.clarification is None
            and not excluded_text(result.clarification, goal.settings.rules)
        ):
            await self._save(
                goal,
                lambda current: setattr(
                    current.review.practice,
                    "clarification",
                    (text, result.clarification),
                ),
            )
            return Reply(
                text=result.clarification + "\n\n/stoppractice — выйти из задания."
            )
        await self._save(
            goal, lambda current: setattr(current.review.practice, "result", result)
        )
        return Reply(
            text=result.feedback,
            buttons=[
                Button(label="Повторить понятие", action=f"rvd:{card.id.hex}")
                for card in goal.review.cards.values()
                if card.lesson_id == practice.lesson_id
                and card.concept_key
                in set(result.missed_concept_keys) & set(practice.question.concept_keys)
            ],
        )
