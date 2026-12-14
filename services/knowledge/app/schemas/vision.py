from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

VisionField = Literal["equipment_model", "alarm_code"]
VisionStatus = Literal["ok", "disabled", "unavailable"]


class VisionCandidate(BaseModel):
    field: VisionField
    value: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, max_length=200)
    requires_confirmation: bool = True


class VisionExtractionResult(BaseModel):
    provider: str
    is_mock: bool = True
    candidates: list[VisionCandidate] = Field(default_factory=list)
    notes: str = ""


class VisionExtractionResponse(BaseModel):
    status: VisionStatus
    provider: str = "disabled"
    is_mock: bool = True
    candidates: list[VisionCandidate] = Field(default_factory=list)
    requires_human_confirmation: bool = True
    notes: str = ""
