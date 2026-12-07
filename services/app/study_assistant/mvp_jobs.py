from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, Field

from .roadmap_graph import RoadmapGraph


class StudyRequest(BaseModel):
    text: str = Field(default="", max_length=4096)
    file_id: str | None = None
    filename: str | None = None
    resource_id: UUID | None = None
    action: str | None = None
    received_at: AwareDatetime | None = None
    goal_id: UUID | None = None
    lesson_id: UUID | None = None
    due_on: str | None = None
    roadmap_revision: int | None = None
    kind: Literal["message", "reminder", "review_reminder", "coverage"] = "message"


class Button(BaseModel):
    label: str
    action: str


class Reply(BaseModel):
    text: str
    buttons: list[Button] = Field(default_factory=list)
    file_resource_id: UUID | None = None
    goal_id: UUID | None = None
    activity: dict[str, Any] | None = None
    markdown: bool = False
    roadmap_graph: RoadmapGraph | None = None


class Job(BaseModel):
    id: int
    request_key: str
    learner_id: int
    chat_id: int | None
    request: StudyRequest
    result: Reply | None
    attempts: int


class JobStore:
    def __init__(self, conninfo: str) -> None:
        self.conninfo = conninfo

    async def enqueue(
        self,
        learner_id: int,
        chat_id: int | None,
        request_key: str,
        request: StudyRequest,
        *,
        run_after: datetime | None = None,
    ) -> int:
        async with await AsyncConnection.connect(self.conninfo) as conn:
            if chat_id is not None and request.kind == "message":
                await conn.execute(
                    """
                    INSERT INTO mvp_private_chats (learner_id, chat_id) VALUES (%s, %s)
                    ON CONFLICT (learner_id) DO UPDATE SET chat_id = excluded.chat_id
                    """,
                    (learner_id, chat_id),
                )
            result = await conn.execute(
                """
                INSERT INTO mvp_jobs (request_key, learner_id, chat_id, request, run_after)
                VALUES (%s, %s, %s, %s, coalesce(%s, now()))
                ON CONFLICT (request_key) DO UPDATE SET request_key = excluded.request_key
                RETURNING id
                """,
                (
                    request_key,
                    learner_id,
                    chat_id,
                    Jsonb(request.model_dump(mode="json")),
                    run_after,
                ),
            )
            return (await result.fetchone())[0]

    async def claim(self, job_id: int | None = None) -> Job | None:
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            result = await conn.execute(
                """
                WITH candidate AS (
                    SELECT id FROM mvp_jobs
                    WHERE ((state IN ('queued', 'ready') AND run_after <= now())
                        OR (state IN ('running', 'sending') AND lease_until <= now()))
                      AND (id = %s OR (%s::bigint IS NULL AND chat_id IS NOT NULL))
                    ORDER BY (request->>'kind' = 'coverage'), id
                    FOR UPDATE SKIP LOCKED LIMIT 1
                )
                UPDATE mvp_jobs AS job
                SET state = CASE WHEN job.result IS NULL THEN 'running' ELSE 'sending' END,
                    lease_until = now() + interval '5 minutes', attempts = job.attempts + 1
                FROM candidate WHERE job.id = candidate.id
                RETURNING job.*
                """,
                (job_id, job_id),
            )
            row = await result.fetchone()
            return Job.model_validate(row) if row else None

    async def ready(self, job: Job, reply: Reply) -> None:
        await self._write(
            """
            UPDATE mvp_jobs SET state = 'ready', result = %s, lease_until = NULL,
                run_after = now(), attempts = 0 WHERE id = %s AND attempts = %s
            """,
            (Jsonb(reply.model_dump(mode="json")), job.id, job.attempts),
        )

    async def done(self, job: Job) -> None:
        await self._write(
            "UPDATE mvp_jobs SET state = 'done', lease_until = NULL WHERE id = %s AND attempts = %s",
            (job.id, job.attempts),
        )

    async def retry(
        self, job: Job, error: str, *, delay: int = 5, limit: int = 3
    ) -> None:
        state = (
            "failed" if job.attempts >= limit else ("ready" if job.result else "queued")
        )
        await self._write(
            """
            UPDATE mvp_jobs SET state = %s, failure = %s, lease_until = NULL,
                run_after = now() + %s * interval '1 second' WHERE id = %s AND attempts = %s
            """,
            (state, error, delay, job.id, job.attempts),
        )

    async def read(
        self, learner_id: int, job_id: int
    ) -> tuple[str, Reply | None] | None:
        async with await AsyncConnection.connect(self.conninfo) as conn:
            cursor = await conn.execute(
                "SELECT state, result FROM mvp_jobs WHERE learner_id = %s AND id = %s",
                (learner_id, job_id),
            )
            row = await cursor.fetchone()
            return (
                (row[0], Reply.model_validate(row[1]) if row[1] else None)
                if row
                else None
            )

    async def private_chat(self, learner_id: int) -> int | None:
        async with await AsyncConnection.connect(self.conninfo) as conn:
            cursor = await conn.execute(
                "SELECT chat_id FROM mvp_private_chats WHERE learner_id = %s",
                (learner_id,),
            )
            row = await cursor.fetchone()
            return row[0] if row else None

    async def _write(self, query: str, parameters: tuple) -> None:
        async with await AsyncConnection.connect(self.conninfo) as conn:
            await conn.execute(query, parameters)
