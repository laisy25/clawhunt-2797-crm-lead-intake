"""线索详情：成功、404（不存在/别的 org/已软删）、非法 id、权限。"""

from __future__ import annotations

import pytest

from helpers import API, ORG_B, create_lead, create_intake, headers


def test_read_returns_same_payload(client):
    created = create_lead(client)
    response = client.get(f"{API}/{created['id']}", headers=headers())
    assert response.status_code == 200
    assert response.json() == created


def test_read_unknown_uuid_is_404(client):
    response = client.get(
        f"{API}/99999999-9999-4999-8999-999999999999", headers=headers()
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_LEAD_NOT_FOUND"


def test_read_other_org_is_404(client):
    created = create_lead(client)
    response = client.get(f"{API}/{created['id']}", headers=headers(org=ORG_B))
    assert response.status_code == 404


@pytest.mark.parametrize(
    "raw_id",
    [
        "abc",
        "123",
        "not-a-uuid",
        "9" * 40,
        "11111111-1111-1111-1111-11111111111z",
    ],
)
def test_read_invalid_uuid_is_422(client, raw_id):
    response = client.get(f"{API}/{raw_id}", headers=headers())
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "CRM_INVALID_LEAD_ID"


def test_read_requires_read_permission(client):
    created = create_lead(client)
    response = client.get(
        f"{API}/{created['id']}", headers=headers(perms="crm.lead.write")
    )
    assert response.status_code == 403
    assert response.json()["error"]["details"]["required_permission"] == "crm.lead.read"


def test_read_after_soft_delete_is_404(client):
    created = create_lead(client)
    deleted = client.delete(f"{API}/{created['id']}", headers=headers())
    assert deleted.status_code == 200
    response = client.get(f"{API}/{created['id']}", headers=headers())
    assert response.status_code == 404


def test_intake_lead_is_readable(client):
    created = create_intake(client, "read-intake-1").json()
    response = client.get(f"{API}/{created['lead_id']}", headers=headers())
    assert response.status_code == 200
    assert response.json()["source"] == "website_form"
    assert response.json()["status"] == "new"
