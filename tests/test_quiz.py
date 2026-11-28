import httpx
import pytest
from pydantic import ValidationError
from pydantic_ai.models.test import TestModel
from study_assistant.models import Quiz
from study_assistant.quiz import QuizGenerator


@pytest.mark.parametrize("option", [-1, 2])
def test_quiz_requires_a_valid_correct_option(option):
    with pytest.raises(ValidationError):
        Quiz(
            question="A question?",
            options=["First", "Second"],
            correct_option=option,
            explanation="Because.",
        )


async def test_agent_calls_search_and_preserves_returned_source():
    source_url = "https://example.org/learning"

    def search(request):
        assert request.url.path == "/search"
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "Learning", "url": source_url, "content": "Notes"}
                ]
            },
        )

    model = TestModel(
        call_tools=["search_materials"],
        custom_output_args={
            "question": "What is a way to practice recalling a topic?",
            "options": ["Explain it from memory", "Highlight it"],
            "correct_option": 0,
            "explanation": "Explaining it from memory requires recall.",
            "source_url": source_url,
        },
    )

    async with httpx.AsyncClient(
        base_url="https://api.tavily.com", transport=httpx.MockTransport(search)
    ) as client:
        quiz = await QuizGenerator(model, client).generate("Learn study techniques")

    assert quiz.correct_option == 0
    assert str(quiz.source_url) == source_url
