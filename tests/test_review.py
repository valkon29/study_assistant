import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fsrs import Rating
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import FunctionModel
from study_assistant.review import ReviewCoach, ReviewConcept, ReviewItem, due_items

START = datetime(2026, 11, 28, 12, tzinfo=UTC)

VANISHING_GRADIENT = ReviewConcept(
    id="rnn-gradient-decay",
    question="If each backward step halves the gradient, how does it scale with the number of steps?",
    expected_answer="The gradient magnitude decreases exponentially with the number of steps.",
    source_url="https://proceedings.mlr.press/v28/pascanu13.html",
    source_excerpt="Products of contracting factors decay exponentially.",
    variants=(
        "If each backward step multiplies the gradient by 0.8, how does it scale with the number of steps?",
    ),
)


@pytest.mark.parametrize(
    ("answer", "verdict", "message", "assisted", "expected_rating"),
    [
        (
            "It decays exponentially.",
            "correct",
            "Correct.",
            False,
            Rating.Good,
        ),
        (
            "It shrinks by a fixed amount.",
            "incorrect",
            "Each step multiplies the gradient by a factor, so the decay is exponential.",
            False,
            Rating.Again,
        ),
        (
            "It decays exponentially.",
            "correct",
            "Correct with the hint.",
            True,
            Rating.Again,
        ),
        (
            "It changes.",
            "clarify",
            "How does it change as the number of steps increases?",
            False,
            None,
        ),
    ],
)
async def test_review_grades_with_a_small_response_and_owns_scheduling(
    answer, verdict, message, assisted, expected_rating
):
    def grade(messages, info):
        request = messages[-1]
        assert isinstance(request, ModelRequest)
        prompt = next(
            part for part in request.parts if isinstance(part, UserPromptPart)
        )
        assert json.loads(prompt.content) == {
            "question": VANISHING_GRADIENT.question,
            "expected_answer": VANISHING_GRADIENT.expected_answer,
            "answer": answer,
            "lesson_excerpt": VANISHING_GRADIENT.source_excerpt,
        }
        assert not info.function_tools
        output = info.output_tools[0]
        assert set(output.parameters_json_schema["properties"]) == {
            "verdict",
            "message",
        }
        return ModelResponse(
            parts=[ToolCallPart(output.name, {"verdict": verdict, "message": message})]
        )

    item = ReviewItem.new(VANISHING_GRADIENT, START)
    coach = ReviewCoach(FunctionModel(grade))
    result = await coach.answer(item, answer, START, assisted=assisted)

    assert result.feedback.verdict == verdict
    assert result.feedback.message == message
    assert result.assisted is assisted
    assert item.attempts == 0
    if expected_rating is None:
        assert result.log is None
        assert result.item is item
    else:
        assert result.log is not None
        assert result.log.rating == expected_rating
        assert result.item.attempts == 1
        assert result.item.card.due > START


async def test_reveal_enrolls_one_concept_and_the_next_wording_uses_its_history():
    shown_questions = []

    def grade(messages, info):
        request = messages[-1]
        prompt = next(
            part for part in request.parts if isinstance(part, UserPromptPart)
        )
        shown_questions.append(json.loads(prompt.content)["question"])
        output = info.output_tools[0]
        return ModelResponse(
            parts=[
                ToolCallPart(output.name, {"verdict": "correct", "message": "Correct."})
            ]
        )

    coach = ReviewCoach(FunctionModel(grade))
    item = ReviewItem.new(VANISHING_GRADIENT, START)
    unseen = ReviewItem.new(replace(VANISHING_GRADIENT, id="unseen"), START)
    upcoming = coach.reveal(unseen, START + timedelta(minutes=5)).item
    result = coach.reveal(item, START)
    reviewed = result.item

    assert result.feedback.message == VANISHING_GRADIENT.expected_answer
    assert result.log is not None
    assert result.log.rating == Rating.Again
    assert reviewed.question == VANISHING_GRADIENT.variants[0]
    assert reviewed.card.card_id == item.card.card_id
    assert reviewed.concept.id == item.concept.id
    items = [reviewed, unseen, upcoming]
    assert due_items(items, START) == []
    assert due_items(items, reviewed.card.due) == [reviewed]
    assert due_items(items, upcoming.card.due) == [reviewed, upcoming]

    assert shown_questions == []
    recalled = await coach.answer(
        reviewed, "It decays exponentially.", reviewed.card.due
    )
    assert shown_questions == [VANISHING_GRADIENT.variants[0]]
    assert recalled.item.attempts == 2
    assert recalled.item.card.card_id == item.card.card_id
    assert recalled.item.card.due > reviewed.card.due
    assert due_items([recalled.item, unseen, upcoming], reviewed.card.due) == []
