"""Pydantic v2 schema。请求走严格校验：未知字段拒绝、长度/范围有界、时间必须带时区。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .constants import FIELD_LIMITS

_MOBILE_PATTERN = r"^\+?[0-9][0-9 ()\-]{3,30}$"


def _check_storable_text(value: str) -> str | None:
    """拒绝 PostgreSQL 存不进去的文本，空串按未填处理。

    - NUL（``\\x00``）是 PostgreSQL text 的硬限制，放过去会在 INSERT 时抛
      ``psycopg.DataError``，最终变成 500；
    - 孤立代理项（如 JSON 里的 ``\\ud800``）无法编码成 UTF-8，同样会在落库时炸；
    - 全空白字符串 strip 后为空，按"未填"存 null，而不是存一个空串。
    """
    if "\x00" in value:
        raise ValueError("不允许 NUL (0x00) 字符")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("包含无法编码为 UTF-8 的 Unicode 字符") from None
    if value == "":
        return None
    return value


class _TextGuard(BaseModel):
    """所有声明字段的文本安全底线（``extra`` 字段由 service 单独拒绝，不落库）。"""

    @field_validator("*", mode="after")
    @classmethod
    def _storable_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            return _check_storable_text(value)
        return value


class _Strict(_TextGuard):
    """统一：去掉首尾空白、拒绝未知字段。

    未知字段直接 422 而不是静默丢弃——静默丢弃会让调用方以为写成功了，
    等到报表对不上才发现字段名拼错。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("source", mode="after", check_fields=False)
    @classmethod
    def _normalize_source(cls, value: str | None) -> str | None:
        """归一化后仍要满足列宽。

        ``str.lower()`` 不保证长度不变（例如 ``"İ".lower()`` 是 2 个字符），
        只在 Pydantic 里校验原始长度会把 VARCHAR(32) 的溢出留到数据库，变成 500。
        """
        if value is None:
            return None
        normalized = value.strip().lower()
        limit = FIELD_LIMITS["source"]
        if len(normalized) > limit:
            raise ValueError(
                f"source 归一化后长度为 {len(normalized)}，超过列宽 {limit}"
            )
        return normalized


class LeadCreate(_Strict):
    """``POST /api/crm/leads``（工作人员手工新建）。

    工单把字段都列为可选；本实现不替调用方编造公司信息，只校验"给了就得像样"：
    空串会被 strip 后按未填处理，长度/格式/范围超界一律 422。
    """

    source: str | None = Field(default=None, min_length=1, max_length=FIELD_LIMITS["source"])
    source_detail: str | None = Field(default=None, max_length=FIELD_LIMITS["source_detail"])
    company_name: str | None = Field(default=None, max_length=FIELD_LIMITS["company_name"])
    contact_name: str | None = Field(default=None, max_length=FIELD_LIMITS["contact_name"])
    mobile: str | None = Field(
        default=None, max_length=FIELD_LIMITS["mobile"], pattern=_MOBILE_PATTERN
    )
    demand_summary: str | None = Field(
        default=None, max_length=FIELD_LIMITS["demand_summary"]
    )
    initial_score: int | None = Field(default=None, ge=0, le=100)


class LeadIntake(_Strict):
    """``POST /api/crm/leads/intake``（官网表单 / 小程序 / 活动报名 / 合作方调用）。

    ``source`` 必填，取值由 service 校验（要回传 allowed_sources，所以不用 Enum 的
    默认报错结构）。
    """

    source: str = Field(min_length=1, max_length=FIELD_LIMITS["source"])
    source_detail: str | None = Field(default=None, max_length=FIELD_LIMITS["source_detail"])
    company_name: str | None = Field(default=None, max_length=FIELD_LIMITS["company_name"])
    contact_name: str | None = Field(default=None, max_length=FIELD_LIMITS["contact_name"])
    mobile: str | None = Field(
        default=None, max_length=FIELD_LIMITS["mobile"], pattern=_MOBILE_PATTERN
    )
    demand_summary: str | None = Field(
        default=None, max_length=FIELD_LIMITS["demand_summary"]
    )
    initial_score: int | None = Field(default=None, ge=0, le=100)


