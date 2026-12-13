"""运行期配置。全部来自环境变量，仓库里不存放任何连接串或口令。"""

from __future__ import annotations

import os
from dataclasses import dataclass


class ConfigError(RuntimeError):
    """配置缺失或非法时立刻失败，不用默认值悄悄连到别的库。"""


def _require(name: str) -> str:
    value = (os.environ.get(name) or "").strip()
    if not value:
        raise ConfigError(f"缺少必需环境变量 {name}")
    return value


def _optional(name: str, default: str) -> str:
    value = os.environ.get(name)
    if value is None:
        return default
    value = value.strip()
    return value or default


def _int_env(name: str, default: int, *, minimum: int = 1) -> int:
    raw = _optional(name, str(default))
    try:
        parsed = int(raw)
    except ValueError as exc:
        raise ConfigError(f"环境变量 {name} 必须是整数，当前值 {raw!r}") from exc
    if parsed < minimum:
        raise ConfigError(f"环境变量 {name} 必须 >= {minimum}，当前值 {parsed}")
    return parsed


@dataclass(frozen=True)
class Settings:
    database_url: str
    redis_url: str
    iam_mode: str
    api_prefix: str
    idempotency_ttl_seconds: int
    idempotency_pending_ttl_seconds: int
    idempotency_wait_ms: int


def load_settings() -> Settings:
    iam_mode = _optional("CRM_IAM_MODE", "stub")
    if iam_mode != "stub":
        # 本单依赖 S2-IAM 尚未就绪；非 stub 模式还没有可用的实现，启动即失败，
        # 避免把"自报权限头"当成真实鉴权跑进环境。
        raise ConfigError(
            f"CRM_IAM_MODE={iam_mode!r} 暂不支持：S2-IAM 接入前只提供 stub 模式"
        )
    return Settings(
        database_url=_require("CRM_DATABASE_URL"),
        redis_url=_optional("CRM_REDIS_URL", "redis://127.0.0.1:6379/0"),
        iam_mode=iam_mode,
        api_prefix=_optional("CRM_API_PREFIX", "/api"),
        idempotency_ttl_seconds=_int_env("CRM_IDEM_TTL_SECONDS", 86400),
        idempotency_pending_ttl_seconds=_int_env("CRM_IDEM_PENDING_TTL_SECONDS", 60),
        idempotency_wait_ms=_int_env("CRM_IDEM_WAIT_MS", 2000, minimum=0),
    )
