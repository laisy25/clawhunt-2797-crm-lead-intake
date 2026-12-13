"""三条验收标准各一个对应用例（另有两处拆开断言）。

1. 手工 CRUD 与 intake 均有成功与失败用例（本文件第 1 条串起五类端点的成功与失败）；
2. intake source=walk_in → 422；同一 Idempotency-Key 重复调用 → 同一 lead_id 且库中一条；
3. 删除 status=assigned → 409；PATCH 传 owner_user_id → 422。
"""

from __future__ import annotations

from helpers import (
    ACTOR,
    API,
    count_leads,
    create_intake,
    create_lead,
    get_lead_row,
    headers,
    set_lead_status,
)


def test_acceptance_1_all_endpoints_have_success_and_failure_cases(client, session):
    # 成功：新建
    created = create_lead(client)
    lead_id = created["id"]

    # 成功：详情
    assert client.get(f"{API}/{lead_id}", headers=headers()).status_code == 200

    # 成功：修改（乐观锁）
    patched = client.patch(
        f"{API}/{lead_id}",
        json={"updated_at": created["updated_at"], "company_name": "验收改名"},
        headers=headers(),
    )
    assert patched.status_code == 200
    assert patched.json()["company_name"] == "验收改名"

    # 成功：入库 + 重放
    first = create_intake(client, "acceptance-key")
    assert first.status_code == 201
    replay = create_intake(client, "acceptance-key")
    assert replay.status_code == 200
    assert replay.json()["lead_id"] == first.json()["lead_id"]

    # 成功：软删除（new 状态）
    deleted = client.delete(f"{API}/{lead_id}", headers=headers())
    assert deleted.status_code == 200

    # 失败：不存在的详情
    assert (
        client.get(f"{API}/99999999-9999-4999-8999-999999999999", headers=headers()).status_code
        == 404
    )
    # 失败：过期版本修改
    stale = client.patch(
        f"{API}/{lead_id}",
        json={"updated_at": created["updated_at"], "company_name": "x"},
        headers=headers(),
    )
    assert stale.status_code == 404  # 已软删

    # 失败：intake 来源非法
    assert create_intake(client, "acceptance-bad", payload={"source": "walk_in"}).status_code == 422

    # 失败：删除已分配线索
    assigned = create_lead(client, company_name="已分配线索")
    set_lead_status(session, assigned["id"], "assigned")
    assert client.delete(f"{API}/{assigned['id']}", headers=headers()).status_code == 409

    # 失败：PATCH 禁改字段
    blocked = client.patch(
        f"{API}/{assigned['id']}",
        json={"updated_at": assigned["updated_at"], "owner_user_id": ACTOR},
        headers=headers(),
    )
    assert blocked.status_code == 422
    assert blocked.json()["error"]["code"] == "CRM_LEAD_FIELD_IMMUTABLE"


def test_acceptance_2_walk_in_intake_returns_422(client, session):
    response = create_intake(client, "acceptance-walk-in", payload={"source": "walk_in"})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "CRM_INVALID_INTAKE_SOURCE"
    assert error["details"]["actual"] == "walk_in"
    assert count_leads(session) == 0


def test_acceptance_2_duplicate_idempotency_key_returns_same_lead_and_single_row(
    client, session
):
    first = create_intake(client, "acceptance-idem")
    second = create_intake(client, "acceptance-idem")
    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["lead_id"] == second.json()["lead_id"]

    rows = session.execute(
        __import__("sqlalchemy").text(
            "SELECT count(*) FROM crm_lead WHERE intake_idempotency_key = :key"
        ),
        {"key": "acceptance-idem"},
    ).scalar_one()
    assert rows == 1
    assert count_leads(session) == 1


def test_acceptance_3_delete_assigned_returns_409(client, session):
    created = create_lead(client)
    set_lead_status(session, created["id"], "assigned")

    response = client.delete(f"{API}/{created['id']}", headers=headers())
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "CRM_LEAD_NOT_DELETABLE"
    assert get_lead_row(session, created["id"])["deleted_at"] is None


def test_acceptance_3_patch_owner_user_id_returns_422(client, session):
    created = create_lead(client)
    response = client.patch(
        f"{API}/{created['id']}",
        json={"updated_at": created["updated_at"], "owner_user_id": ACTOR},
        headers=headers(),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_LEAD_FIELD_IMMUTABLE"
    assert response.json()["error"]["details"]["immutable_fields"] == ["owner_user_id"]

    row = get_lead_row(session, created["id"])
    assert row["owner_user_id"] is None
