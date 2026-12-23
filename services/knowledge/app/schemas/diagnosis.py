from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.chat import (
    MAX_ANSWER_LENGTH,
    MAX_DEVICE_ID_LENGTH,
    MAX_QUESTION_LENGTH,
    Conflict,
    Statement,
    VerificationSuggestion,
)
from app.schemas.document import MAX_VERSION_LENGTH, Evidence

GuidedStatus = Literal[
    "ok",
    "no_answer",
    "model_unavailable",
    "needs_input",
    "needs_verification",
    "device_not_found",
    "device_unauthorized",
    "device_unavailable",
    "device_mismatch",
    "no_knowledge",
    "model_mismatch",
]

AnswerType = Literal["text", "number", "single_choice", "boolean"]
AnswerValue = str | int | float | bool | list[str]


class FollowUpQuestion(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    prompt: str = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=1, max_length=500)
    answer_type: AnswerType
    required: bool = True
    options: list[str] = Field(default_factory=list, max_length=20)


class FollowUpAnswer(BaseModel):
    question_id: str = Field(min_length=1, max_length=100)
    value: AnswerValue


class NewMeasurement(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    value: float
    unit: str | None = Field(default=None, max_length=32)

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能为空白字符")
        return value.strip()

    @field_validator("value")
    @classmethod
    def _value_is_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("必须为有限数")
        return value


class GuidedInputSnapshot(BaseModel):
    question: str
    sampled_at: str | None = None
    measurement_point: str | None = None
    operating_mode: str | None = None
    answers: dict[str, AnswerValue] = Field(default_factory=dict)
    new_measurements: list[NewMeasurement] = Field(default_factory=list)


class GuidedDiagnosisRequest(BaseModel):
    preliminary: bool = False
    device_id: str = Field(min_length=1, max_length=MAX_DEVICE_ID_LENGTH)
    question: str = Field(min_length=1, max_length=MAX_QUESTION_LENGTH)
    equipment_model: str | None = Field(default=None, max_length=100)
    version: str | None = Field(default=None, max_length=MAX_VERSION_LENGTH)
    sampled_at: str | None = Field(default=None, max_length=100)
    measurement_point: str | None = Field(default=None, max_length=200)
    operating_mode: str | None = Field(default=None, max_length=100)
    answers: list[FollowUpAnswer] = Field(default_factory=list, max_length=20)
    new_measurements: list[NewMeasurement] = Field(
        default_factory=list, max_length=20
    )
    parent_analysis_id: str | None = Field(default=None, max_length=100)
    revision: int = Field(default=1, ge=1, le=1000)

    @field_validator("device_id", "question")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能为空白字符")
        return value

    @field_validator("version", "parent_analysis_id")
    @classmethod
    def _optional_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("不能为空白字符")
        return value


class GuidedDiagnosisResponse(BaseModel):
    device_id: str
    analysis_id: str
    parent_analysis_id: str | None = None
    revision: int = 1
    status: GuidedStatus
    answer: str = Field(default="", max_length=MAX_ANSWER_LENGTH)
    summary: str = Field(default="", max_length=MAX_ANSWER_LENGTH)
    questions: list[FollowUpQuestion] = Field(default_factory=list)
    answered_questions: list[FollowUpAnswer] = Field(default_factory=list)
    statements: list[Statement] = Field(default_factory=list)
    sources: list[Evidence] = Field(default_factory=list)
    conflicts: list[Conflict] = Field(default_factory=list)
    verification_suggestions: list[VerificationSuggestion] = Field(
        default_factory=list
    )
    evidence_snapshot: list[Evidence] = Field(default_factory=list)
    input_snapshot: GuidedInputSnapshot
    is_mock: bool
    device_source: str = "static"
    is_demo: bool = True
    model_provider: str = "unknown"
    model_name: str = "unknown"
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
