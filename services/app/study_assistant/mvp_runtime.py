import argparse
import asyncio
import logging
import os
import re
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from subprocess import SubprocessError
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.methods import SendRichMessage
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputRichMessage,
    Message,
)
from psycopg import OperationalError
from psycopg.conninfo import make_conninfo

from .fsrs_client import ReviewScheduler
from .generation import StudyGenerator
from .library import Library, LocalBlobStore, TavilySearch
from .mvp import StudyApp
from .mvp_jobs import Job, JobStore, Reply, StudyRequest
from .roadmap import progress
from .roadmap_graph import RoadmapGraph, render_roadmap_graph
from .roadmap_store import GoalStore
from .storage import Storage

logger = logging.getLogger(__name__)
MAX_DOCUMENT = 20_000_000


def connection_string() -> str:
    return make_conninfo(
        host=os.environ.get("POSTGRES_HOST", "db"),
        port=os.environ.get("POSTGRES_PORT", "5432"),
        dbname=os.environ.get("POSTGRES_DB", "study_assistant"),
        user=os.environ.get("POSTGRES_USER", "study_assistant"),
        password=os.environ["POSTGRES_PASSWORD"],
        connect_timeout=5,
    )


def make_study_router(jobs: JobStore, allowed: frozenset[int]) -> Router:
    router = Router()
    goals = GoalStore(jobs.conninfo)

    async def accept(
        learner_id: int, chat_id: int, key: str, request: StudyRequest
    ) -> None:
        delay = 1
        while True:
            try:
                if request.file_id and request.goal_id is None:
                    goal = await goals.get(learner_id)
                    if goal:
                        request.goal_id = goal.id
                await jobs.enqueue(learner_id, chat_id, key, request)
                return
            except OperationalError:
                # The dispatcher advances the polling offset when the handler returns.
                logger.warning("Waiting for PostgreSQL to commit a Telegram update.")
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    @router.message(F.chat.type == ChatType.PRIVATE)
    async def receive(message: Message) -> None:
        if not message.from_user or message.from_user.is_bot:
            return
        user_id = message.from_user.id
        if user_id not in allowed:
            if (message.text or "").split(" ", 1)[0].split("@", 1)[0] == "/start":
                await message.answer(
                    f"Ваш Telegram ID — {user_id}. Обратитесь к оператору для доступа."
                )
            return
        if (
            message.document
            and message.document.file_size
            and message.document.file_size > MAX_DOCUMENT
        ):
            await message.answer("Отправьте документ размером до 20 МБ.")
            return
        if not (message.text or message.document):
            await message.answer("Отправьте вопрос или документ PDF, Markdown или текст.")
            return
        payload = StudyRequest(
            text=(message.text or message.caption or "")[:4096],
            received_at=message.date,
            file_id=message.document.file_id if message.document else None,
            filename=message.document.file_name if message.document else None,
        )
        await accept(
            user_id,
            message.chat.id,
            f"m:{message.chat.id}:{message.message_id}",
            payload,
        )
        if message.document:
            await message.answer("Документ поставлен в очередь.")

    @router.callback_query()
    async def receive_button(callback: CallbackQuery) -> None:
        message = callback.message
        if (
            not message
            or message.chat.type != ChatType.PRIVATE
            or callback.from_user.id not in allowed
        ):
            await callback.answer("Это действие недоступно.")
            return
        if not callback.data or len(callback.data) > 64:
            await callback.answer("Эта кнопка устарела.")
            return
        await accept(
            callback.from_user.id,
            message.chat.id,
            f"c:{callback.id}",
            StudyRequest(action=callback.data, received_at=datetime.now(UTC)),
        )
        await callback.answer()

    return router


def _chunks(text: str, limit: int = 3900) -> list[str]:
    parts = []
    while len(text) > limit:
        split = text.rfind("\n", 0, limit)
        if split < limit // 2:
            split = limit
        parts.append(text[:split])
        text = text[split:].lstrip("\n")
    if text:
        parts.append(text)
    return parts


