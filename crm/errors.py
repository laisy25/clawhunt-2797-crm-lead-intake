"""对外错误模型：所有失败响应统一为同一个 JSON 信封。

    {"error": {"code": "CRM_LEAD_NOT_DELETABLE", "message": "...", "details": {...}}}

``code`` 是稳定契约（前端与调用方按它分支），``message`` 只给人看；
``details`` 里放可编程信息（允许值、当前值、冲突时间等）。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("crm.errors")


def iso_utc(value: datetime | None) -> str | None:
    """统一按 UTC + ``Z`` 序列化；不随数据库会话时区变化。"""
    if value is None:
        return None
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def error_body(
    code: str, message: str, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"code": code, "message": message}
    body["details"] = details or {}
    return {"error": body}


class ApiError(Exception):
    """带错误码的业务异常。路由/service 只管抛，渲染交给下面的 handler。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}
        self.headers = headers

    def to_response(self) -> JSONResponse:
        return JSONResponse(
            status_code=self.status_code,
            content=error_body(self.code, self.message, self.details),
            headers=self.headers,
        )


# --------------------------------------------------------------------------
# 具体错误：每个 code 只在这里定义一次，避免文案飘移
# --------------------------------------------------------------------------


class AuthContextMissing(ApiError):
    def __init__(self, header: str) -> None:
        super().__init__(
            401,
            "CRM_AUTH_CONTEXT_MISSING",
            f"缺少数据范围：请求头 {header} 必填（未携带 org 的请求一律拒绝，不默认放行全租户）",
            details={"header": header},
        )


class AuthContextInvalid(ApiError):
    def __init__(self, header: str, reason: str, value: str) -> None:
        super().__init__(
            422,
            "CRM_AUTH_CONTEXT_INVALID",
            f"请求头 {header} 不合法：{reason}",
            details={"header": header, "reason": reason, "value": value[:80]},
        )


class PermissionDenied(ApiError):
    def __init__(self, required: str, actual: list[str]) -> None:
        super().__init__(
            403,
            "CRM_PERMISSION_DENIED",
            f"缺少权限码 {required}",
            details={"required_permission": required, "actual_permissions": actual},
        )


class HeaderTooLong(ApiError):
    def __init__(self, header: str, limit: int, actual: int) -> None:
        super().__init__(
            422,
            "CRM_HEADER_TOO_LONG",
            f"请求头 {header} 超过 {limit} 字符（当前 {actual}）",
            details={"header": header, "max_length": limit, "actual_length": actual},
        )


class ValidationFailed(ApiError):
    """请求体/路径参数校验失败（不使用 FastAPI 默认的 detail 结构）。"""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        first = items[0] if items else {"field": "body", "reason": "不合法"}
        super().__init__(
            422,
            "CRM_VALIDATION_ERROR",
            f"请求参数不合法：{first.get('field')} {first.get('reason')}",
            details={"errors": items},
        )


class LeadNotFound(ApiError):
    def __init__(self, lead_id: str) -> None:
        super().__init__(
            404,
            "CRM_LEAD_NOT_FOUND",
            "线索不存在，或不属于当前组织",
            details={"lead_id": lead_id},
        )


class InvalidLeadId(ApiError):
    def __init__(self, value: str) -> None:
        super().__init__(
            422,
            "CRM_INVALID_LEAD_ID",
            "线索 id 必须是 UUID",
            details={"value": value[:80], "format": "uuid"},
        )


class LeadVersionConflict(ApiError):
    def __init__(self, expected: datetime, current: datetime) -> None:
        super().__init__(
            409,
            "CRM_LEAD_VERSION_CONFLICT",
            "线索已被他人修改（updated_at 不匹配），请重新读取后再提交",
            details={"expected_updated_at": iso_utc(expected), "current_updated_at": iso_utc(current)},
        )


class LeadNotDeletable(ApiError):
    def __init__(self, status: str, allowed: list[str]) -> None:
        super().__init__(
            409,
            "CRM_LEAD_NOT_DELETABLE",
            f"当前状态 {status} 不允许删除，仅 {' / '.join(allowed)} 可删除；请走线索状态流转的关闭流程",
            details={"status": status, "allowed_statuses": allowed},
        )


class ImmutableField(ApiError):
    def __init__(self, fields: list[str]) -> None:
        super().__init__(
            422,
            "CRM_LEAD_FIELD_IMMUTABLE",
            f"字段 {', '.join(fields)} 不能经 PATCH 修改，由线索状态流转工单的分配/跟进接口负责",
            details={"immutable_fields": fields},
        )


