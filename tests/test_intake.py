"""intake：来源白名单、Idempotency-Key、24 小时重放、跨 org 隔离、Redis 失败关闭。"""

from __future__ import annotations

import json
import threading
import time
import uuid

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from helpers import (
    ACTOR,
    ALL_PERMS,
    API,
    ORG_A,
    ORG_B,
    count_leads,
    create_intake,
    get_lead_row,
    headers,
)

REDIS_PREFIX = "crm:idem:lead:"


def test_intake_creates_lead_with_status_new(client, session, fake_redis):
    response = create_intake(client, "intake-1")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["duplicate"] is False
    assert body["duplicate_hint"] is None
    assert uuid.UUID(body["lead_id"])
    lead = body["lead"]
    assert lead["id"] == body["lead_id"]
    assert lead["status"] == "new"
    assert lead["source"] == "website_form"
    assert lead["org_id"] == ORG_A

    row = get_lead_row(session, body["lead_id"])
    assert row["intake_idempotency_key"] == "intake-1"
    assert row["intake_caller"] == "website"
    assert str(row["created_by"]) == ACTOR

    assert count_leads(session) == 1
    record = fake_redis.hget(REDIS_PREFIX + "intake-1", ORG_A)
    assert record is not None and '"state":"done"' in record
    ttl = fake_redis.ttl(REDIS_PREFIX + "intake-1")
    assert 0 < ttl <= 86400, ttl


@pytest.mark.parametrize("source", ["website_form", "mini_program", "event", "partner"])
def test_intake_allowed_sources(client, source):
    response = create_intake(client, f"source-{source}", payload={"source": source})
    assert response.status_code == 201
    assert response.json()["lead"]["source"] == source


def test_intake_source_is_case_insensitive(client):
    response = create_intake(client, "case-1", payload={"source": "WEBSITE_FORM"})
    assert response.status_code == 201
    assert response.json()["lead"]["source"] == "website_form"


def test_intake_walk_in_is_rejected(client, session, fake_redis):
    response = create_intake(client, "walkin-1", payload={"source": "walk_in"})
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "CRM_INVALID_INTAKE_SOURCE"
    assert error["details"]["allowed_sources"] == [
        "website_form",
        "mini_program",
        "event",
        "partner",
    ]
    assert error["details"]["actual"] == "walk_in"
    assert count_leads(session) == 0
    assert fake_redis.hlen(REDIS_PREFIX + "walkin-1") == 0


@pytest.mark.parametrize("source", ["referral", "walk-in", "WEBSITE", "other", ""])
def test_intake_other_sources_rejected(client, session, source):
    response = create_intake(client, f"bad-{source or 'empty'}", payload={"source": source})
    assert response.status_code == 422, response.text
    assert count_leads(session) == 0


