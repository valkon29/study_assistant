"""Learner-scoped persistence for the study roadmap."""

from collections.abc import Callable, Iterable
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .roadmap import Checkpoint, CheckpointAttempt, Goal, RoadmapError, StudyEvent

_GOAL_COLUMNS = "id, learner_id, status, version, revision, payload"


def _payload(goal: Goal) -> Jsonb:
    payload = goal.model_dump(
        mode="json",
        exclude={
            "id",
            "learner_id",
            "status",
            "version",
            "revision",
            "roadmap",
            "checkpoints",
            "attempts",
            "events",
            "review_attempts",
        },
    )
    if goal.roadmap is not None:
        payload["roadmap"] = goal.roadmap.model_dump(
            mode="json", exclude={"lessons", "prerequisites"}
        )
    return Jsonb(payload)


class GoalStore:
    def __init__(self, conninfo: str) -> None:
        self.conninfo = conninfo

    async def create(self, learner_id: int, topic: str) -> Goal:
        goal = Goal(learner_id=learner_id, topic=topic, draft={"topic": topic})
        try:
            async with await AsyncConnection.connect(self.conninfo) as conn:
                await conn.execute(
                    """
                    INSERT INTO mvp_goals (id, learner_id, status, version, revision, payload)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        goal.id,
                        learner_id,
                        goal.status,
                        goal.version,
                        goal.revision,
                        _payload(goal),
                    ),
                )
        except UniqueViolation as exc:
            if exc.diag.constraint_name != "mvp_goals_one_current_per_learner":
                raise
            raise RoadmapError(
                "current_goal_exists",
                "Архивируйте текущую цель перед началом новой.",
            ) from exc
        return goal

    async def get(self, learner_id: int, goal_id: UUID | None = None) -> Goal | None:
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            if goal_id is None:
                cursor = await conn.execute(
                    f"""
                    SELECT {_GOAL_COLUMNS} FROM mvp_goals
                    WHERE learner_id = %s
                    ORDER BY (status IN ('draft', 'active')) DESC, created_at DESC, id DESC
                    LIMIT 1 FOR SHARE
                    """,
                    (learner_id,),
                )
            else:
                cursor = await conn.execute(
                    f"SELECT {_GOAL_COLUMNS} FROM mvp_goals WHERE learner_id = %s AND id = %s FOR SHARE",
                    (learner_id, goal_id),
                )
            row = await cursor.fetchone()
            return await self._load(conn, row) if row is not None else None

    async def active_goals(self, learner_ids: Iterable[int], *, include_completed: bool = False) -> list[Goal]:
        ids = list(learner_ids)
        if not ids:
            return []
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            cursor = await conn.execute(
                f"""
                SELECT {_GOAL_COLUMNS} FROM mvp_goals
                WHERE status = ANY(%s) AND learner_id = ANY(%s)
                ORDER BY id FOR SHARE
                """,
                (["active", "completed"] if include_completed else ["active"], ids),
            )
            return [await self._load(conn, row) for row in await cursor.fetchall()]

    async def mutate(
        self, learner_id: int, goal_id: UUID, fn: Callable[[Goal], object]
    ) -> Goal | None:
        """Load and edit current state in one transaction, under its learner-owned row lock."""
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            cursor = await conn.execute(
                f"SELECT {_GOAL_COLUMNS} FROM mvp_goals WHERE learner_id = %s AND id = %s FOR UPDATE",
                (learner_id, goal_id),
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            original = await self._load(conn, row)
            goal = original.model_copy(deep=True)
            result = fn(goal)
            if isinstance(result, Goal):
                goal = result
            goal = Goal.model_validate(goal.model_dump(mode="json"))
            if goal.id != original.id or goal.learner_id != original.learner_id:
                raise ValueError("Goal identity cannot change.")
            if goal.status in {"active", "completed"} and goal.settings is None:
                raise RoadmapError(
                    "goal_unconfirmed",
                    "Подтвердите настройки цели перед её активацией.",
                )
            if goal == original:
                return goal
            revision_changed = any(
                getattr(goal, field) != getattr(original, field)
                for field in ("settings", "course_outline", "syllabus_resource_id")
            )
            goal.revision = original.revision + int(revision_changed)
            goal.version = original.version + 1
            await self._save_roadmap(conn, original, goal)
            await self._append_history(conn, original, goal)
            await conn.execute(
                """
                UPDATE mvp_goals
                SET status = %s, version = %s, revision = %s, payload = %s
                WHERE id = %s AND learner_id = %s
                """,
                (
                    goal.status,
                    goal.version,
                    goal.revision,
                    _payload(goal),
                    goal.id,
                    learner_id,
                ),
            )
            return goal

    @staticmethod
    async def _load(conn: AsyncConnection, row: dict[str, Any]) -> Goal:
        data = dict(row["payload"])
        data.update(
            {
                column: row[column]
                for column in ("id", "learner_id", "status", "version", "revision")
            }
        )
        goal_id = row["id"]
        if data.get("roadmap") is not None:
            lessons = await conn.execute(
                "SELECT payload FROM mvp_lessons WHERE goal_id = %s ORDER BY position",
                (goal_id,),
            )
            edges = await conn.execute(
                """
                SELECT prerequisite_lesson_id, lesson_id FROM mvp_lesson_prerequisites
                WHERE goal_id = %s ORDER BY lesson_id, prerequisite_lesson_id
                """,
                (goal_id,),
            )
            data["roadmap"] = {
                **data["roadmap"],
                "lessons": [record["payload"] for record in await lessons.fetchall()],
                "prerequisites": await edges.fetchall(),
            }
        checkpoints = await conn.execute(
            "SELECT payload FROM mvp_checkpoints WHERE goal_id = %s ORDER BY created_at, id",
            (goal_id,),
        )
        attempts = await conn.execute(
            "SELECT payload FROM mvp_checkpoint_attempts WHERE goal_id = %s ORDER BY record_order",
            (goal_id,),
        )
        events = await conn.execute(
            "SELECT payload FROM mvp_study_events WHERE goal_id = %s ORDER BY record_order",
            (goal_id,),
        )
        data["checkpoints"] = [
            record["payload"] for record in await checkpoints.fetchall()
        ]
        data["attempts"] = [record["payload"] for record in await attempts.fetchall()]
        data["events"] = [record["payload"] for record in await events.fetchall()]
        reviews = await conn.execute(
            "SELECT payload FROM mvp_review_attempts WHERE goal_id = %s ORDER BY record_order",
            (goal_id,),
        )
        data["review_attempts"] = [row["payload"] for row in await reviews.fetchall()]
        return Goal.model_validate(data)

    @staticmethod
    async def _save_roadmap(conn: AsyncConnection, previous: Goal, goal: Goal) -> None:
        roadmap = goal.roadmap
        old = previous.roadmap
        if roadmap is None:
            if old is not None:
                raise ValueError("Keep the roadmap when archiving a goal.")
            return
        if old is not None and (
            roadmap.id != old.id or roadmap.revision < old.revision
        ):
            raise ValueError("Use the current roadmap ID and a nondecreasing revision.")
        old_lessons = (
            {
                lesson.id: (position, lesson)
                for position, lesson in enumerate(old.lessons)
            }
            if old
            else {}
        )
        new_ids = {lesson.id for lesson in roadmap.lessons}
        if len(new_ids) != len(roadmap.lessons) or not old_lessons.keys() <= new_ids:
            raise ValueError(
                "Retain former lesson IDs and mark removed lessons as retired."
            )
        for position, lesson in enumerate(roadmap.lessons):
            if old_lessons.get(lesson.id) == (position, lesson):
                continue
            cursor = await conn.execute(
                """
                INSERT INTO mvp_lessons (id, goal_id, position, payload)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET position = excluded.position, payload = excluded.payload
                WHERE mvp_lessons.goal_id = excluded.goal_id
                """,
                (lesson.id, goal.id, position, Jsonb(lesson.model_dump(mode="json"))),
            )
            if cursor.rowcount != 1:
                raise RoadmapError(
                    "unknown_lesson", "ID урока принадлежит другой цели."
                )
        old_edges = (
            {
                (edge.prerequisite_lesson_id, edge.lesson_id)
                for edge in old.prerequisites
            }
            if old
            else set()
        )
        edges = {
            (edge.prerequisite_lesson_id, edge.lesson_id)
            for edge in roadmap.prerequisites
        }
        if old_edges != edges:
            await conn.execute(
                "DELETE FROM mvp_lesson_prerequisites WHERE goal_id = %s", (goal.id,)
            )
            async with conn.cursor() as cursor:
                await cursor.executemany(
                    """
                    INSERT INTO mvp_lesson_prerequisites (goal_id, prerequisite_lesson_id, lesson_id)
                    VALUES (%s, %s, %s)
                    """,
                    [(goal.id, before, after) for before, after in edges],
                )

    @staticmethod
    async def _append_history(
        conn: AsyncConnection, previous: Goal, goal: Goal
    ) -> None:
        for checkpoint in _new_entries(previous.checkpoints, goal.checkpoints):
            await conn.execute(
                """
                INSERT INTO mvp_checkpoints
                    (id, goal_id, lesson_id, goal_revision, retry_of_attempt_id, created_at, payload)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    checkpoint.id,
                    goal.id,
                    checkpoint.lesson_id,
                    checkpoint.goal_revision,
                    checkpoint.retry_of_attempt_id,
                    checkpoint.created_at,
                    Jsonb(checkpoint.model_dump(mode="json")),
                ),
            )
        for attempt in _new_entries(previous.attempts, goal.attempts):
            await conn.execute(
                """
                INSERT INTO mvp_checkpoint_attempts
                    (id, goal_id, checkpoint_id, request_key, submitted_at, payload)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    attempt.id,
                    goal.id,
                    attempt.checkpoint_id,
                    attempt.request_key,
                    attempt.submitted_at,
                    Jsonb(attempt.model_dump(mode="json")),
                ),
            )
        for review in _new_entries(previous.review_attempts, goal.review_attempts):
            await conn.execute(
                """
                INSERT INTO mvp_review_attempts (id, goal_id, request_key, reviewed_at, payload)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    review.id,
                    goal.id,
                    review.request_key,
                    review.reviewed_at,
                    Jsonb(review.model_dump(mode="json")),
                ),
            )
        for event in _new_entries(previous.events, goal.events):
            await conn.execute(
                """
                INSERT INTO mvp_study_events (id, goal_id, lesson_id, occurred_at, payload)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    event.id,
                    goal.id,
                    event.lesson_id,
                    event.occurred_at,
                    Jsonb(event.model_dump(mode="json")),
                ),
            )


def _new_entries[T: (Checkpoint, CheckpointAttempt, StudyEvent)](
    previous: list[T], current: list[T]
) -> list[T]:
    earlier = {record.id: record for record in previous}
    entries = {record.id: record for record in current}
    if len(entries) != len(current) or any(
        entries.get(key) != record for key, record in earlier.items()
    ):
        raise ValueError("Checkpoint sets, attempts, and study events are immutable.")
    return [record for record in current if record.id not in earlier]
