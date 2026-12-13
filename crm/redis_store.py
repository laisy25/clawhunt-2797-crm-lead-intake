"""Redis 幂等存储：``crm:idem:lead:{key}``。

键本身是 hash（field = org_id，value = 序列化记录），而不是裸 ``lead_id`` 字符串：

- 工单确定的键名保持不变；
- 不同 org 撞同一个 key 时不会把 A 的线索返回给 B（field 隔离）；
- 同一 org 重复提交且请求内容不同 → 409 ``CRM_IDEMPOTENCY_KEY_REUSED``，不返回别人
  的线索，也不会悄悄新建一条。

并发协议（避免"同一 key 两条线索"）：

1. ``HSETNX`` 抢 pending 占位；**只有键还没有 TTL 时**才设置 60s pending TTL，
   避免后一个 org 的占位把前一个 org 已完成的 24h 记录一起缩短；
2. 建库提交后 ``HSET`` 终值并把 TTL 重置为 24h；
3. 没抢到的人看到 pending 就短暂轮询等终值，超时回 409 ``CRM_INTAKE_IN_PROGRESS``；
4. 占位带 ``pending_at`` 时间戳：超过 pending TTL 仍未 finalize（进程崩溃）时，
   后来者可以 HDEL 后接管，不必等 key 的 24h TTL；
5. 建库失败 ``HDEL`` 释放占位。

Redis 不可用 → 503 ``CRM_IDEMPOTENCY_UNAVAILABLE``（失败关闭，不降级成"不判重"）。
"""

from __future__ import annotations

import json
import logging
import math
import time
import uuid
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
    pending_at: float = 0.0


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
        except (TypeError, ValueError):
            logger.warning("idempotency record corrupted (not JSON) for key=%s org=%s", key, org_id)
            return None
        record = self._record_from_payload(data, org_id)
        if record is None:
            logger.warning(
                "idempotency record corrupted (bad structure) for key=%s org=%s; will rebuild",
                key,
                org_id,
            )
        return record

    @staticmethod
    def _record_from_payload(data: object, org_id: str) -> IdempotencyRecord | None:
        """把 Redis 里的值解析成记录；结构不合法返回 ``None``（调用方清掉后重建）。

        ``json.loads`` 只保证是合法 JSON，不保证是对象：手工/事故写入的 ``5``、
        ``[1,2]`` 直接 ``data.get`` 会抛 ``AttributeError``（未预期异常 → 500）。
        缺 ``state`` / ``fingerprint`` / ``pending_at`` 的记录同样不可用：旧实现在
        ``fingerprint`` 为空串时会一直回 409 ``CRM_IDEMPOTENCY_KEY_REUSED``，把该
        key 永久卡死。这里按"损坏"处理，交给 ``claim`` 删除后重建。
        """
        if not isinstance(data, dict):
            return None
        state = data.get("state")
        if state not in ("pending", "done"):
            return None
        fingerprint = data.get("fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint:
            return None
        lead_id = data.get("lead_id")
        if lead_id is None:
            lead_id = ""
        if not isinstance(lead_id, str):
            return None
        try:
            pending_at = float(data.get("pending_at") or 0.0)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(pending_at) or pending_at < 0:
            return None
        if state == "pending":
            # 本实现写占位时一定会带 pending_at 且 lead_id 为空；缺了就无法判断
            # 是否可接管，属于损坏记录。
            if pending_at <= 0 or lead_id:
                return None
        else:
            try:
                uuid.UUID(lead_id)
            except (ValueError, AttributeError, TypeError):
                return None
        record_org = data.get("org_id")
        if record_org is not None and not isinstance(record_org, str):
            return None
        return IdempotencyRecord(
            lead_id=lead_id,
            org_id=record_org or org_id,
            fingerprint=fingerprint,
            state=state,
            pending_at=pending_at,
        )

    def _ensure_pending_ttl(self, key: str) -> None:
        """只给"还没有 TTL"的键设置 pending TTL，绝不缩短别处已写入的 24h 记录。

        同一个键是 hash，多个 org 的 field 共享一个 key TTL。若每次 claim 都
        ``EXPIRE 60``，后一个 org 的占位会把前一个 org 已完成的 24h 记录也压成 60s，
        之后重放就会重复建线索。
        """
        ttl = self._client.ttl(self.redis_key(key))
        if ttl is None or ttl < 0:
            self._client.expire(self.redis_key(key), self._pending_ttl)

    def _is_stale_pending(self, record: IdempotencyRecord) -> bool:
        """占位超过 pending TTL 仍未 finalize（进程崩溃）时允许后来者接管。

        不能只靠 key TTL 过期：已有 24h 记录的键不会被缩 TTL，坏占位会赖到 24h。
        """
        if record.state != "pending" or record.pending_at <= 0:
            return False
        return time.time() - record.pending_at > self._pending_ttl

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
                "pending_at": time.time(),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        for _attempt in range(2):
            try:
                acquired = self._client.hsetnx(self.redis_key(key), org_id, payload)
                if acquired:
                    try:
                        self._ensure_pending_ttl(key)
                    except RedisError:
                        # 占位写成功但 TTL 没设上：清掉再报 503，避免留下永不过期的 pending。
                        self._client.hdel(self.redis_key(key), org_id)
                        raise
                    return IdempotencyRecord("", org_id, fingerprint, "claimed")

                existing = self._hget(key, org_id)
                if existing is None:
                    # field 在两次命令之间过期/被删，或值已损坏无法解析：
                    # 清掉后重试一次 HSETNX，避免损坏记录让该 key 永远 409。
                    self._client.hdel(self.redis_key(key), org_id)
                    continue
                if self._is_stale_pending(existing):
                    logger.warning(
                        "reclaiming stale pending idempotency record key=%s org=%s",
                        key,
                        org_id,
                    )
                    self._client.hdel(self.redis_key(key), org_id)
                    continue
            except RedisError as exc:
                raise IdempotencyUnavailable(str(exc)) from exc

            waited = self._wait_for_final(key, org_id)
            if waited is None:
                # 对端还在建：明确告知可重试，而不是在 pending 上并发建第二条。
                from .errors import IntakeInProgress

                raise IntakeInProgress()
            return waited

        from .errors import IntakeInProgress

        raise IntakeInProgress()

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
