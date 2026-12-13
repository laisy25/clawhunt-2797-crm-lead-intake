"""crm_lead：线索 CRUD 与内部入库的主表

Revision ID: 0001_crm_lead
Revises:
Create Date: 2026-12-13 00:00:00
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0001_crm_lead"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATUSES = (
    "new",
    "assigned",
    "contacted",
    "qualified",
    "proposal",
    "negotiation",
    "won",
    "lost",
    "disqualified",
    "recycled",
)
_STATUS_SQL = ", ".join(f"'{status}'" for status in STATUSES)


def upgrade() -> None:
    op.create_table(
        "crm_lead",
        sa.Column(
            "id",
            sa.Uuid(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("site_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("source_detail", sa.String(length=500), nullable=True),
        sa.Column("company_name", sa.String(length=200), nullable=True),
        sa.Column("contact_name", sa.String(length=100), nullable=True),
        sa.Column("mobile", sa.String(length=32), nullable=True),
        sa.Column("demand_summary", sa.Text(), nullable=True),
        sa.Column("initial_score", sa.SmallInteger(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default=sa.text("'new'"), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("follow_up_due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("intake_idempotency_key", sa.String(length=200), nullable=True),
        sa.Column("intake_caller", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_by", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.Uuid(as_uuid=True), nullable=True),
        sa.CheckConstraint(f"status IN ({_STATUS_SQL})", name="ck_crm_lead_status"),
        sa.CheckConstraint(
            "initial_score IS NULL OR (initial_score >= 0 AND initial_score <= 100)",
            name="ck_crm_lead_initial_score_range",
        ),
        sa.CheckConstraint(
            "length(btrim(source)) > 0", name="ck_crm_lead_source_not_blank"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_crm_lead"),
    )
    op.create_index(
        "ix_crm_lead_org_status_created",
        "crm_lead",
        ["org_id", "status", "created_at"],
    )
    op.create_index(
        "ix_crm_lead_org_updated", "crm_lead", ["org_id", "updated_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_crm_lead_org_updated", table_name="crm_lead")
    op.drop_index("ix_crm_lead_org_status_created", table_name="crm_lead")
    op.drop_table("crm_lead")
