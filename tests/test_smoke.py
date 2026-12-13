"""冒烟：应用能起来、迁移建的表能读写、错误信封与健康检查正常。"""

from __future__ import annotations

import asyncio

import httpx

from helpers import API, SAMPLE_LEAD, create_lead, headers


def test_httpx_asgi_transport_create_read_and_intake(app, fake_redis):
    """显式用 httpx 的 ASGI transport 打一遍（TestClient 也基于 httpx，这里不依赖它）。"""
    from crm.redis_store import get_redis

    app.dependency_overrides[get_redis] = lambda: fake_redis
    try:

        async def scenario() -> None:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
                trust_env=False,
            ) as client:
                created = await client.post(API, json=SAMPLE_LEAD, headers=headers())
                assert created.status_code == 201, created.text
                lead_id = created.json()["id"]

                read = await client.get(f"{API}/{lead_id}", headers=headers())
                assert read.status_code == 200
                assert read.json()["id"] == lead_id

                intake = await client.post(
                    f"{API}/intake",
                    json={"source": "website_form", "company_name": "httpx 渠道线索"},
                    headers={
                        **headers(perms="crm.lead.intake"),
                        "Idempotency-Key": "httpx-1",
                    },
                )
                assert intake.status_code == 201, intake.text
                assert intake.json()["lead"]["source"] == "website_form"

        asyncio.run(scenario())
    finally:
        app.dependency_overrides.clear()


def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_create_and_read(client):
    created = create_lead(client)
    assert created["status"] == "new"
    assert created["created_at"].endswith("Z")
    assert created["updated_at"].endswith("Z")

    response = client.get(f"{API}/{created['id']}", headers=headers())
    assert response.status_code == 200
    assert response.json()["company_name"] == SAMPLE_LEAD["company_name"]


def test_missing_org_fails_closed(client):
    response = client.post(API, json=SAMPLE_LEAD, headers={})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "CRM_AUTH_CONTEXT_MISSING"


def test_unknown_route_envelope(client):
    response = client.get("/api/crm/nope", headers=headers())
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_ROUTE_NOT_FOUND"
