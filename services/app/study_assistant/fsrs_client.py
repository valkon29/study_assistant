import asyncio
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel

from .review_types import RatingName, ReviewCard, ScheduledReview


class SchedulerUnavailable(RuntimeError):
    pass


class ReviewQueue(BaseModel):
    dueCount: int
    cardIds: list[UUID]


class ReviewScheduler:
    def __init__(self, url: str) -> None:
        self.url = url

    async def _call[Result: BaseModel](
        self, name: str, arguments: dict, model: type[Result]
    ) -> Result:
        try:
            async with (
                asyncio.timeout(8),
                streamable_http_client(self.url) as (read, write, _),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                result = await session.call_tool(name, arguments)
                if result.isError or result.structuredContent is None:
                    raise SchedulerUnavailable("MCP scheduler did not return a result")
                return model.model_validate(result.structuredContent)
        except Exception as exc:
            raise SchedulerUnavailable("MCP scheduler unavailable") from exc

    async def schedule(
        self, card: ReviewCard, rating: RatingName, at: datetime
    ) -> ScheduledReview:
        previous = (
            card.schedule.model_dump(mode="json", exclude_none=True)
            if card.schedule
            else None
        )
        scheduled = await self._call(
            "schedule_review",
            {
                "cardId": str(card.id),
                "previous": previous,
                "rating": rating,
                "reviewedAt": at.isoformat(),
            },
            ScheduledReview,
        )
        expected_reps = card.schedule.card.reps + 1 if card.schedule else 1
        if scheduled.card.cardId != card.id or scheduled.card.reps != expected_reps:
            raise SchedulerUnavailable("MCP scheduler returned an unexpected card")
        return scheduled

    async def plan(self, cards: Sequence[ReviewCard], now: datetime) -> ReviewQueue:
        return await self._call(
            "plan_review_session",
            {
                "cards": [
                    {
                        "cardId": str(card.id),
                        "dueAt": card.schedule.card.dueAt.isoformat(),
                    }
                    for card in cards
                    if card.schedule
                ],
                "now": now.isoformat(),
                "limit": 5,
            },
            ReviewQueue,
        )
