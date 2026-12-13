"""Redis 幂等存储：``crm:idem:lead:{key}``。

键本身是 hash（field = org_id，value = 序列化记录），而不是裸 ``lead_id`` 字符串：

- 工单确定的键名保持不变；
- 不同 org 撞同一个 key 时不会把 A 的线索返回给 B（field 隔离）；
- 同一 org 重复提交且请求内容不同 → 409 ``CRM_IDEMPOTENCY_KEY_REUSED``，不返回别人
  的线索，也不会悄悄新建一条。

并发协议（避免"同一 key 两条线索"）：

1. ``HSETNX`` 抢 pending 占位（TTL 60s）；抢到的人负责建线索；
2. 建库提交后 ``HSET`` 终值并把 TTL 重置为 24h；
3. 没抢到的人看到 pending 就短暂轮询等终值，超时回 409 ``CRM_INTAKE_IN_PROGRESS``；
4. 建库失败 ``HDEL`` 释放占位。

Redis 不可用 → 503 ``CRM_IDEMPOTENCY_UNAVAILABLE``（失败关闭，不降级成"不判重"）。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass

from redis import Redis
from redis.exceptions import RedisError

from .config import load_settings
from .constants import IDEMPOTENCY_KEY_PREFIX
from .errors import IdempotencyUnavailable

logger = logging.getLogger("crm.idempotency")


def get_redis() -> Redis:
    """FastAPI 依赖：返回 Redis 客户端（测试用 fakeredis 覆盖本依赖）。"""
    settings = load_settings()
    return Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=2.0,
        socket_timeout=2.0,
        health_check_interval=30,
    )


@dataclass(frozen=True)
class IdempotencyRecord:
    lead_id: str
    org_id: str
    fingerprint: str
    state: str


class IdempotencyStore:
    def __init__(self, client: Redis) -> None:
        settings = load_settings()
        self._client = client
        self._ttl = settings.idempotency_ttl_seconds
        self._pending_ttl = min(
            settings.idempotency_pending_ttl_seconds, settings.idempotency_ttl_seconds
        )
        self._wait_ms = settings.idempotency_wait_ms

    # -- 键与读写 ---------------------------------------------------------
    @staticmethod
    def redis_key(key: str) -> str:
        return f"{IDEMPOTENCY_KEY_PREFIX}{key}"

    def _hget(self, key: str, org_id: str) -> IdempotencyRecord | None:
        try:
            raw = self._client.hget(self.redis_key(key), org_id)
        except RedisError as exc:
            raise IdempotencyUnavailable(str(exc)) from exc
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):  # pragma: no cover - 值损坏属于运维事故
            logger.warning("idempotency record corrupted for key=%s", key)
            return None
        return IdempotencyRecord(
            lead_id=str(data.get("lead_id") or ""),
            org_id=str(data.get("org_id") or org_id),
            fingerprint=str(data.get("fingerprint") or ""),
            state=str(data.get("state") or ""),
        )

    # -- 协议 -------------------------------------------------------------
    def claim(self, key: str, org_id: str, fingerprint: str) -> IdempotencyRecord:
        """抢 pending 占位。返回 state=``claimed`` 表示本次负责建线索，
        返回 state=``done`` 表示已有终值可直接复用。"""
        payload = json.dumps(
            {
                "state": "pending",
                "org_id": org_id,
                "fingerprint": fingerprint,
                "lead_id": "",
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        try:
            acquired = self._client.hsetnx(self.redis_key(key), org_id, payload)
            if acquired:
                self._client.expire(self.redis_key(key), self._pending_ttl)
                return IdempotencyRecord("", org_id, fingerprint, "claimed")
        except RedisError as exc:
            raise IdempotencyUnavailable(str(exc)) from exc

        existing = self._wait_for_final(key, org_id)
        if existing is None:
            # 对端还在建：明确告知可重试，而不是在 pending 上并发建第二条。
            from .errors import IntakeInProgress

            raise IntakeInProgress()
        return existing

    def _wait_for_final(self, key: str, org_id: str) -> IdempotencyRecord | None:
        deadline = time.monotonic() + self._wait_ms / 1000.0
        record = self._hget(key, org_id)
        while record is not None and record.state != "done" and time.monotonic() < deadline:
            time.sleep(0.02)
            record = self._hget(key, org_id)
        if record is None or record.state != "done":
            return None
        return record

    def finalize(self, key: str, org_id: str, lead_id: str, fingerprint: str) -> None:
        payload = json.dumps(
            {
                "state": "done",
                "org_id": org_id,
                "fingerprint": fingerprint,
                "lead_id": lead_id,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        try:
            pipe = self._client.pipeline()
            pipe.hset(self.redis_key(key), org_id, payload)
            pipe.expire(self.redis_key(key), self._ttl)
            pipe.execute()
        except RedisError as exc:
            # 线索已提交；这里失败只影响"重放能不能命中"，不让调用方以为入库失败。
            logger.warning("idempotency finalize failed key=%s: %s", key, exc)

    def release(self, key: str, org_id: str) -> None:
        try:
            self._client.hdel(self.redis_key(key), org_id)
        except RedisError as exc:  # pragma: no cover - 清理失败不影响主流程
            logger.warning("idempotency release failed key=%s: %s", key, exc)
