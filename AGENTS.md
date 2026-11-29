# Study Assistant

Run the project with Docker Compose. The first workflow is a private Telegram chat where a learner sets a goal, answers one practice question, sees feedback, and checks progress.

## Services

- `services/app/` contains the aiogram bot, PydanticAI quiz generator, and APScheduler reminder job. Telegram delivers updates through long polling. Run one app instance per bot token.
- `services/db/` contains migrations for PostgreSQL with pgvector. The app applies pending migrations at startup and connects to the database at `db` on the Compose network. The database volume keeps goals, quiz questions, answers, and pending reminders across restarts.

Keep Telegram handlers in `telegram.py`, quiz generation and agent tools in `quiz.py`, and database access in `storage.py`. Use ordinary Python functions for application logic and PydanticAI tools for functions the model needs to call. Tavily search is an optional tool. An external provider can supply an MCP tool when its integration calls for one.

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
| `GEMINI_API_KEY` | Enables quiz generation with Gemma 4 31B through the Gemini API. Use a key from a Gemini API project with Free Tier access for Gemma. |
| `LLM_MODEL` | Optional override with a `google:`, `openai:`, or `anthropic:` prefix. Leave both `LLM_MODEL` and `GEMINI_API_KEY` empty for the sample question. |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` | Set the key for the selected model provider |
| `TAVILY_API_KEY` | Optional web search for the model |

Compose sets `POSTGRES_HOST=db`. The app checks for due reminders once a minute and sends one reminder for an unanswered quiz at or after 09:00 UTC on its deadline date.

To get your Telegram user ID, send `/start` in a private chat with the bot. It shows your ID even before you have access. Ask each teammate to do the same and share their number with whoever manages the bot. Add the IDs to `.env` as `TELEGRAM_ALLOWED_USER_IDS=123456789,987654321` and run `docker compose up -d app` to apply the change.

## Development

Run `docker compose up --build`, open the bot, and send `/start`. Use `/goal YYYY-MM-DD <goal>` with today or a future date in UTC. Answer with the inline buttons and run `/status`. Use `/next` to reopen the current question.

For local development, install uv and run `uv sync --locked --python 3.12` to create `.venv/`. Run `uv run --locked pytest` and `uv run --locked ruff check .`. Set `TEST_POSTGRES_DSN` to a disposable PostgreSQL database with pgvector to include persistence and reminder checks.

Declare Python dependencies in `pyproject.toml`. After a dependency change, run `uv lock` and refresh the Docker requirements with:

```sh
uv export --locked --no-dev --no-emit-project --format requirements-txt \
  --output-file services/app/requirements.txt
```