def test_intake_missing_source_is_422(client):
    response = client.post(
        f"{API}/intake",
        json={"company_name": "缺来源"},
        headers={**headers(perms="crm.lead.intake"), "Idempotency-Key": "no-source"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"


def test_intake_missing_key_is_422(client, session):
    response = client.post(
        f"{API}/intake",
        json={"source": "website_form", "company_name": "缺幂等键"},
        headers=headers(perms="crm.lead.intake"),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_IDEMPOTENCY_KEY_REQUIRED"
    assert count_leads(session) == 0


@pytest.mark.parametrize("key", ["   ", "\t\t"])
def test_intake_blank_key_is_422(client, key):
    response = create_intake(client, key)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_IDEMPOTENCY_KEY_REQUIRED"


def test_intake_overlong_key_is_422_not_500(client, session):
    response = create_intake(client, "k" * 201)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_IDEMPOTENCY_KEY_INVALID"
    assert count_leads(session) == 0


def test_intake_control_char_key_rejected(client):
    response = create_intake(client, "bad\x01key")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_IDEMPOTENCY_KEY_INVALID"


def test_intake_unknown_field_rejected(client):
    response = create_intake(client, "unknown-1", payload={"nickname": "拼错"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"


def test_intake_huge_score_rejected(client):
    response = create_intake(client, "huge-1", payload={"initial_score": 10**30})
    assert response.status_code == 422


def test_intake_duplicate_returns_same_lead_and_single_row(client, session, fake_redis):
    first = create_intake(client, "dup-key")
    assert first.status_code == 201
    lead_id = first.json()["lead_id"]

    second = create_intake(client, "dup-key")
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["lead_id"] == lead_id
    assert body["duplicate"] is True
    assert body["duplicate_hint"] is None
    assert body["lead"]["id"] == lead_id
    assert count_leads(session) == 1


def test_intake_same_key_different_payload_conflicts(client, session):
    assert create_intake(client, "reuse-key").status_code == 201
    response = create_intake(client, "reuse-key", payload={"company_name": "另一家公司"})
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "CRM_IDEMPOTENCY_KEY_REUSED"
    assert "first_payload_digest" in error["details"]
    assert count_leads(session) == 1


def test_intake_same_key_isolated_per_org(client, session):
    a = create_intake(client, "shared-key", org=ORG_A)
    b = create_intake(client, "shared-key", org=ORG_B)
    assert a.status_code == 201
    assert b.status_code == 201, b.text
    assert a.json()["lead_id"] != b.json()["lead_id"]
    assert count_leads(session) == 2

    replay_a = create_intake(client, "shared-key", org=ORG_A)
    assert replay_a.status_code == 200
    assert replay_a.json()["lead_id"] == a.json()["lead_id"]


def test_intake_key_expiry_creates_new_lead(client, session, fake_redis):
    first = create_intake(client, "expire-key")
    assert first.status_code == 201
    # 模拟 24 小时 TTL 到期：键被 Redis 清掉后重新提交应视为新请求。
    fake_redis.delete(REDIS_PREFIX + "expire-key")
    second = create_intake(client, "expire-key")
    assert second.status_code == 201
    assert second.json()["lead_id"] != first.json()["lead_id"]
    assert count_leads(session) == 2


def test_cross_org_claim_does_not_shorten_done_ttl(fake_redis):
    """同一个 key 被另一个 org claim 时，不能把已完成的 24h 记录 TTL 压成 60s。"""
    from crm.redis_store import IdempotencyStore

    store = IdempotencyStore(fake_redis)
    key = "shared-ttl"
    redis_key = store.redis_key(key)
    store.claim(key, ORG_A, "fp-a")
    store.finalize(key, ORG_A, "lead-a", "fp-a")
    assert fake_redis.ttl(redis_key) > 3600

    record = store.claim(key, ORG_B, "fp-b")
    assert record.state == "claimed"
    assert fake_redis.ttl(redis_key) > 3600, fake_redis.ttl(redis_key)

    store.release(key, ORG_B)
    assert fake_redis.ttl(redis_key) > 3600, fake_redis.ttl(redis_key)
    assert fake_redis.hget(redis_key, ORG_A) is not None


def test_stale_pending_is_reclaimed(fake_redis, monkeypatch):
    """占位超过 pending TTL 仍未 finalize（进程崩溃）时，后来者可以接管。"""
    from crm.redis_store import IdempotencyStore

    monkeypatch.setenv("CRM_IDEM_PENDING_TTL_SECONDS", "60")
    store = IdempotencyStore(fake_redis)
    key = "stale-pending"
    redis_key = store.redis_key(key)
    fake_redis.hset(
        redis_key,
        ORG_A,
        json.dumps(
            {
                "state": "pending",
                "org_id": ORG_A,
                "fingerprint": "crashed-request",
                "lead_id": "",
                "pending_at": time.time() - 61,
            }
        ),
    )
    # 模拟键上还挂着另一个 org 的 24h 终值，key 不会在 60s 后自然过期。
    fake_redis.expire(redis_key, 86400)

    record = store.claim(key, ORG_A, "fp-new")
    assert record.state == "claimed"
    stored = json.loads(fake_redis.hget(redis_key, ORG_A))
    assert stored["state"] == "pending"
    assert stored["fingerprint"] == "fp-new"


def test_corrupt_record_is_reclaimed(fake_redis):
    """值损坏（非 JSON）时不能把该 key 永久卡成 409，应清掉后重建。"""
    from crm.redis_store import IdempotencyStore

    store = IdempotencyStore(fake_redis)
    key = "corrupt-record"
    redis_key = store.redis_key(key)
    fake_redis.hset(redis_key, ORG_A, "{not-json")

    record = store.claim(key, ORG_A, "fp-new")
    assert record.state == "claimed"
    assert json.loads(fake_redis.hget(redis_key, ORG_A))["fingerprint"] == "fp-new"


@pytest.mark.parametrize("raw", ["5", "[1,2]", '"text"', "null", "{}", '{"state":"done"}'])
def test_unusable_record_shape_is_rebuilt_not_500(client, session, fake_redis, raw):
    """合法 JSON 但结构不可用（非对象 / 缺 state / 缺 fingerprint）也要重建。

    旧实现直接 ``data.get``：非对象会 AttributeError → 500；缺 fingerprint 会
    一直回 409 ``CRM_IDEMPOTENCY_KEY_REUSED``，把 key 卡死。
    """
    key = f"broken-{uuid.uuid4().hex}"
    fake_redis.hset(REDIS_PREFIX + key, ORG_A, raw)

    response = create_intake(client, key)
    assert response.status_code == 201, response.text
    assert response.json()["duplicate"] is False
    stored = json.loads(fake_redis.hget(REDIS_PREFIX + key, ORG_A))
    assert stored["state"] == "done"
    assert stored["lead_id"] == response.json()["lead_id"]
    assert count_leads(session) == 1


def test_pending_record_without_pending_at_is_rebuilt(fake_redis):
    """占位缺 pending_at 无法判断是否超时，按损坏处理而不是卡到 TTL。"""
    from crm.redis_store import IdempotencyStore

    store = IdempotencyStore(fake_redis)
    key = "pending-no-ts"
    fake_redis.hset(
        store.redis_key(key),
        ORG_A,
        json.dumps({"state": "pending", "org_id": ORG_A, "fingerprint": "fp-a", "lead_id": ""}),
    )

    record = store.claim(key, ORG_A, "fp-new")
    assert record.state == "claimed"
    assert json.loads(fake_redis.hget(store.redis_key(key), ORG_A))["fingerprint"] == "fp-new"


def test_intake_nul_text_is_422_not_500(client, session):
    response = create_intake(client, "nul-intake", payload={"company_name": "a\x00b"})
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"
    assert count_leads(session) == 0


def test_intake_replay_after_soft_delete_recreates(client, session):
    first = create_intake(client, "deleted-key").json()
    deleted = client.delete(f"{API}/{first['lead_id']}", headers=headers())
    assert deleted.status_code == 200

    second = create_intake(client, "deleted-key")
    assert second.status_code == 201, second.text
    assert second.json()["lead_id"] != first["lead_id"]
    assert count_leads(session) == 2


def test_intake_requires_intake_permission(client):
    response = client.post(
        f"{API}/intake",
        json={"source": "website_form"},
        headers={**headers(perms="crm.lead.write"), "Idempotency-Key": "perm-1"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["details"]["required_permission"] == "crm.lead.intake"


def test_intake_requires_org_scope(client):
    response = client.post(
        f"{API}/intake",
        json={"source": "website_form"},
        headers={"X-Actor-Permissions": ALL_PERMS, "Idempotency-Key": "org-1"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "CRM_AUTH_CONTEXT_MISSING"


def test_intake_redis_failure_is_503_and_writes_nothing(client, app, session):
    from crm.redis_store import get_redis

    class BrokenRedis:
        def hsetnx(self, *args, **kwargs):
            raise RedisConnectionError("redis down")

    app.dependency_overrides[get_redis] = lambda: BrokenRedis()
    response = create_intake(client, "redis-down")
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "CRM_IDEMPOTENCY_UNAVAILABLE"
    assert count_leads(session) == 0


def test_intake_concurrent_same_key_creates_one_lead(test_db, fake_redis):
    from crm.db import get_sessionmaker
    from crm.iam import Principal
    from crm.redis_store import IdempotencyStore
    from crm.schemas import LeadIntake
    from crm.services import lead_service

    principal = Principal(org_id=uuid.UUID(ORG_A), actor_id=uuid.UUID(ACTOR))
    factory = get_sessionmaker(test_db.url)
    store = IdempotencyStore(fake_redis)

    payload = LeadIntake(
        source="website_form",
        company_name="并发入库有限公司",
        contact_name="并发联系人",
        demand_summary="同一幂等键并发提交",
    )
    key = "concurrent-key"
    barrier = threading.Barrier(6)
    results: list[tuple[str, bool]] = []
    lock = threading.Lock()
    errors: list[str] = []

    def worker() -> None:
        session = factory()
        try:
            barrier.wait(timeout=10)
            lead, duplicate = lead_service.intake_lead(
                session, principal, payload, key, store
            )
            with lock:
                results.append((str(lead.id), duplicate))
        except Exception as exc:  # noqa: BLE001 - 失败要带回去断言
            with lock:
                errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            session.close()

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert not errors, errors
    assert len(results) == 6
    lead_ids = {lead_id for lead_id, _ in results}
    assert len(lead_ids) == 1, results
    assert sum(1 for _, duplicate in results if not duplicate) == 1

    session = factory()
    try:
        assert count_leads(session) == 1
    finally:
        session.close()


def test_intake_while_first_request_pending_returns_409(client, monkeypatch, fake_redis):
    """首请求还没把终值写回 Redis 时，后来者不能并发建第二条。"""
    import json

    monkeypatch.setenv("CRM_IDEM_WAIT_MS", "60")
    fake_redis.hset(
        REDIS_PREFIX + "pending-key",
        ORG_A,
        json.dumps(
            {
                "state": "pending",
                "org_id": ORG_A,
                "fingerprint": "someone-else",
                "lead_id": "",
                # 真实占位一定带 pending_at；缺了会被当成损坏记录重建。
                "pending_at": time.time(),
            }
        ),
    )
    response = create_intake(client, "pending-key")
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "CRM_INTAKE_IN_PROGRESS"
    assert response.headers.get("Retry-After") == "1"


def test_validate_idempotency_key_unit():
    from crm.errors import IdempotencyKeyInvalid, IdempotencyKeyMissing
    from crm.services.lead_service import validate_idempotency_key

    assert validate_idempotency_key("  key-1  ") == "key-1"
    for bad in (None, "", "   "):
        with pytest.raises(IdempotencyKeyMissing):
            validate_idempotency_key(bad)
    with pytest.raises(IdempotencyKeyInvalid):
        validate_idempotency_key("x" * 201)
    with pytest.raises(IdempotencyKeyInvalid):
        validate_idempotency_key("a\x01b")