def _button_label(label: str, limit_bytes: int = 64) -> str:
    # Telegram caps inline button text at 64 bytes. Truncate on a UTF-8 boundary.
    encoded = label.encode("utf-8")
    if len(encoded) <= limit_bytes:
        return label
    return encoded[:limit_bytes].decode("utf-8", errors="ignore")


def _escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_FENCE = re.compile(r"^[ \t]*```")


def separate_code_blocks(text: str) -> str:
    """Surround fenced code with blank lines.

    Telegram treats a fence that directly follows a list item as part of that
    item, so a blank line inside the code ends the block early.
    """
    lines = text.split("\n")
    result: list[str] = []
    inside = False
    for index, line in enumerate(lines):
        if _FENCE.match(line):
            if not inside:
                if result and result[-1].strip():
                    result.append("")
                result.append(line.lstrip())
                inside = True
                continue
            result.append(line.lstrip())
            inside = False
            following = lines[index + 1] if index + 1 < len(lines) else ""
            if following.strip():
                result.append("")
            continue
        result.append(line)
    return "\n".join(result)


def markdown_to_html(text: str) -> str:
    """Render the Markdown subset used in tutor answers as Telegram HTML.

    Handles bold, inline and fenced code, headings, and bullet lists. Unsupported
    or malformed syntax is left as escaped text so the message still renders.
    """
    code: list[str] = []

    def stash(match: re.Match[str]) -> str:
        code.append(match.group(0))
        return f"\x00{len(code) - 1}\x00"

    # Stash code so backticks and asterisks inside it are left untouched.
    text = re.sub(r"`([^`\n]+)`", stash, text)
    text = re.sub(r"```[^\n]*\n.*?```", stash, text, flags=re.DOTALL)

    text = _escape_html(text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?m)^\s*#{1,6}\s+(.+)$", r"<b>\1</b>", text)
    text = re.sub(r"(?m)^(\s*)[-*+]\s+", r"\1• ", text)

    for index, snippet in enumerate(code):
        if snippet.startswith("```"):
            body = snippet.strip("`").strip("\n")
            first, _, rest = body.partition("\n")
            if first.strip() and " " not in first.strip():
                body = rest.lstrip("\n")
            replacement = "<pre>" + _escape_html(body) + "</pre>"
        else:
            replacement = "<code>" + _escape_html(snippet[1:-1]) + "</code>"
        text = text.replace(f"\x00{index}\x00", replacement)
    return text


async def _send_roadmap_graph(bot: Bot, chat_id: int, graph: RoadmapGraph) -> None:
    try:
        png, width, height = await asyncio.to_thread(render_roadmap_graph, graph)
    except (OSError, SubprocessError, ValueError):
        logger.warning("Roadmap graph could not be rendered; sending the text roadmap.")
        return

    caption = (
        f"{graph.heading[:240]}\nСтрелка ведёт от урока к тому, для которого он нужен."
    )
    image = BufferedInputFile(png, filename="roadmap.png")
    long_side = max(width, height)
    if (
        long_side <= 1800
        and long_side <= 20 * min(width, height)
        and len(png) <= 10_000_000
    ):
        try:
            await bot.send_photo(chat_id, image, caption=caption)
            return
        except TelegramBadRequest:
            logger.info("Roadmap photo rejected; sending the image as a file.")
    try:
        await bot.send_document(chat_id, image, caption=caption)
    except TelegramBadRequest:
        logger.warning("Roadmap image rejected; sending the text roadmap.")


