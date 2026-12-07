from unittest.mock import AsyncMock, Mock

import pytest

from study_assistant.generation import StudyGenerator
from study_assistant.mvp import GOAL_PROMPT, HELP, StudyApp
from study_assistant.mvp_jobs import StudyRequest
from study_assistant.roadmap import Goal


@pytest.mark.parametrize("archived", [False, True])
async def test_first_visit_can_preview_without_creating_a_goal(archived):
    goals = AsyncMock()
    goals.get.return_value = Goal(learner_id=1, topic="SQL", status="archived") if archived else None
    app = StudyApp(goals, Mock(), StudyGenerator())

    welcome = await app.handle(1, StudyRequest(text="/start"), "start")
    example = await app.handle(1, StudyRequest(action=welcome.buttons[0].action), "example")
    help_reply = await app.handle(1, StudyRequest(text="/help"), "help")

    assert GOAL_PROMPT in welcome.text and GOAL_PROMPT in example.text
    assert "COUNT" in example.text and help_reply.text == HELP
    goals.create.assert_not_awaited()
    app._start_goal = AsyncMock()
    await app.handle(1, StudyRequest(text="Хочу выучить SQL"), "new")
    app._start_goal.assert_awaited_once()


@pytest.mark.parametrize("status", ["draft", "active", "completed"])
async def test_start_and_old_preview_button_respect_current_goal(status):
    goals = AsyncMock()
    goal = Goal(learner_id=1, topic="SQL", status=status)
    goals.get.return_value = goal
    app = StudyApp(goals, Mock(), StudyGenerator())

    start = await app.handle(1, StudyRequest(text="/start"), "start")
    old_button = await app.handle(1, StudyRequest(action="welcome:example"), "old")
    assert start == old_button and goal.topic in start.text
    if status == "active":
        assert start.buttons[0].action == f"next:{goal.id.hex}"
    elif status == "draft":
        assert start == app._intake_view(goal)
    else:
        assert "достигнута" in start.text
    goals.create.assert_not_awaited()
