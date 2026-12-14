from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


def to_camel(value: str) -> str:
    head, *tail = value.split("_")
    return head + "".join(part.capitalize() for part in tail)


class RequestModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class AlertAcknowledgeRequest(RequestModel):
    note: str | None = Field(default=None, max_length=500)


class AlertCreate(RequestModel):
    device_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=255)
    level: str = Field(default="p2")
    description: str | None = Field(default=None, max_length=2000)
    owner_id: UUID | None = None


class AlertUpdate(RequestModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    level: str | None = None
    description: str | None = Field(default=None, max_length=2000)
    owner_id: UUID | None = None
    status: str | None = None

    @model_validator(mode="after")
    def _require_one_field(self) -> "AlertUpdate":
        if not self.model_fields_set:
            raise ValueError("至少提供一个可更新字段")
        return self


class LoginRequest(RequestModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=200)
    organization_code: str | None = Field(default=None, max_length=64)


class MemberCreate(RequestModel):
    email: str = Field(min_length=3, max_length=255)
    display_name: str = Field(min_length=1, max_length=100)
    role: str = Field(default="viewer")
    initial_password: str | None = Field(default=None, min_length=8, max_length=200)


class MemberUpdate(RequestModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    role: str | None = None
    status: str | None = None
    reassign_to_user_id: UUID | None = None

    @model_validator(mode="after")
    def _require_one_member_field(self) -> "MemberUpdate":
        if not ({"display_name", "role", "status"} & self.model_fields_set):
            raise ValueError("至少提供姓名、角色或状态中的一个字段")
        return self


class DeviceImportRow(RequestModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    type: str = Field(min_length=1, max_length=120)
    plant: str = Field(min_length=1, max_length=200)
    location: str = Field(min_length=1, max_length=255)


class DeviceImportRequest(RequestModel):
    items: list[DeviceImportRow] = Field(min_length=1, max_length=100)


class DiagnosisAnalysis(RequestModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2000)
    conclusion: str = Field(min_length=1, max_length=5000)
    risk_level: str = Field(default="low")
    confidence: float | None = Field(default=None, ge=0, le=100)
    model_source: str | None = Field(default=None, max_length=120)
    evidence: dict | list | None = None
    inputs: dict = Field(default_factory=dict)
    evidence_ids: list[str] = Field(default_factory=list, max_length=200)
    analysis: dict = Field(default_factory=dict)

    @field_validator("question", "conclusion")
    @classmethod
    def _require_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("问题与结论不能为空白")
        return value

    @field_validator("evidence_ids")
    @classmethod
    def _validate_evidence_ids(cls, values: list[str]) -> list[str]:
        if any(not value.strip() or len(value) > 512 for value in values):
            raise ValueError("证据标识不能为空或超过 512 个字符")
        return list(dict.fromkeys(values))


class DiagnosisCreate(DiagnosisAnalysis):
    device_id: str = Field(min_length=1)
    alert_id: str | None = None


class DiagnosisVersionCreate(DiagnosisAnalysis):
    parent_version: int = Field(ge=1, strict=True)


AttachmentRef = Annotated[
    str,
    Field(
        pattern=(
            r"^(?:ATT-[A-Za-z0-9][A-Za-z0-9_-]{0,59}|"
            r"[A-Fa-f0-9]{8}-(?:[A-Fa-f0-9]{4}-){3}[A-Fa-f0-9]{12})$"
        ),
    ),
]


class WorkOrderVerificationItem(RequestModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=255)
    result: str | None = Field(default=None, min_length=1, max_length=500)
    measured_value: float | None = Field(default=None, strict=True, allow_inf_nan=False)
    unit: str | None = Field(default=None, min_length=1, max_length=32)
    attachment_refs: list[AttachmentRef] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def _validate_measurement(self) -> "WorkOrderVerificationItem":
        if (self.measured_value is None) != (self.unit is None):
            raise ValueError("实测值与单位必须同时填写")
        if len(set(self.attachment_refs)) != len(self.attachment_refs):
            raise ValueError("附件标识不能重复")
        return self


def _unique_verification_items(
    items: list[WorkOrderVerificationItem],
) -> list[WorkOrderVerificationItem]:
    if len({item.name for item in items}) != len(items):
        raise ValueError("核验项名称不能重复")
    return items


VerificationItems = Annotated[
    list[WorkOrderVerificationItem],
    Field(max_length=50),
    AfterValidator(_unique_verification_items),
]


def serialize_verification_items(items: VerificationItems) -> list[dict]:
    return [item.model_dump(by_alias=True, exclude_none=True) for item in items]


class DiagnosisConfirm(RequestModel):
    expected_version: int | None = Field(default=None, ge=1, strict=True)
    verification_items: VerificationItems = Field(default_factory=list)
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    priority: str | None = None
    owner_id: UUID | None = None
    planned_start_at: datetime | None = None
    due_at: datetime | None = None
    note: str | None = Field(default=None, max_length=500)


class DeviceParameterCreate(RequestModel):
    name: str = Field(min_length=1, max_length=120)
    value: float
    unit: str | None = Field(default=None, max_length=32)
    source: str = Field(default="sensor")
    source_ref: str | None = Field(default=None, max_length=255)
    is_authoritative: bool | None = None
    recorded_at: datetime | None = None

    @field_validator("recorded_at")
    @classmethod
    def _normalize_time(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is not None:
            return value.astimezone(timezone.utc)
        return value


INSPECTION_UNITS = {
    "temperature": "°C",
    "vibration": "mm/s",
    "pressure": "MPa",
    "load_rate": "%",
    "operating_current": "A",
    "spindle_vibration": "mm/s",
    "spindle_temperature": "°C",
    "coolant_temperature": "°C",
    "bearing_temperature": "°C",
    "motor_temperature": "°C",
    "gearbox_temperature": "°C",
    "outlet_pressure": "MPa",
    "motor_current": "A",
    "positioning_deviation": "mm",
    "chain_speed": "m/s",
    "rated_power": "kW",
    "rated_pressure": "MPa",
}


class InspectionItem(RequestModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    value: Decimal = Field(
        allow_inf_nan=False, max_digits=18, decimal_places=6
    )
    unit: str | None = Field(default=None, max_length=32)

    @model_validator(mode="after")
    def _validate_metric_unit(self) -> "InspectionItem":
        expected = INSPECTION_UNITS.get(self.name)
        if expected is not None and self.unit != expected:
            raise ValueError(f"指标 {self.name} 的单位必须为 {expected}")
        return self


class DeviceParameterBatchCreate(RequestModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    recorded_at: AwareDatetime
    source_ref: str = Field(min_length=1, max_length=255)
    items: list[InspectionItem] = Field(min_length=1, max_length=100)

    @field_validator("recorded_at")
    @classmethod
    def _normalize_time(cls, value: datetime) -> datetime:
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def _unique_names(self) -> "DeviceParameterBatchCreate":
        names = [item.name for item in self.items]
        if len(names) != len(set(names)):
            raise ValueError("同一次巡检不能重复填写同一指标")
        return self


class DeviceParameterCorrection(RequestModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    value: Decimal = Field(allow_inf_nan=False, max_digits=18, decimal_places=6)
    reason: str = Field(min_length=1, max_length=500)


class DeviceParameterUpdate(RequestModel):
    value: Decimal | None = Field(
        default=None, allow_inf_nan=False, max_digits=18, decimal_places=6
    )
    reason: str | None = Field(default=None, min_length=1, max_length=500)
    unit: str | None = Field(default=None, max_length=32)
    source: str | None = None
    source_ref: str | None = Field(default=None, max_length=255)
    is_authoritative: bool | None = None
    recorded_at: datetime | None = None

    @field_validator("recorded_at")
    @classmethod
    def _normalize_time(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is not None:
            return value.astimezone(timezone.utc)
        return value

    @model_validator(mode="after")
    def _require_one_field(self) -> "DeviceParameterUpdate":
        if not self.model_fields_set - {"reason"}:
            raise ValueError("至少提供一个可更新字段")
        if self.reason is not None:
            self.reason = self.reason.strip()
            if not self.reason or self.value is None:
                raise ValueError("修正原因不能为空，且须同时提供测点值")
        return self


class WorkOrderCreate(RequestModel):
    title: str = Field(min_length=1, max_length=255)
    device_id: str = Field(min_length=1)
    priority: str | None = None
    description: str | None = Field(default=None, max_length=2000)
    owner_id: UUID | None = None
    planned_start_at: datetime | None = None
    due_at: datetime | None = None
    alert_id: str | None = None
    diagnosis_id: str | None = None
    verification_items: VerificationItems = Field(default_factory=list)


class WorkOrderUpdate(RequestModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    priority: str | None = None
    status: str | None = None
    owner_id: UUID | None = None
    description: str | None = Field(default=None, max_length=2000)
    planned_start_at: datetime | None = None
    due_at: datetime | None = None
    cancel_reason: str | None = Field(default=None, min_length=1, max_length=500)
    return_reason: str | None = Field(default=None, min_length=1, max_length=500)
    archived: bool | None = Field(default=None, strict=True)
    verification_items: VerificationItems | None = None
    root_cause: str | None = Field(default=None, max_length=2000)
    action_taken: str | None = Field(default=None, max_length=2000)
    device_state: str | None = None

    @model_validator(mode="after")
    def _require_one_field(self) -> "WorkOrderUpdate":
        if not self.model_fields_set:
            raise ValueError("至少提供一个可更新字段")
        return self
