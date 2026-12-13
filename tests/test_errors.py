"""统一错误信封：405 / 未预期异常 500 / 参数校验结构。"""

from __future__ import annotations

import pytest

from helpers import API, create_lead, headers


def test_method_not_allowed_envelope(client):
    created = create_lead(client)
    response = client.put(f"{API}/{created['id']}", json={}, headers=headers())
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "CRM_METHOD_NOT_ALLOWED"


def test_validation_error_has_structured_details(client):
    response = client.post(
        API, json={"company_name": "示" * 201}, headers=headers()
    )
    assert response.status_code == 422
    body = response.json()["error"]
    assert body["code"] == "CRM_VALIDATION_ERROR"
    assert isinstance(body["details"]["errors"], list)
    assert body["details"]["errors"][0]["field"].startswith("body.")


def test_unexpected_exception_returns_json_envelope_not_traceback(app, monkeypatch):
    from fastapi.testclient import TestClient

    from crm.services import lead_service

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(lead_service, "create_lead", boom)
    # raise_server_exceptions=False：模拟真实服务器（uvicorn）行为，500 由 handler 渲染。
    with TestClient(app, raise_server_exceptions=False) as raw_client:
        response = raw_client.post(API, json={"company_name": "x"}, headers=headers())
    assert response.status_code == 500
    body = response.json()
    assert body["error"]["code"] == "CRM_INTERNAL_ERROR"
    assert "boom" not in response.text
    assert "Traceback" not in response.text
    assert body["error"]["details"]["path"] == API


def test_unknown_route_404_envelope(client):
    response = client.get("/api/does-not-exist", headers=headers())
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_ROUTE_NOT_FOUND"


def test_healthz_does_not_require_auth(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_iam_mode_must_be_stub(monkeypatch):
    from crm.config import ConfigError, load_settings

    monkeypatch.setenv("CRM_IAM_MODE", "real")
    with pytest.raises(ConfigError):
        load_settings()


def test_missing_database_url_raises(monkeypatch):
    from crm.config import ConfigError, load_settings

    monkeypatch.delenv("CRM_DATABASE_URL", raising=False)
    with pytest.raises(ConfigError):
        load_settings()


def test_invalid_ttl_env_raises(monkeypatch):
    from crm.config import ConfigError, load_settings

    monkeypatch.setenv("CRM_IDEM_TTL_SECONDS", "not-a-number")
    with pytest.raises(ConfigError):
        load_settings()


def test_declared_routes_are_stable(client):
    """锁住端点数与路径：后续工单改路由必须先改这里，避免评审对不上工单。"""
    paths = {
        path: sorted(methods)
        for path, methods in client.app.openapi()["paths"].items()
        if path.startswith("/api")
    }
    assert paths == {
        "/api/crm/leads": ["post"],
        "/api/crm/leads/intake": ["post"],
        "/api/crm/leads/{lead_id}": ["delete", "get", "patch"],
    }
