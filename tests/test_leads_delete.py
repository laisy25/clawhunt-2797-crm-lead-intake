"""DELETE：只允许 new / disqualified / recycled 软删除，其余 409。"""

from __future__ import annotations

import pytest

from helpers import (
    API,
    ORG_B,
    create_lead,
    get_lead_row,
    headers,
    set_lead_status,
)


@pytest.mark.parametrize("status", ["new", "disqualified", "recycled"])
def test_delete_allowed_statuses_soft_delete(client, session, status):
    created = create_lead(client)
    set_lead_status(session, created["id"], status)

    response = client.delete(f"{API}/{created['id']}", headers=headers())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == created["id"]
    assert body["status"] == status
    assert body["deleted_at"].endswith("Z")

    row = get_lead_row(session, created["id"])
    assert row is not None, "软删除不能物理删除"
    assert row["deleted_at"] is not None
    assert str(row["deleted_by"]) == "33333333-3333-4333-8333-333333333333"

    missing = client.get(f"{API}/{created['id']}", headers=headers())
    assert missing.status_code == 404


@pytest.mark.parametrize(
    "status",
    ["assigned", "contacted", "qualified", "proposal", "negotiation", "won", "lost"],
)
def test_delete_forbidden_statuses_conflict(client, session, status):
    created = create_lead(client)
    set_lead_status(session, created["id"], status)

    response = client.delete(f"{API}/{created['id']}", headers=headers())
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "CRM_LEAD_NOT_DELETABLE"
    assert error["details"]["status"] == status
    assert sorted(error["details"]["allowed_statuses"]) == ["disqualified", "new", "recycled"]

    row = get_lead_row(session, created["id"])
    assert row["deleted_at"] is None, "409 时不能留下软删除痕迹"


def test_delete_twice_is_404(client, session):
    created = create_lead(client)
    assert client.delete(f"{API}/{created['id']}", headers=headers()).status_code == 200
    second = client.delete(f"{API}/{created['id']}", headers=headers())
    assert second.status_code == 404
    assert second.json()["error"]["code"] == "CRM_LEAD_NOT_FOUND"


def test_delete_other_org_is_404(client, session):
    created = create_lead(client)
    response = client.delete(f"{API}/{created['id']}", headers=headers(org=ORG_B))
    assert response.status_code == 404
    row = get_lead_row(session, created["id"])
    assert row["deleted_at"] is None


def test_delete_requires_delete_permission(client):
    created = create_lead(client)
    response = client.delete(
        f"{API}/{created['id']}", headers=headers(perms="crm.lead.read crm.lead.write")
    )
    assert response.status_code == 403
    assert response.json()["error"]["details"]["required_permission"] == "crm.lead.delete"


def test_delete_invalid_uuid_is_422(client):
    response = client.delete(f"{API}/not-a-uuid", headers=headers())
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_INVALID_LEAD_ID"
