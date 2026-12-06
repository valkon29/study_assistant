from datetime import date
from typing import Annotated, Self

from pydantic import BaseModel, Field, HttpUrl, StringConstraints, model_validator

OptionText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
]


class Quiz(BaseModel):
    question: str = Field(min_length=1, max_length=600)
    options: list[OptionText] = Field(min_length=2, max_length=4)
    correct_option: int = Field(ge=0)
    explanation: str = Field(min_length=1, max_length=1500)
    source_url: HttpUrl | None = None

    @model_validator(mode="after")
    def validate_options(self) -> Self:
        if self.correct_option >= len(self.options):
            raise ValueError("Correct option must refer to one of the choices")
        if len({option.casefold() for option in self.options}) != len(self.options):
            raise ValueError("Choices must be different")
        return self


class StudySession(BaseModel):
    id: int
    chat_id: int
    goal: str
    deadline: date
    quiz: Quiz
    selected_option: int | None

    @property
    def answered_correctly(self) -> bool:
        return self.selected_option == self.quiz.correct_option
