"""数据范围与权限：S2-IAM 未就绪时的桩依赖。

约定的请求头（真 IAM 接入时只换本文件的 ``resolve_principal``，路由调用点不动）：

- ``X-Org-Id``（必填，UUID）：数据范围。缺失/空白直接 401，**不默认放行全租户**。
- ``X-Site-Id``（可选，UUID）
- ``X-Actor-Id``（可选，UUID）：操作人，写入 created_by / updated_by / deleted_by。
- ``X-Actor-Permissions``（-）：逗号或空格分隔的权限码；``*`` 表示全权。
- ``X-Caller-Service``（可选）：intake 的服务调用方标识（website/mini_program/...）。

``CRM_IAM_MODE`` 只允许 ``stub``：其它值在 ``load_settings`` 里直接报错，避免桩实现
被误当成真鉴权跑进环境。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from fastapi import Request

from .constants import HEADER_LIMITS
from .errors import (
    AuthContextInvalid,
    AuthContextMissing,
    HeaderTooLong,
    PermissionDenied,
)
from .config import ConfigError


@dataclass(frozen=True)
class Principal:
    org_id: uuid.UUID
    actor_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    permissions: frozenset[str] = field(default_factory=frozenset)
    caller_service: str | None = None

    @property
    def permission_list(self) -> list[str]:
        return sorted(self.permissions)


def _header(request: Request, name: str) -> str | None:
    value = request.headers.get(name)
    if value is None:
        return None
    limit = HEADER_LIMITS.get(name)
    if limit is not None and len(value) > limit:
        raise HeaderTooLong(name, limit, len(value))
    return value


def _parse_uuid(header: str, value: str) -> uuid.UUID:
    text = value.strip()
    if not text:
        raise AuthContextMissing(header)
    try:
        return uuid.UUID(text)
    except (ValueError, AttributeError, TypeError):
        raise AuthContextInvalid(header, "不是合法 UUID", text) from None


def parse_permissions(raw: str | None) -> frozenset[str]:
    """``crm.lead.read, crm.lead.write`` / 空格分隔都接受；空值=无权限。"""
    if not raw:
        return frozenset()
    tokens = {token for token in raw.replace(",", " ").split() if token}
    return frozenset(tokens)


def resolve_principal(request: Request) -> Principal:
    org_raw = _header(request, "X-Org-Id")
    if org_raw is None or not org_raw.strip():
        raise AuthContextMissing("X-Org-Id")
    org_id = _parse_uuid("X-Org-Id", org_raw)

    site_id = None
    site_raw = _header(request, "X-Site-Id")
    if site_raw is not None and site_raw.strip():
        site_id = _parse_uuid("X-Site-Id", site_raw)

    actor_id = None
    actor_raw = _header(request, "X-Actor-Id")
    if actor_raw is not None and actor_raw.strip():
        actor_id = _parse_uuid("X-Actor-Id", actor_raw)

    caller = _header(request, "X-Caller-Service")
    caller_service = caller.strip() if caller and caller.strip() else None

    return Principal(
        org_id=org_id,
        actor_id=actor_id,
        site_id=site_id,
        permissions=parse_permissions(_header(request, "X-Actor-Permissions")),
        caller_service=caller_service,
    )


def get_principal(request: Request) -> Principal:
    """FastAPI 依赖。"""
    try:
        return resolve_principal(request)
    except ConfigError as exc:  # pragma: no cover - 配置错属于部署问题
        raise


def has_permission(principal: Principal, code: str) -> bool:
    return code in principal.permissions or "*" in principal.permissions


def require(principal: Principal, code: str) -> None:
    if not has_permission(principal, code):
        raise PermissionDenied(code, principal.permission_list)
