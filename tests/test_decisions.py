import json
from unittest.mock import AsyncMock

import httpx
import pytest
from study_assistant.decisions import ACTIONS, ENDPOINT, MODEL
from study_assistant.generation import AppIntent, IntentArgument, StudyGenerator


def decision(kind):
    return {
        "answers": {"action": {"type": "choice", "choice": kind, "confidence": 0.99}}
    }


@pytest.mark.parametrize(
    ("status", "message", "kind"),
    [
        ("active", "Не начинай новую цель, покажи прогресс", "progress"),
        ("active", "Покажи очередь повторений", "review"),
        ("active", "Почему /next не решает ошибку?", "ask"),
        (None, "Как пользоваться ботом?", "help"),
        ("draft", "Я новичок", "none"),
    ],
)
async def test_decision_routes_without_generation(status, message, kind):
    def handle(request):
        assert request.method == "POST" and str(request.url) == ENDPOINT
        body = json.loads(request.content)
        assert body["model"] == MODEL
        assert json.loads(body["input"])["message"] == message
        question = body["questions"]["action"]
        assert question["type"] == "choice" and kind in question["criteria"]
        if status != "active":
            assert "review" not in question["criteria"]
        return httpx.Response(200, json=decision(kind))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        gen = StudyGenerator("unused", decisions_client=client)
        gen._run = AsyncMock(side_effect=AssertionError("unexpected generation"))
        assert await gen.classify_intent(
            message, has_goal=status is not None, goal_status=status
        ) == AppIntent(kind=kind)


@pytest.mark.parametrize(
    ("kind", "argument"),
    [
        ("settings", "deadline 2027-01-01"),
        ("rules", "course-only"),
        ("outline", "Basics | Advanced"),
        ("add", "https://example.org/"),
        ("demo", "nlp"),
    ],
)
async def test_decision_extracts_only_selected_action_argument(kind, argument):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=decision(kind))
        )
    ) as client:
        gen = StudyGenerator("unused", decisions_client=client)
        gen._run = AsyncMock(return_value=IntentArgument(argument=argument))
        result = await gen.classify_intent(
            "запрос", has_goal=True, goal_status="active"
        )
        assert result == AppIntent(kind=kind, argument=argument)
        task, data, schema = gen._run.await_args.args
        assert (task, data["action"], schema) == (
            "intent_argument",
            kind,
            IntentArgument,
        )


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (429, {}),
        (503, {}),
        (200, {}),
        (200, decision("archive")),
        (200, {"answers": {"action": {"type": "boolean", "choice": "help"}}}),
    ],
)
async def test_failed_or_inapplicable_decision_uses_previous_classifier(status, body):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(status, json=body))
    ) as client:
        gen = StudyGenerator("unused", decisions_client=client)
        gen._run = AsyncMock(return_value=AppIntent(kind="help"))
        result = await gen.classify_intent("помощь", has_goal=False, goal_status=None)
        assert result.kind == "help"
        assert gen._run.await_args.args[0] == "app_intent"


def test_criteria_cover_all_app_intents():
    assert (
        set(AppIntent.model_json_schema()["properties"]["kind"]["enum"])
        == ACTIONS.keys()
    )
