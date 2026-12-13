"""线索 service：手工 CRUD 与内部入库的全部业务规则都在这里，路由只做参数绑定。

约定：

- 写接口在返回前**显式** ``session.commit()``，不依赖 FastAPI ``yield`` 收尾；
- 所有查询都带 ``org_id`` + ``deleted_at IS NULL``，别的 org 一律 404（不泄露存在性）；
- 时间戳一律 UTC；乐观锁令牌就是 ``updated_at``；
- 日期只做有界推进（``clock.bump_after``），不做无边界加法。
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import UTC
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..clock import bump_after, now_utc
from ..constants import (
    DEFAULT_MANUAL_SOURCE,
    DELETABLE_STATUSES,
    FIELD_LIMITS,
    IMMUTABLE_PATCH_FIELDS,
    INTAKE_SOURCES,
    PROTECTED_PATCH_FIELDS,
)
from ..errors import (
    ApiError,
    IdempotencyKeyInvalid,
    IdempotencyKeyMissing,
    IdempotencyKeyReused,
    ImmutableField,
    IntakeSourceInvalid,
    InvalidLeadId,
    LeadNotDeletable,
    LeadNotFound,
    LeadVersionConflict,
    MissingUpdatedAt,
    UnknownField,
    ValidationFailed,
)
from ..iam import Principal
from ..models import Lead
from ..redis_store import IdempotencyStore
from ..schemas import LeadCreate, LeadIntake, LeadPatch

logger = logging.getLogger("crm.leads")

IDEMPOTENCY_KEY_MAX_LENGTH = 200


# --------------------------------------------------------------------------
# 参数解析
# --------------------------------------------------------------------------
def parse_lead_id(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(raw).strip())
    except (ValueError, AttributeError, TypeError):
        raise InvalidLeadId(str(raw)) from None


def validate_idempotency_key(raw: str | None) -> str:
    """intake 的 Idempotency-Key：必填、<=200 字符、不含控制字符。

    长度在落库前就拒绝：``crm_lead.intake_idempotency_key`` 是 VARCHAR(200)，
    不挡住就会变成数据库 500。
    """
    if raw is None or not raw.strip():
        raise IdempotencyKeyMissing()
    key = raw.strip()
    if len(key) > IDEMPOTENCY_KEY_MAX_LENGTH:
        raise IdempotencyKeyInvalid(
            f"长度 {len(key)} 超过 {IDEMPOTENCY_KEY_MAX_LENGTH}"
        )
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in key):
        raise IdempotencyKeyInvalid("包含控制字符")
    return key


def payload_fingerprint(payload: LeadIntake) -> str:
    """请求内容指纹：同一 key 下内容变了要 409，而不是把 A 的线索返回给 B 的请求。"""
    data: dict[str, Any] = {
        "source": payload.source.strip().lower(),
        "source_detail": payload.source_detail,
        "company_name": payload.company_name,
        "contact_name": payload.contact_name,
        "mobile": payload.mobile,
        "demand_summary": payload.demand_summary,
        "initial_score": payload.initial_score,
    }
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# 查询
# --------------------------------------------------------------------------
def _active_lead(
    session: Session, lead_id: uuid.UUID, org_id: uuid.UUID, *, for_update: bool = False
) -> Lead:
    stmt = select(Lead).where(
        Lead.id == lead_id,
        Lead.org_id == org_id,
        Lead.deleted_at.is_(None),
    )
    if for_update:
        stmt = stmt.with_for_update()
    lead = session.execute(stmt).scalar_one_or_none()
    if lead is None:
        raise LeadNotFound(str(lead_id))
    return lead


def get_lead(session: Session, principal: Principal, lead_id: uuid.UUID) -> Lead:
    return _active_lead(session, lead_id, principal.org_id)


# --------------------------------------------------------------------------
# 写
# --------------------------------------------------------------------------
def _normalize_source(source: str | None) -> str:
    return _normalized_source(source or DEFAULT_MANUAL_SOURCE)


def _normalized_source(source: str) -> str:
    """strip + lower 后再量一次长度，避免 Unicode 大写折叠后撑破 VARCHAR(32)。"""
    value = source.strip().lower()
    limit = FIELD_LIMITS["source"]
    if len(value) > limit:
        raise ValidationFailed(
            [
                {
                    "field": "body.source",
                    "reason": f"source 归一化后长度为 {len(value)}，超过列宽 {limit}",
                    "type": "value_error",
                }
            ]
        )
    return value


def create_lead(session: Session, principal: Principal, payload: LeadCreate) -> Lead:
    now = now_utc()
    lead = Lead(
        org_id=principal.org_id,
        site_id=principal.site_id,
        source=_normalize_source(payload.source),
        source_detail=payload.source_detail,
        company_name=payload.company_name,
        contact_name=payload.contact_name,
        mobile=payload.mobile,
        demand_summary=payload.demand_summary,
        initial_score=payload.initial_score,
        status="new",
        created_at=now,
        created_by=principal.actor_id,
        updated_at=now,
        updated_by=principal.actor_id,
    )
    session.add(lead)
    session.commit()
    return lead


def _reject_forbidden_patch_fields(payload: LeadPatch) -> None:
    extras = payload.extra_fields
    immutable = sorted(extras & (set(IMMUTABLE_PATCH_FIELDS) | set(PROTECTED_PATCH_FIELDS)))
    if immutable:
        raise ImmutableField(immutable)
    unknown = sorted(extras - set(immutable))
    if unknown:
        raise UnknownField(unknown)


def patch_lead(
    session: Session, principal: Principal, lead_id: uuid.UUID, payload: LeadPatch
) -> Lead:
    _reject_forbidden_patch_fields(payload)
    if payload.updated_at is None:
        raise MissingUpdatedAt()
    if not payload.provided_fields:
        raise ApiError(
            422,
            "CRM_LEAD_PATCH_EMPTY",
            "PATCH 至少要带一个可修改字段（updated_at 只是版本令牌）",
            details={"patchable_fields": sorted(_PATCHABLE_FIELDS)},
        )

    try:
        expected = payload.updated_at.astimezone(UTC)
    except (OverflowError, ValueError):
        # 带偏移量的极端时间（如 0001-01-01+14:00）转到 UTC 会越界；
        # schema 已挡一层，这里再兜一层，保证不会变成 500。
        raise ValidationFailed(
            [
                {
                    "field": "body.updated_at",
                    "reason": "时间超出 UTC 可表示范围",
                    "type": "value_error",
                }
            ]
        ) from None
    lead = _active_lead(session, lead_id, principal.org_id, for_update=True)
    current = lead.updated_at.astimezone(UTC)
    if current != expected:
        # 行锁在事务结束/回滚时释放；这里不写任何东西，直接回滚。
        session.rollback()
        raise LeadVersionConflict(expected, current)

    for field in payload.provided_fields:
        value = getattr(payload, field)
        if field == "source":
            value = _normalized_source(value or "")
        setattr(lead, field, value)

    lead.updated_at = bump_after(lead.updated_at)
    lead.updated_by = principal.actor_id
    session.commit()
    return lead


_PATCHABLE_FIELDS = {
    "source",
    "source_detail",
    "company_name",
    "contact_name",
    "mobile",
    "demand_summary",
    "initial_score",
}


def delete_lead(session: Session, principal: Principal, lead_id: uuid.UUID) -> Lead:
    lead = _active_lead(session, lead_id, principal.org_id, for_update=True)
    if lead.status not in DELETABLE_STATUSES:
        session.rollback()
        raise LeadNotDeletable(lead.status, sorted(DELETABLE_STATUSES))
    lead.deleted_at = now_utc()
    lead.deleted_by = principal.actor_id
    session.commit()
    return lead


# --------------------------------------------------------------------------
# 内部入库（官网表单 / 小程序 / 活动报名 / 合作方）
# --------------------------------------------------------------------------
def _get_or_create_intake(
    session: Session,
    principal: Principal,
    payload: LeadIntake,
    key: str,
    store: IdempotencyStore,
    fingerprint: str,
) -> tuple[Lead, bool]:
    org = str(principal.org_id)
    for _attempt in range(2):
        record = store.claim(key, org, fingerprint)
        if record.state == "claimed":
            break
        if record.fingerprint != fingerprint:
            raise IdempotencyKeyReused(record.fingerprint)
        try:
            lead = session.get(Lead, uuid.UUID(record.lead_id))
        except (ValueError, TypeError):  # pragma: no cover - 记录损坏
            lead = None
        if lead is not None and lead.deleted_at is None and str(lead.org_id) == org:
            return lead, True
        # 首次创建的线索已被软删/丢失：释放占位后按新请求重建，避免重放返回 404。
        store.release(key, org)
    else:  # pragma: no cover - 两次都没抢到且没有可用记录
        raise ApiError(409, "CRM_INTAKE_IN_PROGRESS", "同一幂等键的请求仍在处理中")

    try:
        lead = Lead(
            org_id=principal.org_id,
            site_id=principal.site_id,
            source=payload.source.strip().lower(),
            source_detail=payload.source_detail,
            company_name=payload.company_name,
            contact_name=payload.contact_name,
            mobile=payload.mobile,
            demand_summary=payload.demand_summary,
            initial_score=payload.initial_score,
            status="new",
            intake_idempotency_key=key,
            intake_caller=principal.caller_service,
            created_at=now_utc(),
            created_by=principal.actor_id,
            updated_at=now_utc(),
            updated_by=principal.actor_id,
        )
        session.add(lead)
        session.commit()
    except Exception:
        session.rollback()
        store.release(key, org)
        raise
    store.finalize(key, org, str(lead.id), fingerprint)
    return lead, False


def intake_lead(
    session: Session,
    principal: Principal,
    payload: LeadIntake,
    raw_key: str | None,
    store: IdempotencyStore,
) -> tuple[Lead, bool]:
    source = payload.source.strip().lower()
    if source not in INTAKE_SOURCES:
        raise IntakeSourceInvalid(source, INTAKE_SOURCES)
    key = validate_idempotency_key(raw_key)
    fingerprint = payload_fingerprint(payload)
    return _get_or_create_intake(session, principal, payload, key, store, fingerprint)
