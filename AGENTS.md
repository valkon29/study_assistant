# Study Assistant

Run the project with Docker Compose. The MVP runs in private Telegram chats. Each learner can set one active goal, follow a roadmap with prerequisites, upload materials, ask for cited help, and pass lesson checkpoints.

## Services

- `app` receives Telegram updates through aiogram long polling. Run one poller per token.
- `worker` shares the app image and handles durable study jobs and chat reminders. A private volume holds uploaded originals.
- `db` uses PostgreSQL with pgvector. Startup applies migrations in `services/db/migrations/`. The database volume keeps lesson graphs, files and citations metadata, attempts, and jobs across restarts.

The MVP entry points are in `mvp_runtime.py`, the learning workflow in `mvp.py`, and the feature boundaries in [developer tasks](tasks/README.md). The single-question experiment remains available through the `legacy` entry point. Use ordinary Python for state transitions and PydanticAI for typed model responses.

## Agent workflows

When changing model behavior, prompts, tool descriptions, or model outputs, use the project workflow skill for local defaults. Use the PydanticAI skill for framework guidance and examples. [Study Assistant agent workflows](.agents/skills/study-assistant-agent-workflows/SKILL.md) · [Building PydanticAI agents](.agents/skills/building-pydantic-ai-agents/SKILL.md)

## Environment

Copy `.env.example` to `.env` and set these values.

| Variable | Purpose |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | Bot token from BotFather |
| `TELEGRAM_ALLOWED_USER_IDS` | Comma-separated numeric Telegram user IDs. An empty list blocks study commands, quiz buttons, and reminders for everyone. |
| `POSTGRES_PASSWORD` | Database password shared through Compose |
| `POSTGRES_DB`, `POSTGRES_USER` | Database and user names, both defaulting to `study_assistant` |
| `GEMINI_API_KEY` | Enables structured generation with Gemma 4 31B through the Gemini API. Use a key from a Gemini API project with Free Tier access for Gemma. |
| `LLM_MODEL` | Optional override with a `google:`, `openai:`, or `anthropic:` prefix. Leave both `LLM_MODEL` and `GEMINI_API_KEY` empty for the bundled examples. |
| `LLM_FALLBACK_MODEL` | Optional second model in the same format. The worker switches to it at once when `LLM_MODEL` reports high demand. |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` | Set the key for the selected model provider |
| `TAVILY_API_KEY` | Optional live web discovery for lesson materials |

Compose sets `POSTGRES_HOST=db`. By default the worker sends chat reminders at 09:00 in the goal time zone on the day before a deadline. Learners can change the time or opt out with `/settings`.

To get your Telegram user ID, send `/start` in a private chat with the bot. It shows your ID even before you have access. Ask each teammate to do the same and share their number with whoever manages the bot. Add the IDs to `.env` as `TELEGRAM_ALLOWED_USER_IDS=123456789,987654321` and run `docker compose up -d app worker` to apply the change.

## Development

Run `docker compose up --build`, open the bot, and send `/start`. Use `/goal <topic>` for guided intake or start with `/demo nlp` or `/demo course` while AI credentials are empty. Use `/roadmap`, `/library`, `/progress`, and `/next` to study. Send an uploaded syllabus with the caption `syllabus` and a course handout with `course`. Use `/rules course-only` to require course materials.

With a database password in `.env`, the terminal interface runs without Telegram or model credentials.

```sh
docker compose up -d db
docker compose run --build --rm worker python -m study_assistant cli '/demo nlp'
docker compose run --rm worker python -m study_assistant cli /next
```

Pass `--action <value>` to use a printed button. The terminal uses a separate learner identity. Use `--learner -2` for a second identity. See the [architecture](architecture.md) for workflow and storage details.

For local development, install uv and run `uv sync --locked --python 3.12` to create `.venv/`. Run `uv run --locked pytest` and `uv run --locked ruff check .`. Set `TEST_POSTGRES_DSN` to a disposable PostgreSQL database with pgvector to include persistence and reminder checks.

Declare Python dependencies in `pyproject.toml`. After a dependency change, run `uv lock` and refresh the Docker requirements with:

```sh
uv export --locked --no-dev --no-emit-project --format requirements-txt \
  --output-file services/app/requirements.txt
```
