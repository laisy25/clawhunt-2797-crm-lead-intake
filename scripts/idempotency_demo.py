"""用 fakeredis 直观察幂等存储协议（HTTP demo 里看不到 Redis 内部）。

    python scripts/idempotency_demo.py
"""

from __future__ import annotations

import json
import os
import pathlib
import sys

import fakeredis

os.environ.setdefault("CRM_IDEM_TTL_SECONDS", "86400")
os.environ.setdefault("CRM_IDEM_WAIT_MS", "80")
os.environ.setdefault(
    "CRM_DATABASE_URL", "postgresql+psycopg://postgres@127.0.0.1:55440/crm2797_demo"
)

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from crm.redis_store import IdempotencyStore  # noqa: E402

ORG = "11111111-1111-4111-8111-111111111111"
KEY = "demo-key"


def main() -> None:
    client = fakeredis.FakeRedis(decode_responses=True)
    store = IdempotencyStore(client)
    print(f"redis key = {IdempotencyStore.redis_key(KEY)!r}")

    record = store.claim(KEY, ORG, "fingerprint-a")
    print(f"claim -> state={record.state}")
    print(f"ttl after claim = {client.ttl(IdempotencyStore.redis_key(KEY))} (pending ttl)")
    print(f"hash after claim = {client.hgetall(IdempotencyStore.redis_key(KEY))}")

    store.finalize(KEY, ORG, "8f213b6f-df8a-40bf-866a-61aa65491f56", "fingerprint-a")
    print(f"ttl after finalize = {client.ttl(IdempotencyStore.redis_key(KEY))} (24h)")
    raw = client.hget(IdempotencyStore.redis_key(KEY), ORG)
    print(f"hash after finalize = {json.loads(raw)}")

    replay = store.claim(KEY, ORG, "fingerprint-a")
    print(f"replay claim -> state={replay.state} lead_id={replay.lead_id}")
    assert replay.state == "done"

    other_org = "22222222-2222-4222-8222-222222222222"
    second = store.claim(KEY, other_org, "fingerprint-b")
    print(f"another org claim -> state={second.state}（同 key 不同 field，不串租户）")
    assert second.state == "claimed"
    ttl_after_other = client.ttl(IdempotencyStore.redis_key(KEY))
    print(f"another org claim 后 ttl = {ttl_after_other}（不能把 A 的 24h 记录压成 pending ttl）")
    assert ttl_after_other > 3600, ttl_after_other
    store.release(KEY, other_org)
    ttl_after_release = client.ttl(IdempotencyStore.redis_key(KEY))
    print(f"another org release 后 ttl = {ttl_after_release}")
    assert ttl_after_release > 3600, ttl_after_release
    replay_after_release = store.claim(KEY, ORG, "fingerprint-a")
    print(f"A replay after release -> state={replay_after_release.state} lead_id={replay_after_release.lead_id}")
    assert replay_after_release.state == "done"

    client.delete(IdempotencyStore.redis_key(KEY))
    print(f"after TTL deletion exists={client.exists(IdempotencyStore.redis_key(KEY))}")
    fresh = store.claim(KEY, ORG, "fingerprint-a")
    print(f"claim after expiry -> state={fresh.state}")
    assert fresh.state == "claimed"


if __name__ == "__main__":
    main()
