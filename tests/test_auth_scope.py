"""数据范围与权限：缺 org 一律失败关闭，缺权限 403，超长/非法请求头 422。"""

from __future__ import annotations

import pytest

from helpers import API, ORG_A, create_lead, headers


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("post", API, {"json": {"company_name": "x"}}),
        ("post", f"{API}/intake", {"json": {"source": "website_form"}}),
        ("get", f"{API}/99999999-9999-4999-8999-999999999999", {}),
        (
            "patch",
            f"{API}/99999999-9999-4999-8999-999999999999",
            {"json": {"updated_at": "2026-01-01T00:00:00Z"}},
        ),
        ("delete", f"{API}/99999999-9999-4999-8999-999999999999", {}),
    ],
)
def test_missing_org_header_fails_closed(client, method, path, kwargs):
    response = getattr(client, method)(
        path, headers={"X-Actor-Permissions": "crm.lead.read crm.lead.write crm.lead.delete crm.lead.intake"}, **kwargs
    )
    assert response.status_code == 401, response.text
    error = response.json()["error"]
    assert error["code"] == "CRM_AUTH_CONTEXT_MISSING"
    assert error["details"]["header"] == "X-Org-Id"


@pytest.mark.parametrize("org", ["", "   "])
def test_blank_org_header_is_missing_scope_401(client, org):
    """空白 org 与没带一样：失败关闭，不放行全租户。"""
    response = client.post(
        API, json={"company_name": "x"}, headers={**headers(), "X-Org-Id": org}
    )
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "CRM_AUTH_CONTEXT_MISSING"


@pytest.mark.parametrize("org", ["not-a-uuid", "1" * 40])
def test_invalid_org_header_is_422(client, org):
    response = client.post(
        API, json={"company_name": "x"}, headers={**headers(), "X-Org-Id": org}
    )
    assert response.status_code == 422, response.text
    code = response.json()["error"]["code"]
    assert code in {"CRM_AUTH_CONTEXT_INVALID", "CRM_HEADER_TOO_LONG"}


def test_overlong_org_header_is_422(client):
    response = client.post(
        API,
        json={"company_name": "x"},
        headers={**headers(), "X-Org-Id": "1" * 200},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_HEADER_TOO_LONG"


def test_overlong_permission_header_is_422(client):
    response = client.post(
        API,
        json={"company_name": "x"},
        headers={"X-Org-Id": ORG_A, "X-Actor-Permissions": "a" * 5000},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_HEADER_TOO_LONG"


def test_invalid_actor_and_site_headers_are_422(client):
    for header in ("X-Actor-Id", "X-Site-Id"):
        response = client.post(
            API, json={"company_name": "x"}, headers={**headers(), header: "bad-uuid"}
        )
        assert response.status_code == 422, header
        assert response.json()["error"]["code"] == "CRM_AUTH_CONTEXT_INVALID"
        assert response.json()["error"]["details"]["header"] == header


def test_empty_permissions_are_403(client):
    response = client.post(
        API, json={"company_name": "x"}, headers={"X-Org-Id": ORG_A}
    )
    assert response.status_code == 403
    assert response.json()["error"]["details"]["required_permission"] == "crm.lead.write"


def test_wildcard_permission_grants_all(client):
    created = create_lead(client)
    response = client.get(f"{API}/{created['id']}", headers=headers(perms="*"))
    assert response.status_code == 200


def test_unknown_permission_is_ignored(client):
    created = create_lead(client)
    response = client.get(
        f"{API}/{created['id']}", headers=headers(perms="crm.other.read")
    )
    assert response.status_code == 403
