import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from psycopg import AsyncConnection
from study_assistant.fsrs_client import ReviewScheduler, SchedulerUnavailable
from study_assistant.generation import StudyGenerator
from study_assistant.library import Library, LocalBlobStore
from study_assistant.mvp import StudyApp
from study_assistant.mvp_jobs import JobStore, StudyRequest
from study_assistant.mvp_runtime import process_job, stage_reminders
from study_assistant.review_types import AnswerFeedback
from study_assistant.roadmap_store import GoalStore
from study_assistant.storage import Storage


class ControlledScheduler(ReviewScheduler):
    available = True

    async def schedule(self, card, rating, at):
        if not self.available:
            raise SchedulerUnavailable
        return await super().schedule(card, rating, at)


class ExampleGrader(StudyGenerator):
    async def grade_review(self, question, card, evidence, answer):
        if answer == "не уверен":
            return AnswerFeedback(
                verdict="clarify", message="Из чего состоит эмбеддинг?"
            )
        if "вектор" in answer:
            return AnswerFeedback(verdict="correct", message="Да, из чисел.")
        return AnswerFeedback(
            verdict="incorrect", message="Вспомните числовое представление."
        )


def button(reply, label):
    return next(b.action for b in reply.buttons if b.label == label)


@pytest.mark.asyncio
async def test_review_through_worker_and_postgres(tmp_path):
    dsn = os.getenv("TEST_POSTGRES_DSN")
    url = os.getenv("TEST_FSRS_MCP_URL")
    if not dsn or not url:
        pytest.skip(
            "Set TEST_POSTGRES_DSN and TEST_FSRS_MCP_URL to isolated test services."
        )

    await Storage(dsn).migrate()
    learner = -(uuid4().int % 2**60)
    other = learner - 1
    scheduler = ControlledScheduler(url)
    now = datetime(2026, 12, 6, 9, tzinfo=UTC)
    jobs = JobStore(dsn)

    def app():
        return StudyApp(
            GoalStore(dsn),
            Library(dsn, LocalBlobStore(tmp_path)),
            ExampleGrader(),
            review_scheduler=scheduler,
            clock=lambda: now,
        )

    async def run(text="", action=None, actor=learner):
        key = str(uuid4())
        id_ = await jobs.enqueue(
            actor, None, key, StudyRequest(text=text, action=action)
        )
        application = app()
        assert await process_job(application, jobs, None, frozenset(), job_id=id_)
        assert await process_job(application, jobs, None, frozenset(), job_id=id_)
        state, reply = await jobs.read(actor, id_)
        assert state == "done"
        return reply

    try:
        await run("/demo nlp")
        lesson = await run("/next")
        marked = await run(action=button(lesson, "Отметить чтение изученным"))
        enroll = button(marked, "Закрепить за 3 минуты")
        question = await run(action=enroll)
        assert "эмбеддинг" in question.text
        await run("/demo nlp", actor=other)
        assert (
            "другому вопросу"
            in (await run(action=button(question, "Не знаю"), actor=other)).text
        )
        assert "нет карточек" in (await run("хочу повторить карточки", actor=other)).text
        paused = await run(action=button(question, "Пауза"))
        assert "Место сохранено" in paused.text
        assert question.text == (await run("/review")).text
        clarification = await run("не уверен")
        assert "Из чего" in clarification.text
        graded = await run("вектор чисел")
        hard = button(graded, "Вспомнил с трудом")
        scheduler.available = False
        pending = await run(action=hard)
        assert "Ответ сохранён" in pending.text
        assert not (await app().goals.get(learner)).review_attempts
        recorded_at = now
        now += timedelta(minutes=5)
        scheduler.available = True
        retry = button(pending, "Рассчитать срок")
        first, second = await asyncio.gather(
            app().handle(learner, StudyRequest(action=retry), str(uuid4())),
            app().handle(learner, StudyRequest(action=hard), str(uuid4())),
        )
        assert "Следующее повторение" in first.text
        assert first.text == second.text
        goal = await app().goals.get(learner)
        assert len(goal.review_attempts) == 1
        attempt = goal.review_attempts[0]
        assert attempt.reviewed_at == recorded_at
        assert attempt.rating == "Hard"
        assert attempt.schedule.algorithm == "FSRS-7"
        assert "Следующее повторение" in (await run(action=hard)).text
        assert len((await app().goals.get(learner)).review_attempts) == 1
        source = await run(action=button(first, "Открыть источник"))
        assert source.file_resource_id or "https://" in source.text

        now = attempt.schedule.card.dueAt + timedelta(days=7)
        assert not (await app().reviews.reminder(goal)).text
        await run("/settings review_timezone Europe/Moscow")
        await run("/settings reminder 00:00")
        await run("/settings review_reminders on")
        goal = await app().goals.get(learner)
        async with await AsyncConnection.connect(dsn) as conn:
            await conn.execute(
                "INSERT INTO mvp_private_chats (learner_id, chat_id) VALUES (%s, %s)",
                (learner, -learner),
            )
        await stage_reminders(app(), jobs, frozenset({learner}))
        await stage_reminders(app(), jobs, frozenset({learner}))
        async with await AsyncConnection.connect(dsn) as conn:
            rows = await conn.execute(
                "SELECT request FROM mvp_jobs WHERE learner_id = %s AND request->>'kind' = 'review_reminder'",
                (learner,),
            )
            reminders = await rows.fetchall()
        assert len(reminders) == 1
        reminder = await app().handle(
            learner, StudyRequest.model_validate(reminders[0][0]), str(uuid4())
        )
        assert "— 1" in reminder.text
        review = await run(action=button(reminder, "Повторить сегодня"))
        assert "В каком виде" in review.text
        hint = await run(action=button(review, "Подсказка"))
        assert "Подсказка." in hint.text
        options = await run(action=button(hint, "Варианты ответа"))
        goal = await app().goals.get(learner)
        card = goal.review.cards[attempt.card_id]
        selected = card.id.int % (len(card.alternatives) + 1) + 1
        assert f"{selected}. {card.answer}" in options.text
        result = await run(str(selected))
        assert "Верно с помощью" in result.text
        goal = await app().goals.get(learner)
        assert [row.outcome for row in goal.review_attempts] == ["recalled", "assisted"]
        assert goal.review_attempts[-1].rating == "Again"
        assert (
            "нет карточек"
            in (await run(action=button(reminder, "Повторить сегодня"))).text
        )
        summary = await run(action=button(result, "Итог сессии"))
        assert "С помощью — 1" in summary.text
        practice = await run(action=button(summary, "Попробовать новую задачу"))
        assert "щенков" in practice.text
        assert "критериями" in (await run("Сравниваем векторы.")).text
        assert len((await app().goals.get(learner)).review_attempts) == 2

        # Duplicate first-time rating callbacks can race before either writes pending.
        due = (
            (await app().goals.get(learner))
            .review.cards[attempt.card_id]
            .schedule.card.dueAt
        )
        now = due + timedelta(seconds=1)
        next_review = await run("/review")
        reveal = button(next_review, "Не знаю")
        duplicate = await asyncio.gather(
            *[
                app().handle(learner, StudyRequest(action=reveal), str(uuid4()))
                for _ in range(2)
            ]
        )
        assert duplicate[0].text == duplicate[1].text
        assert "Следующее повторение" in duplicate[0].text
        assert len((await app().goals.get(learner)).review_attempts) == 3

        await run("/settings review_reminders off")
        assert not (
            await app().handle(
                learner, StudyRequest.model_validate(reminders[0][0]), str(uuid4())
            )
        ).text
        async with await AsyncConnection.connect(dsn) as conn:
            await conn.execute(
                "UPDATE mvp_resources SET status = 'failed' WHERE learner_id = %s",
                (learner,),
            )
        assert (
            "недоступен" in (await run(action=button(first, "Открыть источник"))).text
        )
        now += timedelta(days=14)
        assert "нет карточек" in (await run("/review")).text
        await run("/archive")
        assert "другому вопросу" in (await run(action=enroll)).text
    finally:
        async with await AsyncConnection.connect(dsn) as conn:
            for table in ("mvp_jobs", "mvp_private_chats"):
                await conn.execute(
                    f"DELETE FROM {table} WHERE learner_id IN (%s, %s)",
                    (learner, other),
                )
            for table in (
                "mvp_study_events",
                "mvp_checkpoint_attempts",
                "mvp_checkpoints",
                "mvp_lesson_prerequisites",
                "mvp_lessons",
            ):
                await conn.execute(
                    f"DELETE FROM {table} WHERE goal_id IN ("
                    "SELECT id FROM mvp_goals WHERE learner_id IN (%s, %s))",
                    (learner, other),
                )
            await conn.execute(
                "DELETE FROM mvp_goals WHERE learner_id IN (%s, %s)", (learner, other)
            )