async def send_reply(bot: Bot, app: StudyApp, job: Job, reply: Reply) -> None:
    if reply.roadmap_graph and job.chat_id is not None:
        await _send_roadmap_graph(bot, job.chat_id, reply.roadmap_graph)
    keyboard = (
        InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=_button_label(button.label), callback_data=button.action
                    )
                ]
                for button in reply.buttons
            ]
        )
        if reply.buttons
        else None
    )
    if reply.markdown and job.chat_id:
        # Lesson narratives and tutor answers read best as one Telegram
        # article: headings, lists, quotes and tables survive intact instead
        # of being flattened and split across 1900-character messages.
        try:
            await bot(
                SendRichMessage(
                    chat_id=job.chat_id,
                    rich_message=InputRichMessage(
                        markdown=separate_code_blocks(reply.text)
                    ),
                    reply_markup=keyboard,
                )
            )
            await _send_reply_file(bot, app, job, reply)
            return
        except TelegramBadRequest:
            logger.warning("Rich message rejected; falling back to plain text.")
    texts = _chunks(reply.text, limit=1900)
    for index, text in enumerate(texts):
        reply_markup = keyboard if index == len(texts) - 1 else None
        if reply.markdown:
            try:
                await bot.send_message(
                    job.chat_id,
                    markdown_to_html(text),
                    reply_markup=reply_markup,
                    parse_mode="HTML",
                )
            except TelegramBadRequest:
                await bot.send_message(job.chat_id, text, reply_markup=reply_markup)
        else:
            await bot.send_message(job.chat_id, text, reply_markup=reply_markup)
    await _send_reply_file(bot, app, job, reply)


async def _send_reply_file(bot: Bot, app: StudyApp, job: Job, reply: Reply) -> None:
    if reply.file_resource_id and reply.goal_id:
        result = await app.library.read_file(
            job.learner_id, reply.goal_id, reply.file_resource_id
        )
        if result:
            resource, data = result
            await bot.send_document(
                job.chat_id,
                BufferedInputFile(data, filename=resource.file_name or "source.pdf"),
            )


async def stage_reminders(
    app: StudyApp, jobs: JobStore, allowed: frozenset[int]
) -> None:
    if not allowed:
        return
    for goal in await app.goals.active_goals(allowed, include_completed=True):
        chat = await jobs.private_chat(goal.learner_id)
        if chat is None:
            continue
        if app.reviews and (day := app.reviews.reminder_day(goal)):
            current = await app.goals.get(goal.learner_id)
            reminder = await app.reviews.reminder(goal) if current and current.id == goal.id else Reply(text="")
            if reminder.text:
                await jobs.enqueue(
                    goal.learner_id, chat, f"review-reminder:{goal.id}:{day}",
                    StudyRequest(kind="review_reminder", goal_id=goal.id, due_on=day),
                )
        if goal.status != "active" or not goal.settings or not goal.draft.get("_reminders", True):
            continue
        zone = ZoneInfo(goal.settings.timezone)
        now = app.clock().astimezone(zone)
        hour, minute = map(int, goal.draft.get("_reminder_time", "09:00").split(":"))
        due_dates = [(None, goal.settings.due_on)]
        if goal.roadmap and goal.roadmap.goal_revision == goal.revision:
            states = {row.lesson_id: row.status for row in progress(goal).lessons}
            due_dates.extend(
                (lesson.id, lesson.review_due_on or lesson.due_on)
                for lesson in goal.roadmap.lessons
                if lesson.required
                and lesson.removed_at is None
                and states.get(lesson.id) != "completed"
            )
        for lesson_id, due_on in due_dates:
            if not due_on:
                continue
            scheduled = datetime.combine(
                due_on - timedelta(days=1),
                now.replace(hour=hour, minute=minute).time(),
                zone,
            ).replace(second=0, microsecond=0)
            if scheduled > now:
                continue
            await jobs.enqueue(
                goal.learner_id,
                chat,
                f"reminder:{goal.id}:{lesson_id}:{due_on}",
                StudyRequest(
                    kind="reminder",
                    goal_id=goal.id,
                    lesson_id=lesson_id,
                    due_on=str(due_on),
                ),
            )


