"""手工新建线索：成功路径、默认值、合法边界与"任何输入都不许 500"的输入硬化。"""

from __future__ import annotations

import pytest

from helpers import (
    ACTOR,
    API,
    ORG_A,
    ORG_B,
    SITE,
    count_leads,
    create_lead,
    get_lead_row,
    headers,
)

TS_RE = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$"


def test_create_with_full_payload_roundtrips(client, session):
    body = create_lead(client)
    assert body["source"] == "walk_in"
    assert body["source_detail"] == "前台到访"
    assert body["company_name"] == "示范一号科技有限公司"
    assert body["contact_name"] == "张示范"
    assert body["mobile"] == "13800000001"
    assert body["demand_summary"].startswith("需要 20 个工位")
    assert body["initial_score"] == 60
    assert body["status"] == "new"
    assert body["org_id"] == ORG_A
    assert body["site_id"] == SITE
    assert body["created_by"] == ACTOR
    assert body["updated_by"] == ACTOR
    assert body["owner_user_id"] is None
    assert body["assigned_at"] is None
    assert body["follow_up_due_at"] is None
    assert body["deleted_at"] is None

    row = get_lead_row(session, body["id"])
    assert row is not None
    assert str(row["org_id"]) == ORG_A
    assert row["status"] == "new"


def test_timestamps_are_utc_with_z(client):
    body = create_lead(client)
    import re

    assert re.match(TS_RE, body["created_at"]), body["created_at"]
    assert re.match(TS_RE, body["updated_at"]), body["updated_at"]


def test_source_defaults_to_walk_in_and_is_normalized(client):
    minimal = client.post(API, json={"company_name": "只有公司名"}, headers=headers())
    assert minimal.status_code == 201
    assert minimal.json()["source"] == "walk_in"

    upper = client.post(
        API, json={"company_name": "大写来源", "source": "PARTNER"}, headers=headers()
    )
    assert upper.status_code == 201
    assert upper.json()["source"] == "partner"


def test_all_fields_optional_but_unknown_fields_rejected(client):
    ok = client.post(API, json={}, headers=headers())
    assert ok.status_code == 201
    body = ok.json()
    assert body["source"] == "walk_in"
    assert body["company_name"] is None

    bad = client.post(
        API, json={"company_name": "示范", "nickname": "拼错的字段"}, headers=headers()
    )
    assert bad.status_code == 422
    payload = bad.json()["error"]
    assert payload["code"] == "CRM_VALIDATION_ERROR"
    assert any("nickname" in item["field"] for item in payload["details"]["errors"])


def test_explicit_nulls_are_accepted_without_500(client):
    payload = {
        "source": None,
        "source_detail": None,
        "company_name": None,
        "contact_name": None,
        "mobile": None,
        "demand_summary": None,
        "initial_score": None,
    }
    response = client.post(API, json=payload, headers=headers())
    assert response.status_code == 201
    assert response.json()["company_name"] is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("company_name", "示" * 201),
        ("source", "s" * 33),
        ("source_detail", "d" * 501),
        ("contact_name", "c" * 101),
        ("mobile", "1" * 33),
        ("demand_summary", "需" * 2001),
    ],
)
def test_overlong_fields_rejected_with_422(client, field, value):
    response = client.post(
        API, json={"company_name": "示范", field: value}, headers=headers()
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"


@pytest.mark.parametrize("mobile", ["abc", "123", "1380000000a", "++8613800000000"])
def test_invalid_mobile_rejected(client, mobile):
    response = client.post(
        API, json={"company_name": "示范", "mobile": mobile}, headers=headers()
    )
    assert response.status_code == 422


@pytest.mark.parametrize("score", [-1, 101, 10**30, -(10**30)])
def test_initial_score_out_of_range_or_huge_rejected(client, score):
    response = client.post(
        API, json={"company_name": "示范", "initial_score": score}, headers=headers()
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"


def test_score_boundaries_accepted(client):
    for score in (0, 100):
        response = client.post(
            API, json={"company_name": "边界", "initial_score": score}, headers=headers()
        )
        assert response.status_code == 201
        assert response.json()["initial_score"] == score


@pytest.mark.parametrize(
    "body",
    [
        [],
        ["not", "object"],
        "string-body",
        12345,
        None,
        True,
    ],
)
def test_non_object_json_body_never_500(client, body):
    response = client.post(API, json=body, headers=headers())
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"


def test_missing_body_is_422_not_500(client):
    response = client.post(API, headers=headers())
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"


def test_malformed_json_is_422_not_500(client):
    response = client.post(
        API,
        content=b'{"company_name": "x", }',
        headers={**headers(), "Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"


def test_create_requires_write_permission(client):
    response = client.post(
        API,
        json={"company_name": "示范"},
        headers=headers(perms="crm.lead.read crm.lead.intake"),
    )
    assert response.status_code == 403
    error = response.json()["error"]
    assert error["code"] == "CRM_PERMISSION_DENIED"
    assert error["details"]["required_permission"] == "crm.lead.write"


def test_wildcard_permission_allows_create(client):
    response = client.post(
        API, json={"company_name": "通配"}, headers=headers(perms="*")
    )
    assert response.status_code == 201


def test_other_org_cannot_see_created_lead(client):
    created = create_lead(client)
    response = client.get(f"{API}/{created['id']}", headers=headers(org=ORG_B))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_LEAD_NOT_FOUND"


def test_created_lead_count_is_one(client, session):
    create_lead(client)
    create_lead(client, company_name="第二家")
    assert count_leads(session) == 2


# --------------------------------------------------------------------------
# "任何输入都不许 500" 的补充：PostgreSQL 存不进去的文本 / 归一化后超宽
# --------------------------------------------------------------------------
@pytest.mark.parametrize(
    "field",
    ["source", "source_detail", "company_name", "contact_name", "demand_summary"],
)
def test_nul_in_text_is_422_not_500(client, session, field):
    """``\\u0000`` 能通过 JSON 解析，但 PostgreSQL text 不能存；必须在校验层挡住。

    之前它会在 INSERT 时抛 psycopg.DataError，被兜底 handler 渲染成 500。
    """
    body = {"company_name": "占位"}
    body[field] = "a\x00b"
    response = client.post(API, json=body, headers=headers())
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"
    assert any(field in item["field"] for item in response.json()["error"]["details"]["errors"])
    assert count_leads(session) == 0


def test_blank_strings_are_stored_as_null(client):
    """全空白字符串 strip 后按未填处理（schema docstring 的口径）。"""
    response = client.post(
        API,
        json={"company_name": "   ", "contact_name": "\t", "source_detail": "  "},
        headers=headers(),
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["company_name"] is None
    assert body["contact_name"] is None
    assert body["source_detail"] is None
    assert body["source"] == "walk_in"


@pytest.mark.parametrize("multiplier", [16, 32])
def test_source_unicode_lowercase_expansion_never_500(client, session, multiplier):
    """``"İ".lower()`` 是 2 个字符：32 个大写 İ 归一化后会撑破 VARCHAR(32)。"""
    response = client.post(
        API, json={"source": "İ" * multiplier}, headers=headers()
    )
    if multiplier * 2 > 32:
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "CRM_VALIDATION_ERROR"
        assert count_leads(session) == 0
    else:
        assert response.status_code == 201, response.text
        assert len(response.json()["source"]) <= 32