class UnknownField(ApiError):
    def __init__(self, fields: list[str]) -> None:
        super().__init__(
            422,
            "CRM_LEAD_FIELD_UNKNOWN",
            f"不认识的字段：{', '.join(fields)}",
            details={"unknown_fields": fields},
        )


class MissingUpdatedAt(ApiError):
    def __init__(self) -> None:
        super().__init__(
            422,
            "CRM_LEAD_UPDATED_AT_REQUIRED",
            "PATCH 必须带 updated_at（客户端最后读到的版本），用于乐观锁",
            details={"required_field": "updated_at"},
        )


class IntakeSourceInvalid(ApiError):
    def __init__(self, actual: str, allowed: tuple[str, ...]) -> None:
        super().__init__(
            422,
            "CRM_INVALID_INTAKE_SOURCE",
            f"intake 的 source 只能是 {' / '.join(allowed)}，当前 {actual!r}",
            details={"allowed_sources": list(allowed), "actual": actual},
        )


class IdempotencyKeyMissing(ApiError):
    def __init__(self) -> None:
        super().__init__(
            422,
            "CRM_IDEMPOTENCY_KEY_REQUIRED",
            "intake 必须带 Idempotency-Key 请求头（24 小时内重复提交返回首次创建的线索）",
            details={"header": "Idempotency-Key"},
        )


class IdempotencyKeyInvalid(ApiError):
    def __init__(self, reason: str) -> None:
        super().__init__(
            422,
            "CRM_IDEMPOTENCY_KEY_INVALID",
            f"Idempotency-Key 不合法：{reason}",
            details={"reason": reason, "max_length": 200},
        )


class IdempotencyKeyReused(ApiError):
    def __init__(self, first_payload_digest: str) -> None:
        super().__init__(
            409,
            "CRM_IDEMPOTENCY_KEY_REUSED",
            "该 Idempotency-Key 已用于另一组请求内容；换一个 key，或按首次提交的内容重放",
            details={"first_payload_digest": first_payload_digest},
        )


class IntakeInProgress(ApiError):
    def __init__(self) -> None:
        super().__init__(
            409,
            "CRM_INTAKE_IN_PROGRESS",
            "同一 Idempotency-Key 的首次请求仍在处理中，请稍后重试",
            details={"retry_after_seconds": 1},
            headers={"Retry-After": "1"},
        )


class IdempotencyUnavailable(ApiError):
    def __init__(self, reason: str) -> None:
        super().__init__(
            503,
            "CRM_IDEMPOTENCY_UNAVAILABLE",
            "幂等存储（Redis）不可用，intake 已拒绝，未写入任何数据；请检查 Redis 后重试",
            details={"reason": reason[:200]},
            headers={"Retry-After": "1"},
        )


# --------------------------------------------------------------------------
# 异常处理器
# --------------------------------------------------------------------------


def _loc_to_field(loc: tuple[Any, ...]) -> str:
    if not loc:
        return "body"
    head = str(loc[0])
    rest = ".".join(str(part) for part in loc[1:])
    if head == "body":
        return f"body.{rest}" if rest else "body"
    if head in {"query", "path", "header", "cookie"}:
        return f"{head}.{rest}" if rest else head
    return ".".join(str(part) for part in loc)


def _validation_items(exc: RequestValidationError) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for error in exc.errors():
        items.append(
            {
                "field": _loc_to_field(tuple(error.get("loc") or ())),
                "reason": str(error.get("msg") or "不合法"),
                "type": str(error.get("type") or "validation_error"),
            }
        )
    return items or [{"field": "body", "reason": "不合法"}]


async def api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
    return exc.to_response()


async def validation_error_handler(
    _: Request, exc: RequestValidationError
) -> JSONResponse:
    return ValidationFailed(_validation_items(exc)).to_response()


async def http_exception_handler(
    _: Request, exc: StarletteHTTPException
) -> JSONResponse:
    code_by_status = {
        404: "CRM_ROUTE_NOT_FOUND",
        405: "CRM_METHOD_NOT_ALLOWED",
        413: "CRM_PAYLOAD_TOO_LARGE",
        429: "CRM_TOO_MANY_REQUESTS",
    }
    status = exc.status_code
    detail = exc.detail if isinstance(exc.detail, str) else "请求无法处理"
    body = error_body(
        code_by_status.get(status, f"CRM_HTTP_{status}"), detail, {"status_code": status}
    )
    return JSONResponse(status_code=status, content=body, headers=exc.headers)


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception(
        "unhandled error on %s %s", request.method, request.url.path, exc_info=exc
    )
    return JSONResponse(
        status_code=500,
        content=error_body(
            "CRM_INTERNAL_ERROR",
            "服务内部错误，请携带请求时间与路径联系平台管理员",
            {"path": request.url.path},
        ),
    )


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
