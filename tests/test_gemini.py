import json
from functools import partial

import httpx
import pytest
from pydantic_ai.providers.google import GoogleProvider
from study_assistant.__main__ import configured_model
from study_assistant.quiz import QuizGenerator


@pytest.mark.parametrize(
    ("override", "model_name"),
    [
        ("", "gemma-4-31b-it"),
        ("google:gemma-4-26b-a4b-it", "gemma-4-26b-a4b-it"),
    ],
)
async def test_gemini_generates_quiz_through_the_direct_api(
    monkeypatch, override, model_name
):
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GOOGLE_API_KEY", "other-google-key")
    monkeypatch.setenv("LLM_MODEL", override)

    def generate(request):
        assert request.method == "POST"
        assert request.url.host == "generativelanguage.googleapis.com"
        assert request.url.path == f"/v1/models/{model_name}:generateContent"
        assert request.headers["x-goog-api-key"] == "test-gemini-key"
        payload = json.loads(request.content)
        assert payload["contents"][0]["parts"][0]["text"] == "Learn Python lists"
        output_tool = payload["tools"][0]["functionDeclarations"][0]["name"]
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {
                                    "functionCall": {
                                        "name": output_tool,
                                        "args": {
                                            "question": "Which method adds a list item?",
                                            "options": ["append", "pop"],
                                            "correct_option": 0,
                                            "explanation": "append adds one item.",
                                        },
                                    }
                                }
                            ],
                        },
                        "finishReason": "STOP",
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(generate)) as client:
        monkeypatch.setattr(
            "study_assistant.__main__.GoogleProvider",
            partial(GoogleProvider, http_client=client),
        )
        quiz = await QuizGenerator(configured_model()).generate("Learn Python lists")

    assert quiz.question == "Which method adds a list item?"
    assert quiz.options[quiz.correct_option] == "append"


def test_empty_configuration_uses_sample_mode(monkeypatch):
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert configured_model() is None


def test_explicit_provider_takes_precedence_over_gemini_key(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "openai:gpt-5.6-luna")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    assert configured_model() == "openai:gpt-5.6-luna"


def test_explicit_google_model_requires_a_gemini_key(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "google:gemma-4-31b-it")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        configured_model()
