from datetime import UTC, date, datetime, time
from pathlib import Path

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .models import Quiz, StudySession

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"


class Storage:
    def __init__(self, conninfo: str) -> None:
        self.conninfo = conninfo

    async def migrate(self) -> None:
        async with await AsyncConnection.connect(self.conninfo) as conn:
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)"
            )
            await conn.execute("LOCK TABLE schema_migrations IN EXCLUSIVE MODE")
            cursor = await conn.execute("SELECT name FROM schema_migrations")
            applied = {name for (name,) in await cursor.fetchall()}
            for migration in sorted(MIGRATIONS.glob("*.sql")):
                if migration.name not in applied:
                    await conn.execute(migration.read_text(encoding="utf-8"))
                    await conn.execute(
                        "INSERT INTO schema_migrations (name) VALUES (%s)",
                        (migration.name,),
                    )

    async def create_session(
        self, chat_id: int, goal: str, deadline: date, quiz: Quiz
    ) -> StudySession:
        # The deadline date is interpreted in UTC.
        remind_at = datetime.combine(deadline, time(hour=9), UTC)
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            cursor = await conn.execute(
                """
                INSERT INTO study_sessions (chat_id, goal, deadline, quiz, remind_at)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, chat_id, goal, deadline, quiz, selected_option
                """,
                (
                    chat_id,
                    goal,
                    deadline,
                    Jsonb(quiz.model_dump(mode="json")),
                    remind_at,
                ),
            )
            return StudySession.model_validate(await cursor.fetchone())

    async def latest_session(self, chat_id: int) -> StudySession | None:
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            cursor = await conn.execute(
                """
                SELECT id, chat_id, goal, deadline, quiz, selected_option
                FROM study_sessions WHERE chat_id = %s ORDER BY id DESC LIMIT 1
                """,
                (chat_id,),
            )
            row = await cursor.fetchone()
        return StudySession.model_validate(row) if row is not None else None

    async def record_answer(
        self, chat_id: int, session_id: int, option: int
    ) -> StudySession | None:
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            cursor = await conn.execute(
                """
                UPDATE study_sessions SET selected_option = %s
                WHERE id = %s AND chat_id = %s AND selected_option IS NULL
                    AND id = (SELECT max(id) FROM study_sessions WHERE chat_id = %s)
                    AND %s BETWEEN 0 AND jsonb_array_length(quiz->'options') - 1
                RETURNING id, chat_id, goal, deadline, quiz, selected_option
                """,
                (option, session_id, chat_id, chat_id, option),
            )
            row = await cursor.fetchone()
        return StudySession.model_validate(row) if row is not None else None

    async def due_reminders(self) -> list[StudySession]:
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            cursor = await conn.execute(
                """
                SELECT id, chat_id, goal, deadline, quiz, selected_option
                FROM (
                    SELECT DISTINCT ON (chat_id) * FROM study_sessions
                    ORDER BY chat_id, id DESC
                ) AS current_sessions
                WHERE selected_option IS NULL AND reminder_sent_at IS NULL AND remind_at <= now()
                """,
            )
            return [StudySession.model_validate(row) for row in await cursor.fetchall()]

    async def mark_reminder_sent(self, session_id: int) -> None:
        async with await AsyncConnection.connect(self.conninfo) as conn:
            await conn.execute(
                "UPDATE study_sessions SET reminder_sent_at = now() WHERE id = %s",
                (session_id,),
            )