async def stage_coverage(
    app: StudyApp, jobs: JobStore, allowed: frozenset[int]
) -> None:
    for goal in await app.goals.active_goals(allowed):
        roadmap = goal.roadmap
        if roadmap is None or roadmap.goal_revision != goal.revision:
            continue
        chat = await jobs.private_chat(goal.learner_id)
        if chat is None:
            continue
        blocked = {
            item.lesson_id
            for item in progress(goal).lessons
            if item.blocked_by_lesson_ids
        }
        ordered = sorted(
            roadmap.lessons,
            key=lambda lesson: (lesson.id in blocked, lesson.schedule_order or 0),
        )
        for lesson in ordered:
            if (
                lesson.removed_at is None
                and lesson.required
                and lesson.material_status == "needs_sources"
            ):
                await jobs.enqueue(
                    goal.learner_id,
                    chat,
                    f"coverage:{goal.id}:{roadmap.revision}:{lesson.id}",
                    StudyRequest(
                        kind="coverage",
                        goal_id=goal.id,
                        lesson_id=lesson.id,
                        roadmap_revision=roadmap.revision,
                    ),
                )


async def process_job(
    app: StudyApp,
    jobs: JobStore,
    bot: Bot | None,
    allowed: frozenset[int],
    *,
    job_id: int | None = None,
) -> bool:
    job = await jobs.claim(job_id)
    if job is None:
        return False
    if job.chat_id is not None and job.learner_id not in allowed:
        await jobs.done(job)
        return True
    try:
        if job.result is not None:
            reply = job.result
            if job.request.kind in {"reminder", "review_reminder"}:
                reply = await app.handle(job.learner_id, job.request, job.request_key)
            if job.chat_id is not None and bot and job.request.kind != "coverage":
                await send_reply(bot, app, job, reply)
            await app.record_delivery(job.learner_id, reply, job.request_key)
            await jobs.done(job)
        else:
            document = None
            if job.request.file_id and bot:
                destination = BytesIO()
                await bot.download(
                    job.request.file_id, destination=destination, timeout=40
                )
                document = destination.getvalue()
            if document is not None and len(document) > MAX_DOCUMENT:
                reply = Reply(text="Отправьте документ размером до 20 МБ.")
            else:
                async with asyncio.timeout(240):
                    reply = await app.handle(
                        job.learner_id, job.request, job.request_key, document=document
                    )
            await jobs.ready(job, reply)
    except TelegramRetryAfter as error:
        await jobs.retry(job, type(error).__name__, delay=error.retry_after)
    except TelegramForbiddenError:
        await jobs.done(job)
    except Exception as error:
        logger.warning("Study job %d failed (%s)", job.id, type(error).__name__)
        if job.result is None and job.attempts >= 3:
            await jobs.ready(
                job,
                Reply(
                    text="Не удалось выполнить запрос. Используйте /retry или повторите его."
                ),
            )
        else:
            await jobs.retry(job, type(error).__name__)
    return True


async def run_bot(token: str, allowed: frozenset[int]) -> None:
    conninfo = connection_string()
    await Storage(conninfo).migrate()
    async with Bot(token) as bot:
        dispatcher = Dispatcher(disable_fsm=True)
        dispatcher.include_router(make_study_router(JobStore(conninfo), allowed))
        await dispatcher.start_polling(
            bot, handle_as_tasks=False, close_bot_session=False
        )


