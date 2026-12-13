"""可冻结时钟：默认 UTC 现在，测试/演示可用 ``CRM_NOW`` 注入。"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

from .config import ConfigError

_ONE_MICROSECOND = timedelta(microseconds=1)


def now_utc() -> datetime:
    """返回带时区的 UTC 时间（微秒精度）；``CRM_NOW`` 只用于测试与演示。"""
    raw = (os.environ.get("CRM_NOW") or "").strip()
    if not raw:
        return datetime.now(UTC)
    text = raw.replace("Z", "+00:00")
    try:
        value = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ConfigError(f"CRM_NOW 不是合法 ISO8601 时间：{raw!r}") from exc
    if value.tzinfo is None:
        raise ConfigError("CRM_NOW 必须带时区（如 2026-03-01T00:00:00Z）")
    return value.astimezone(UTC)


def bump_after(previous: datetime, candidate: datetime | None = None) -> datetime:
    """保证新的 ``updated_at`` 严格大于旧值，乐观锁才有区分度。

    只做 ``+1 微秒`` 的有界推进；极端值（库里的时间被手工改到 9999 年）会抛
    ``OverflowError``，这里兜住并退回 candidate，避免日期加法把请求打成 500。
    """
    base = candidate or now_utc()
    if base > previous:
        return base
    try:
        return previous + _ONE_MICROSECOND
    except OverflowError:  # pragma: no cover - 只有库内时间被写到边界才会命中
        return base
