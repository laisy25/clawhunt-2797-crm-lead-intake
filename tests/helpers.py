"""测试辅助：一次性 PostgreSQL 库、Alembic 调用、请求头与造数封装。"""

from __future__ import annotations

import os
import pathlib
import uuid
from dataclasses import dataclass
from typing import Any

import psycopg
from alembic import command
from alembic.config import Config

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]

ADMIN_DSN = os.environ.get(
    "CRM_TEST_ADMIN_DSN", "postgresql://postgres@127.0.0.1:55440/postgres"
).strip()

API = "/api/crm/leads"

# 本单演示数据全部虚构：公司名、联系人、手机号均为占位值，不含真实个人信息。
ORG_A = "11111111-1111-4111-8111-111111111111"
ORG_B = "22222222-2222-4222-8222-222222222222"
ACTOR = "33333333-3333-4333-8333-333333333333"
SITE = "44444444-4444-4444-8444-444444444444"

ALL_PERMS = "crm.lead.read crm.lead.write crm.lead.delete crm.lead.intake"


@dataclass(frozen=True)
class TestDb:
    name: str
    dsn: str
    url: str


def _base_dsn() -> str:
    return ADMIN_DSN.rsplit("/", 1)[0]


def create_database(prefix: str) -> TestDb:
    name = f"{prefix}_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    return TestDb(
        name=name,
        dsn=f"{_base_dsn()}/{name}",
        url=f"postgresql+psycopg://{_base_dsn().split('://', 1)[1]}/{name}",
    )


def drop_database(db: TestDb) -> None:
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (db.name,),
        )
        conn.execute(f'DROP DATABASE IF EXISTS "{db.name}"')


def alembic_config(url: str) -> Config:
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    config.attributes["configure_logger"] = False
    os.environ["CRM_DATABASE_URL"] = url
    return config


def alembic_upgrade(url: str, revision: str = "head") -> None:
    command.upgrade(alembic_config(url), revision)


def alembic_downgrade(url: str, revision: str) -> None:
    command.downgrade(alembic_config(url), revision)


def alembic_check(url: str) -> None:
    command.check(alembic_config(url))


def table_columns(dsn: str, table: str = "crm_lead") -> list[str]:
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = %s ORDER BY ordinal_position",
            (table,),
        ).fetchall()
    return [row[0] for row in rows]


def table_names(dsn: str) -> list[str]:
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' ORDER BY table_name"
        ).fetchall()
    return [row[0] for row in rows]


def headers(
    org: str = ORG_A,
    perms: str = ALL_PERMS,
    *,
    actor: str | None = ACTOR,
    site: str | None = SITE,
    caller: str | None = None,
) -> dict[str, str]:
    result: dict[str, str] = {"X-Org-Id": org, "X-Actor-Permissions": perms}
    if actor is not None:
        result["X-Actor-Id"] = actor
    if site is not None:
        result["X-Site-Id"] = site
    if caller is not None:
        result["X-Caller-Service"] = caller
    return result


SAMPLE_LEAD: dict[str, Any] = {
    "source": "walk_in",
    "source_detail": "前台到访",
    "company_name": "示范一号科技有限公司",
    "contact_name": "张示范",
    "mobile": "13800000001",
    "demand_summary": "需要 20 个工位，计划下季度入驻",
    "initial_score": 60,
}


def create_lead(client, **overrides: Any) -> dict:
    payload = dict(SAMPLE_LEAD)
    payload.update(overrides)
    response = client.post(API, json=payload, headers=headers())
    assert response.status_code == 201, response.text
    return response.json()


def create_intake(
    client,
    key: str,
    *,
    org: str = ORG_A,
    payload: dict[str, Any] | None = None,
    caller: str | None = "website",
):
    body = {
        "source": "website_form",
        "source_detail": "官网表单",
        "company_name": "示范二号机器人有限公司",
        "contact_name": "李示范",
        "mobile": "13800000002",
        "demand_summary": "咨询会员权益",
        "initial_score": 30,
    }
    if payload:
        body.update(payload)
    return client.post(
        f"{API}/intake",
        json=body,
        headers={**headers(org=org, perms="crm.lead.intake", caller=caller), "Idempotency-Key": key},
    )


def set_lead_status(session, lead_id: str, status: str, **values: Any) -> None:
    """直接改库：status / owner / assigned_at 只能由状态流转工单写，测试造场景用。"""
    from sqlalchemy import text

    assignments = ["status = :status"]
    params: dict[str, Any] = {"status": status, "lead_id": lead_id}
    for index, (column, value) in enumerate(values.items()):
        assignments.append(f"{column} = :v{index}")
        params[f"v{index}"] = value
    session.execute(
        text(f"UPDATE crm_lead SET {', '.join(assignments)} WHERE id = :lead_id"), params
    )
    session.commit()


def count_leads(session) -> int:
    from sqlalchemy import text

    return int(session.execute(text("SELECT count(*) FROM crm_lead")).scalar_one())


def get_lead_row(session, lead_id: str) -> dict[str, Any] | None:
    from sqlalchemy import text

    row = session.execute(
        text("SELECT * FROM crm_lead WHERE id = :lead_id"), {"lead_id": lead_id}
    ).mappings().first()
    return dict(row) if row else None

