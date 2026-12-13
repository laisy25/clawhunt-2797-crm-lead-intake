"""pytest 夹具：真 PostgreSQL 建库 + 真 Alembic 迁移 + fakeredis 代替 Redis。

- 数据库：每个测试会话随机建一个库（``CRM_TEST_ADMIN_DSN`` 指向本机超级用户），
  跑 ``alembic upgrade head`` 建表，不用 ``create_all`` 兜底。
- Redis：本机没有 redis-server，测试用 fakeredis（协议一致的内存实现）覆盖
  ``crm.redis_store.get_redis`` 依赖；生产走 ``CRM_REDIS_URL``，代码路径相同。
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator

import fakeredis
import psycopg
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import (  # noqa: E402
    alembic_upgrade,
    create_database,
    drop_database,
)

os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
os.environ.setdefault("no_proxy", "127.0.0.1,localhost")

TRUNCATE_SQL = "TRUNCATE TABLE crm_lead"


@pytest.fixture(scope="session")
def test_db() -> Iterator:
    db = create_database("crm2797_test")
    os.environ["CRM_DATABASE_URL"] = db.url
    alembic_upgrade(db.url)
    try:
        yield db
    finally:
        from crm.db import dispose_all

        dispose_all()
        drop_database(db)


@pytest.fixture(autouse=True)
def pin_env(test_db, monkeypatch) -> None:
    monkeypatch.setenv("CRM_DATABASE_URL", test_db.url)
    monkeypatch.setenv("CRM_REDIS_URL", "redis://127.0.0.1:6379/0")
    monkeypatch.setenv("CRM_IAM_MODE", "stub")
    monkeypatch.setenv("CRM_API_PREFIX", "/api")
    monkeypatch.setenv("CRM_IDEM_TTL_SECONDS", "86400")
    monkeypatch.setenv("CRM_IDEM_PENDING_TTL_SECONDS", "60")
    monkeypatch.setenv("CRM_IDEM_WAIT_MS", "2000")
    monkeypatch.delenv("CRM_NOW", raising=False)


@pytest.fixture(autouse=True)
def clean_tables(test_db) -> Iterator[None]:
    with psycopg.connect(test_db.dsn, autocommit=True) as conn:
        conn.execute(TRUNCATE_SQL)
    yield


@pytest.fixture()
def scratch_db() -> Iterator:
    """迁移测试专用空库，一个用例一个库，避免互相看到对方建的表。"""
    db = create_database("crm2797_mig")
    try:
        yield db
    finally:
        from crm.db import dispose_all

        dispose_all()
        drop_database(db)


@pytest.fixture()
def fake_redis():
    client = fakeredis.FakeRedis(decode_responses=True)
    client.flushall()
    yield client
    client.flushall()


@pytest.fixture(scope="session")
def app(test_db):
    from crm.main import create_app

    return create_app()


@pytest.fixture()
def client(app, fake_redis) -> Iterator[TestClient]:
    from crm.redis_store import get_redis

    app.dependency_overrides[get_redis] = lambda: fake_redis
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture()
def session(test_db):
    from crm.db import get_sessionmaker

    db = get_sessionmaker(test_db.url)()
    try:
        yield db
    finally:
        db.close()
