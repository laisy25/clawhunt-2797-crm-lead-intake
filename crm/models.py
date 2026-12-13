"""CRM 线索模型。业务表统一带 id/org_id/site_id/created_at/created_by/updated_at/deleted_at。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Index,
    SmallInteger,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .constants import LEAD_STATUSES


class Base(DeclarativeBase):
    pass


_STATUS_SQL = ", ".join(f"'{status}'" for status in LEAD_STATUSES)


class Lead(Base):
    """``crm_lead``：手工录入与外部渠道入库共用同一张表。

    ``updated_at`` 同时是乐观锁令牌（PATCH 必须回传）；``deleted_at`` 非空即软删除。
    ``status / owner_user_id / assigned_at / follow_up_due_at`` 只能由状态流转工单写，
    本单的 PATCH 拒绝修改（见 ``constants.IMMUTABLE_PATCH_FIELDS``）。
    """

    __tablename__ = "crm_lead"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)

    source: Mapped[str] = mapped_column(String(32), nullable=False)
    source_detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    company_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    contact_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    mobile: Mapped[str | None] = mapped_column(String(32), nullable=True)
    demand_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    initial_score: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)

    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'new'")
    )
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    assigned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    follow_up_due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # 内部入库审计：幂等键与调用方服务（不对外输出，只用于排查"这条线索怎么来的"）
    intake_idempotency_key: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    intake_caller: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint(f"status IN ({_STATUS_SQL})", name="ck_crm_lead_status"),
        CheckConstraint(
            "initial_score IS NULL OR (initial_score >= 0 AND initial_score <= 100)",
            name="ck_crm_lead_initial_score_range",
        ),
        CheckConstraint(
            "length(btrim(source)) > 0", name="ck_crm_lead_source_not_blank"
        ),
        Index("ix_crm_lead_org_status_created", "org_id", "status", "created_at"),
        Index("ix_crm_lead_org_updated", "org_id", "updated_at"),
    )
