"""Persist verification results, archival state and diagnosis revisions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_verification_history"
down_revision = "0004_work_order_planned_start"
branch_labels = None
depends_on = None

json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.add_column(
        "work_orders",
        sa.Column("verification_items", json_type, nullable=False, server_default="[]"),
    )
    for name in ("return_reason", "cancel_reason"):
        op.add_column("work_orders", sa.Column(name, sa.String(500), nullable=True))
    op.add_column(
        "work_orders",
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "diagnosis_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "diagnosis_id",
            sa.Uuid(),
            sa.ForeignKey("diagnoses.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("snapshot", json_type, nullable=False),
        sa.Column(
            "created_by",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "diagnosis_id", "version", name="uq_diagnosis_versions_number"
        ),
        sa.CheckConstraint("version >= 1", name="ck_diagnosis_versions_positive"),
    )


def downgrade() -> None:
    op.drop_table("diagnosis_versions")
    for name in ("archived_at", "cancel_reason", "return_reason", "verification_items"):
        op.drop_column("work_orders", name)