class LeadPatch(_Strict):
    """``PATCH /api/crm/leads/{id}``。

    ``extra="allow"`` 是故意的：需要辨认"传了 status / owner_user_id 等禁改字段"并
    回 422 ``CRM_LEAD_FIELD_IMMUTABLE``，而不是让 Pydantic 直接吞掉或报 unknown。
    ``updated_at`` 必填，就是客户端最后读到的版本（乐观锁令牌）。
    """

    model_config = ConfigDict(extra="allow", str_strip_whitespace=True)

    # 必填由 service 判定（要回 422 CRM_LEAD_UPDATED_AT_REQUIRED 这个稳定错误码，
    # 而不是 Pydantic 的通用 "Field required"）。
    updated_at: AwareDatetime | None = None

    @field_validator("updated_at", mode="after")
    @classmethod
    def _utc_representable(cls, value: datetime | None) -> datetime | None:
        """带偏移量的极端时间转到 UTC 时可能越界（如 0001-01-01+14:00）。

        不在 schema 里挡住，``astimezone(UTC)`` 会抛 ``OverflowError`` 变成 500；
        这类时间不可能等于服务端的任何版本，按 422 拒绝。
        """
        if value is None:
            return None
        try:
            value.astimezone(UTC)
        except (OverflowError, ValueError):
            raise ValueError("时间超出 UTC 可表示范围") from None
        return value

    source: str | None = Field(default=None, min_length=1, max_length=FIELD_LIMITS["source"])
    source_detail: str | None = Field(default=None, max_length=FIELD_LIMITS["source_detail"])
    company_name: str | None = Field(default=None, max_length=FIELD_LIMITS["company_name"])
    contact_name: str | None = Field(default=None, max_length=FIELD_LIMITS["contact_name"])
    mobile: str | None = Field(
        default=None, max_length=FIELD_LIMITS["mobile"], pattern=_MOBILE_PATTERN
    )
    demand_summary: str | None = Field(
        default=None, max_length=FIELD_LIMITS["demand_summary"]
    )
    initial_score: int | None = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def _source_not_null(self) -> "LeadPatch":
        # source 是 NOT NULL 列：显式 null 不能当成"清空"，直接 422。
        if "source" in self.model_fields_set and self.source is None:
            raise ValueError("source 不能为 null")
        return self

    @property
    def provided_fields(self) -> set[str]:
        return {name for name in self.model_fields_set if name != "updated_at"}

    @property
    def extra_fields(self) -> set[str]:
        return set(self.model_extra or {})


class LeadOut(BaseModel):
    """响应体：时间戳统一 ``...Z``（UTC），字段与库内列一一对应（审计键不回显）。"""

    id: str
    org_id: str
    site_id: str | None = None
    source: str
    source_detail: str | None = None
    company_name: str | None = None
    contact_name: str | None = None
    mobile: str | None = None
    demand_summary: str | None = None
    initial_score: int | None = None
    status: str
    owner_user_id: str | None = None
    assigned_at: str | None = None
    follow_up_due_at: str | None = None
    created_at: str
    created_by: str | None = None
    updated_at: str
    updated_by: str | None = None
    deleted_at: str | None = None
    deleted_by: str | None = None


class IntakeOut(BaseModel):
    """intake 响应：工单要求含 ``lead_id`` 与 ``duplicate_hint``（本单固定 null）。"""

    lead_id: str
    duplicate: bool
    duplicate_hint: str | None = None
    lead: LeadOut


class DeleteOut(BaseModel):
    id: str
    status: str
    deleted_at: str
    deleted_by: str | None = None


def iso_utc(value: datetime | None) -> str | None:
    from .errors import iso_utc as _iso

    return _iso(value)


def serialize_lead(lead: Any) -> dict[str, Any]:
    """ORM -> 响应 dict。UUID 一律转字符串，时间戳一律 UTC+Z。"""
    return {
        "id": str(lead.id),
        "org_id": str(lead.org_id),
        "site_id": str(lead.site_id) if lead.site_id else None,
        "source": lead.source,
        "source_detail": lead.source_detail,
        "company_name": lead.company_name,
        "contact_name": lead.contact_name,
        "mobile": lead.mobile,
        "demand_summary": lead.demand_summary,
        "initial_score": lead.initial_score,
        "status": lead.status,
        "owner_user_id": str(lead.owner_user_id) if lead.owner_user_id else None,
        "assigned_at": iso_utc(lead.assigned_at),
        "follow_up_due_at": iso_utc(lead.follow_up_due_at),
        "created_at": iso_utc(lead.created_at),
        "created_by": str(lead.created_by) if lead.created_by else None,
        "updated_at": iso_utc(lead.updated_at),
        "updated_by": str(lead.updated_by) if lead.updated_by else None,
        "deleted_at": iso_utc(lead.deleted_at),
        "deleted_by": str(lead.deleted_by) if lead.deleted_by else None,
    }