async def run_worker(
    token: str, allowed: frozenset[int], model, *, fallback=None
) -> None:
    conninfo = connection_string()
    await Storage(conninfo).migrate()
    key = os.getenv("TAVILY_API_KEY", "")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    decisions_key = os.getenv("GEMINI_API_KEY")
    decisions_enabled = os.getenv("GOOGLE_DECISIONS_ENABLED", "true").lower() == "true"
    async with (
        Bot(token) as bot,
        httpx.AsyncClient(
            headers={"x-goog-api-key": decisions_key or ""}, timeout=5
        ) as decisions_client,
        httpx.AsyncClient(
            base_url="https://api.tavily.com", headers=headers, timeout=10
        ) as search,
    ):
        jobs = JobStore(conninfo)
        blob_store = LocalBlobStore(
            Path(os.getenv("STUDY_BLOB_DIR", "/app/study-blobs"))
        )
        app = StudyApp(
            GoalStore(conninfo),
            Library(conninfo, blob_store, search=TavilySearch(search) if key else None),
            StudyGenerator(
                model,
                fallback=fallback,
                decisions_client=(decisions_client if decisions_key and decisions_enabled else None),
            ),
            review_scheduler=ReviewScheduler(os.getenv("FSRS_MCP_URL", "http://fsrs:3000/mcp")),
        )
        last_tick = 0.0
        loop = asyncio.get_running_loop()
        while True:
            try:
                if loop.time() - last_tick >= 30:
                    await stage_reminders(app, jobs, allowed)
                    await stage_coverage(app, jobs, allowed)
                    last_tick = loop.time()
                if not await process_job(app, jobs, bot, allowed):
                    await asyncio.sleep(1)
            except Exception as error:
                logger.warning("Worker tick failed (%s)", type(error).__name__)
                await asyncio.sleep(5)


async def run_cli(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        description="Запустить рабочий процесс обучения без ключей поверх локального PostgreSQL."
    )
    parser.add_argument("text", nargs="?", default="")
    parser.add_argument(
        "--learner", type=int, default=-1, help="Отрицательный локальный ID ученика."
    )
    parser.add_argument("--action", help="Запустить напечатанное действие кнопки.")
    parser.add_argument(
        "--file", type=Path, help="Загрузить локальный PDF, текстовый или Markdown-файл."
    )
    parser.add_argument("--job", type=int, help="Прочитать или возобновить локальную задачу.")
    args = parser.parse_args(argv)
    if args.learner >= 0:
        parser.error("Выберите отрицательный локальный ID ученика.")
    conninfo = connection_string()
    await Storage(conninfo).migrate()
    goals = GoalStore(conninfo)
    library = Library(
        conninfo, LocalBlobStore(Path(os.getenv("STUDY_BLOB_DIR", "./.study-blobs")))
    )
    app = StudyApp(
        goals, library, StudyGenerator(),
        review_scheduler=ReviewScheduler(os.getenv("FSRS_MCP_URL", "http://fsrs:3000/mcp")),
    )
    jobs = JobStore(conninfo)
    job_id = args.job
    if job_id is None:
        request = StudyRequest(text=args.text, action=args.action)
        if args.file:
            goal = await goals.get(args.learner)
            if goal is None:
                parser.error("Используйте /goal перед добавлением файла.")
            if args.file.stat().st_size > MAX_DOCUMENT:
                parser.error("Используйте файл размером до 20 МБ.")
            label = args.text.casefold().strip().split(maxsplit=1)
            resource = await library.register_upload(
                args.learner,
                goal.id,
                args.file.name,
                args.file.read_bytes(),
                course_material=bool(label and label[0] in {"course", "syllabus"}),
            )
            request.resource_id = resource.id
            request.goal_id = goal.id
        job_id = await jobs.enqueue(args.learner, None, f"cli:{uuid4()}", request)
    state = await jobs.read(args.learner, job_id)
    if state is None:
        parser.error("Задача не существует для этого ученика.")
    while await process_job(app, jobs, None, frozenset(), job_id=job_id):
        pass
    state, reply = await jobs.read(args.learner, job_id)
    print(f"Job {job_id} · {state}")
    if reply:
        print(reply.text)
        for button in reply.buttons:
            print(f"[{button.label}] --action {button.action}")
        if reply.file_resource_id and reply.goal_id:
            stored = await library.read_file(
                args.learner, reply.goal_id, reply.file_resource_id
            )
            if stored:
                resource, _ = stored
                print(f"Сохранённый источник: {resource.file_name or resource.title}")
