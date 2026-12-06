from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

RatingName = Literal["Again", "Hard", "Good", "Easy"]
Outcome = Literal["recalled", "assisted", "missed"]


class ReviewModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AnswerFeedback(ReviewModel):
    verdict: Literal["correct", "incorrect", "clarify"]
    message: str = Field(min_length=1, max_length=1000)


class CardDraft(ReviewModel):
    concept_key: str
    chunk_id: UUID
    question: str = Field(min_length=1, max_length=600)
    variant: str | None = Field(default=None, min_length=1, max_length=600)
    answer: str = Field(min_length=1, max_length=800)
    criterion: str = Field(min_length=1, max_length=800)
    misconception: str = Field(min_length=1, max_length=500)
    hint: str = Field(min_length=1, max_length=400)
    alternatives: list[str] = Field(min_length=2, max_length=4)


class CardDrafts(ReviewModel):
    cards: list[CardDraft] = Field(max_length=3)


class SchedulerCard(ReviewModel):
    cardId: UUID
    dueAt: AwareDatetime
    lastReviewAt: AwareDatetime
    stability: float = Field(gt=0)
    stabilityFast: float = Field(gt=0)
    difficulty: float = Field(ge=1, le=10)
    state: int
    scheduleStatus: Literal["learning", "review"]
    reps: int = Field(gt=0)
    lapses: int = Field(ge=0)
    scheduledDays: float = Field(ge=0)
    learningStep: int | None = None


class ScheduledReview(ReviewModel):
    algorithm: Literal["FSRS-7"]
    libraryVersion: Literal["6.0.1"]
    desiredRetention: Literal[0.9]
    card: SchedulerCard


class ReviewCard(CardDraft):
    id: UUID = Field(default_factory=uuid4)
    lesson_id: UUID
    source_hash: str
    schedule: ScheduledReview | None = None
    suspended: bool = False
    report: Literal["known", "problem"] | None = None

    @property
    def prompt(self) -> str:
        if self.variant and self.schedule and self.schedule.card.reps % 2:
            return self.variant
        return self.question


class PendingReview(ReviewModel):
    rating: RatingName
    outcome: Outcome
    reviewed_at: AwareDatetime
    feedback: str
    answer: str = ""
    mode: Literal["model", "self", "reveal"]


class ReviewAttempt(PendingReview):
    id: UUID
    card_id: UUID
    session_id: UUID
    request_key: str
    schedule: ScheduledReview


class ReviewSession(ReviewModel):
    id: UUID = Field(default_factory=uuid4)
    queue: list[UUID]
    total: int
    size: int
    active: bool = True
    prompt_id: UUID = Field(default_factory=uuid4)
    helped: bool = False
    choices: bool = False
    clarification: tuple[str, str] | None = None
    judgment: PendingReview | None = None
    self_grade: tuple[str, datetime] | None = None
    pending: PendingReview | None = None

    def advance(self) -> None:
        self.queue.pop(0)
        self.prompt_id = uuid4()
        self.helped = self.choices = False
        self.clarification = self.judgment = self.self_grade = self.pending = None
        self.active = False


class PracticeQuestion(ReviewModel):
    prompt: str = Field(min_length=1, max_length=700)
    criterion: str = Field(min_length=1, max_length=1000)
    chunk_ids: list[UUID] = Field(min_length=1, max_length=4)
    concept_keys: list[str] = Field(min_length=1, max_length=4)


class PracticeFeedback(ReviewModel):
    feedback: str = Field(min_length=1, max_length=1000)
    missed_concept_keys: list[str] = Field(default_factory=list, max_length=4)
    clarification: str | None = Field(default=None, min_length=1, max_length=500)


class PracticeState(ReviewModel):
    id: UUID = Field(default_factory=uuid4)
    question: PracticeQuestion
    lesson_id: UUID
    goal_revision: int
    result: PracticeFeedback | None = None
    clarification: tuple[str, str] | None = None


class ReviewState(ReviewModel):
    cards: dict[UUID, ReviewCard] = Field(default_factory=dict)
    session: ReviewSession | None = None
    practice: PracticeState | None = None
