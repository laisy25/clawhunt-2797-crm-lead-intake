"""PATCH：乐观锁、禁改字段、非法版本令牌与并发。"""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from helpers import (
    ACTOR,
    API,
    ORG_A,
    ORG_B,
    create_lead,
    get_lead_row,
    headers,
)


def patch(client, lead_id, body, **header_overrides):
    return client.patch(
        f"{API}/{lead_id}", json=body, headers=headers(**header_overrides)
    )


def test_patch_updates_fields_and_bumps_updated_at(client):
    created = create_lead(client)
    response = patch(
        client,
        created["id"],
        {
            "updated_at": created["updated_at"],
            "company_name": "改名后的示范一号",
            "initial_score": 90,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["company_name"] == "改名后的示范一号"
    assert body["initial_score"] == 90
    assert body["updated_at"] > created["updated_at"]
    assert body["updated_at"].endswith("Z")
    assert body["updated_by"] == ACTOR
    assert body["status"] == "new"


def test_patch_with_stale_updated_at_conflicts(client, session):
    created = create_lead(client)
    first = patch(
        client,
        created["id"],
        {"updated_at": created["updated_at"], "company_name": "第一次"},
    )
    assert first.status_code == 200

    stale = patch(
        client,
        created["id"],
        {"updated_at": created["updated_at"], "company_name": "过期版本"},
    )
    assert stale.status_code == 409
    error = stale.json()["error"]
    assert error["code"] == "CRM_LEAD_VERSION_CONFLICT"
    assert error["details"]["expected_updated_at"] == created["updated_at"]
    assert error["details"]["current_updated_at"] == first.json()["updated_at"]

    row = get_lead_row(session, created["id"])
    assert row["company_name"] == "第一次"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status", "assigned"),
        ("status", None),
        ("owner_user_id", ACTOR),
        ("owner_user_id", None),
        ("assigned_at", "2026-01-01T00:00:00Z"),
        ("follow_up_due_at", "2026-01-01T00:00:00Z"),
    ],
)
def test_forbidden_patch_fields_are_422(client, field, value):
    created = create_lead(client)
    response = patch(
        client,
        created["id"],
        {"updated_at": created["updated_at"], field: value, "company_name": "顺手改个名"},
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "CRM_LEAD_FIELD_IMMUTABLE"
    assert field in error["details"]["immutable_fields"]


def test_forbidden_field_does_not_partially_write(client, session):
    created = create_lead(client)
    response = patch(
        client,
        created["id"],
        {
            "updated_at": created["updated_at"],
            "status": "assigned",
            "company_name": "不该落库",
        },
    )
    assert response.status_code == 422
    row = get_lead_row(session, created["id"])
    assert row["company_name"] == "示范一号科技有限公司"
    assert row["status"] == "new"


def test_protected_columns_are_not_patchable(client):
    created = create_lead(client)
    for field, value in (
        ("org_id", ORG_B),
        ("id", "99999999-9999-4999-8999-999999999999"),
        ("created_at", "2020-01-01T00:00:00Z"),
        ("deleted_at", "2020-01-01T00:00:00Z"),
    ):
        response = patch(
            client, created["id"], {"updated_at": created["updated_at"], field: value}
        )
        assert response.status_code == 422, (field, response.text)
        assert response.json()["error"]["code"] == "CRM_LEAD_FIELD_IMMUTABLE"


def test_unknown_patch_field_is_422(client):
    created = create_lead(client)
    response = patch(
        client, created["id"], {"updated_at": created["updated_at"], "nick_name": "拼错"}
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "CRM_LEAD_FIELD_UNKNOWN"
    assert "nick_name" in error["details"]["unknown_fields"]


def test_missing_updated_at_is_422(client):
    created = create_lead(client)
    response = patch(client, created["id"], {"company_name": "缺版本"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_LEAD_UPDATED_AT_REQUIRED"


@pytest.mark.parametrize(
    "value",
    [
        "2026-01-01T00:00:00",  # 无时区
        "not-a-date",
        "10000-01-01T00:00:00Z",  # 超出 datetime 范围
        10**30,  # 超 BIGINT 的整数
        "",
    ],
)
def test_invalid_updated_at_is_422_not_500(client, value):
    created = create_lead(client)
    response = patch(
        client, created["id"], {"updated_at": value, "company_name": "x"}
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"


def test_null_updated_at_is_version_token_required(client):
    created = create_lead(client)
    response = patch(
        client, created["id"], {"updated_at": None, "company_name": "x"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_LEAD_UPDATED_AT_REQUIRED"


@pytest.mark.parametrize(
    "value",
    [
        "0001-01-01T00:00:00Z",
        "9999-12-31T23:59:59.999999Z",
        "1970-01-01T00:00:00Z",
    ],
)
def test_extreme_but_valid_timestamps_are_409_not_500(client, value):
    created = create_lead(client)
    response = patch(
        client, created["id"], {"updated_at": value, "company_name": "x"}
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "CRM_LEAD_VERSION_CONFLICT"


def test_empty_patch_is_422(client):
    created = create_lead(client)
    response = patch(client, created["id"], {"updated_at": created["updated_at"]})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_LEAD_PATCH_EMPTY"


def test_patch_source_null_is_422(client):
    created = create_lead(client)
    response = patch(
        client, created["id"], {"updated_at": created["updated_at"], "source": None}
    )
    assert response.status_code == 422


def test_patch_can_clear_nullable_field(client):
    created = create_lead(client)
    response = patch(
        client,
        created["id"],
        {"updated_at": created["updated_at"], "contact_name": None},
    )
    assert response.status_code == 200
    assert response.json()["contact_name"] is None


def test_patch_other_org_is_404(client):
    created = create_lead(client)
    response = client.patch(
        f"{API}/{created['id']}",
        json={"updated_at": created["updated_at"], "company_name": "越权"},
        headers=headers(org=ORG_B),
    )
    assert response.status_code == 404


def test_patch_deleted_lead_is_404(client):
    created = create_lead(client)
    assert client.delete(f"{API}/{created['id']}", headers=headers()).status_code == 200
    response = patch(
        client, created["id"], {"updated_at": created["updated_at"], "company_name": "已删"}
    )
    assert response.status_code == 404


def test_patch_requires_write_permission(client):
    created = create_lead(client)
    response = patch(
        client,
        created["id"],
        {"updated_at": created["updated_at"], "company_name": "没有写权限"},
        perms="crm.lead.read",
    )
    assert response.status_code == 403
    assert response.json()["error"]["details"]["required_permission"] == "crm.lead.write"


def test_patch_naive_datetime_message_mentions_field(client):
    created = create_lead(client)
    response = patch(
        client, created["id"], {"updated_at": "2026-01-01T00:00:00", "company_name": "x"}
    )
    assert response.status_code == 422
    errors = response.json()["error"]["details"]["errors"]
    assert any("updated_at" in item["field"] for item in errors)


# --------------------------------------------------------------------------
# 并发：两个线程拿同一个 updated_at 同时 PATCH，只能有一个成功
# --------------------------------------------------------------------------
def test_concurrent_patch_only_one_wins(test_db, client):
    from crm.db import get_sessionmaker
    from crm.iam import Principal
    from crm.schemas import LeadPatch
    from crm.services import lead_service

    created = create_lead(client)
    principal = Principal(org_id=uuid.UUID(ORG_A), actor_id=uuid.UUID(ACTOR))
    factory = get_sessionmaker(test_db.url)

    barrier = threading.Barrier(2)
    results: list[tuple[str, str]] = []
    lock = threading.Lock()

    def worker(name: str) -> None:
        session = factory()
        try:
            payload = LeadPatch(
                updated_at=datetime.fromisoformat(
                    created["updated_at"].replace("Z", "+00:00")
                ),
                company_name=name,
            )
            barrier.wait(timeout=5)
            lead = lead_service.patch_lead(
                session, principal, uuid.UUID(created["id"]), payload
            )
            with lock:
                results.append(("ok", str(lead.id)))
        except Exception as exc:  # noqa: BLE001 - 这里要断言具体冲突类型
            with lock:
                results.append(("conflict", type(exc).__name__))
        finally:
            session.close()

    threads = [
        threading.Thread(target=worker, args=(f"并发-{index}",)) for index in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)

    assert len(results) == 2, results
    assert sorted(kind for kind, _ in results) == ["conflict", "ok"]
    assert any(
        kind == "conflict" and name == "LeadVersionConflict"
        for kind, name in results
    )


def test_bump_after_is_monotonic_and_bounded():
    from crm.clock import bump_after

    fixed = datetime(2026, 1, 1, tzinfo=UTC)
    assert bump_after(fixed, fixed) == fixed + timedelta(microseconds=1)
    assert bump_after(fixed, fixed + timedelta(seconds=1)) == fixed + timedelta(seconds=1)


# --------------------------------------------------------------------------
# 极端时间 / PostgreSQL 存不进去的文本：422 而不是 500
# --------------------------------------------------------------------------
@pytest.mark.parametrize(
    "value",
    [
        "0001-01-01T00:00:00+14:00",  # 转到 UTC 会落到 0000 年
        "9999-12-31T23:59:59-14:00",  # 转到 UTC 会落到 10000 年
    ],
)
def test_offset_timestamps_that_overflow_utc_are_422(client, value):
    created = create_lead(client)
    response = patch(
        client, created["id"], {"updated_at": value, "company_name": "越界"}
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"
    errors = response.json()["error"]["details"]["errors"]
    assert any("updated_at" in item["field"] for item in errors)


def test_patch_nul_text_is_422_and_does_not_write(client, session):
    created = create_lead(client)
    response = patch(
        client,
        created["id"],
        {"updated_at": created["updated_at"], "company_name": "a\x00b"},
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"
    row = get_lead_row(session, created["id"])
    assert row["company_name"] == "示范一号科技有限公司"


def test_patch_source_unicode_expansion_is_422(client):
    created = create_lead(client)
    response = patch(
        client,
        created["id"],
        {"updated_at": created["updated_at"], "source": "İ" * 32},
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"

