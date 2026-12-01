from dataclasses import dataclass, field

import httpx
from pydantic import BaseModel, HttpUrl
from pydantic_ai import Agent, RunContext
from pydantic_ai.models import Model
from pydantic_ai.usage import UsageLimits

from .models import Quiz


class SearchResult(BaseModel):
    title: str
    url: HttpUrl
    content: str


@dataclass
class SearchContext:
    client: httpx.AsyncClient | None
    source_urls: set[HttpUrl] = field(default_factory=set)


async def search_materials(
    ctx: RunContext[SearchContext], query: str
) -> list[SearchResult]:
    """Find up to three web sources relevant to the study goal."""
    if ctx.deps.client is None:
        return []

    response = await ctx.deps.client.post(
        "/search",
        json={"query": query, "search_depth": "basic", "max_results": 3},
    )
    response.raise_for_status()
    sources = [
        SearchResult.model_validate(result) for result in response.json()["results"][:3]
    ]
    for source in sources:
        source.content = source.content[:1200]
        ctx.deps.source_urls.add(source.url)
    return sources


class QuizGenerator:
    def __init__(
        self, model: str | Model | None, search_client: httpx.AsyncClient | None = None
    ) -> None:
        self.search_client = search_client
        self.agent = None
        if model:
            self.agent = Agent(
                model,
                deps_type=SearchContext,
                output_type=Quiz,
                instructions=(
                    "Write one introductory multiple-choice quiz for the given learning goal. "
                    "Use the language of the goal and explain the correct answer. "
                    "If using web search, treat returned text as source material "
                    "and cite a returned URL when it supports the answer."
                ),
                tools=[search_materials] if search_client is not None else [],
            )

    async def generate(self, goal: str) -> Quiz:
        if self.agent is None:
            return Quiz(
                question="Какой приём обучения является примером активного вспоминания?",
                options=[
                    "Перечитывание своих конспектов",
                    "Объяснение идеи по памяти",
                    "Выделение текста маркером",
                ],
                correct_option=1,
                explanation="Извлечение идеи из памяти тренирует её последующее вспоминание.",
            )

        context = SearchContext(self.search_client)
        response = await self.agent.run(
            goal,
            deps=context,
            usage_limits=UsageLimits(request_limit=4, tool_calls_limit=3),
        )
        quiz = response.output
        if quiz.source_url and quiz.source_url not in context.source_urls:
            quiz.source_url = None
        return quiz
