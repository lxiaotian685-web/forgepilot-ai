from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.maintenance import JsonType


class DiagnosisVersion(Base):
    """Append-only snapshots. Version n always follows n - 1 in the same diagnosis."""

    __tablename__ = "diagnosis_versions"
    __table_args__ = (
        UniqueConstraint(
            "diagnosis_id", "version", name="uq_diagnosis_versions_number"
        ),
        CheckConstraint("version >= 1", name="ck_diagnosis_versions_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT")
    )
    diagnosis_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("diagnoses.id", ondelete="RESTRICT")
    )
    version: Mapped[int]
    snapshot: Mapped[dict] = mapped_column(JsonType)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
