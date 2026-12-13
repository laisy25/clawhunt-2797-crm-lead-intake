"""迁移：升级 / 降级 / 再升级、与模型一致性（alembic check）、库级约束。"""

from __future__ import annotations

import psycopg
import pytest

from helpers import (
    alembic_check,
    alembic_downgrade,
    alembic_upgrade,
    table_columns,
    table_names,
)

EXPECTED_COLUMNS = [
    "id",
    "org_id",
    "site_id",
    "source",
    "source_detail",
    "company_name",
    "contact_name",
    "mobile",
    "demand_summary",
    "initial_score",
    "status",
    "owner_user_id",
    "assigned_at",
    "follow_up_due_at",
    "intake_idempotency_key",
    "intake_caller",
    "created_at",
    "created_by",
    "updated_at",
    "updated_by",
    "deleted_at",
    "deleted_by",
]


def test_upgrade_downgrade_upgrade_and_check(scratch_db):
    alembic_upgrade(scratch_db.url)
    assert table_names(scratch_db.dsn) == ["alembic_version", "crm_lead"]
    assert table_columns(scratch_db.dsn) == EXPECTED_COLUMNS

    alembic_downgrade(scratch_db.url, "base")
    assert table_names(scratch_db.dsn) == ["alembic_version"]

    alembic_upgrade(scratch_db.url)
    assert table_names(scratch_db.dsn) == ["alembic_version", "crm_lead"]
    alembic_check(scratch_db.url)


def test_indexes_and_constraints_exist(scratch_db):
    alembic_upgrade(scratch_db.url)
    with psycopg.connect(scratch_db.dsn) as conn:
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT indexname FROM pg_indexes WHERE tablename = 'crm_lead'"
            ).fetchall()
        }
        constraints = {
            row[0]
            for row in conn.execute(
                "SELECT conname FROM pg_constraint WHERE conrelid = 'crm_lead'::regclass"
            ).fetchall()
        }
    assert {
        "ix_crm_lead_org_status_created",
        "ix_crm_lead_org_updated",
        "pk_crm_lead",
    } <= indexes
    assert {
        "ck_crm_lead_status",
        "ck_crm_lead_initial_score_range",
        "ck_crm_lead_source_not_blank",
    } <= constraints


def test_server_defaults_apply(scratch_db):
    alembic_upgrade(scratch_db.url)
    with psycopg.connect(scratch_db.dsn, autocommit=True) as conn:
        row = conn.execute(
            "INSERT INTO crm_lead (org_id, source) "
            "VALUES ('11111111-1111-4111-8111-111111111111', 'walk_in') "
            "RETURNING id, status, created_at, updated_at, deleted_at"
        ).fetchone()
        assert row is not None
        assert row[1] == "new"
        assert row[2].tzinfo is not None
        assert row[3].tzinfo is not None
        assert row[4] is None


@pytest.mark.parametrize(
    ("sql", "fragment"),
    [
        (
            "INSERT INTO crm_lead (org_id, source, status) VALUES "
            "('11111111-1111-4111-8111-111111111111', 'walk_in', 'bogus')",
            "ck_crm_lead_status",
        ),
        (
            "INSERT INTO crm_lead (org_id, source, initial_score) VALUES "
            "('11111111-1111-4111-8111-111111111111', 'walk_in', 101)",
            "ck_crm_lead_initial_score_range",
        ),
        (
            "INSERT INTO crm_lead (org_id, source) VALUES "
            "('11111111-1111-4111-8111-111111111111', '   ')",
            "ck_crm_lead_source_not_blank",
        ),
    ],
)
def test_check_constraints_reject_bad_rows(scratch_db, sql, fragment):
    alembic_upgrade(scratch_db.url)
    with psycopg.connect(scratch_db.dsn, autocommit=True) as conn:
        with pytest.raises(psycopg.errors.CheckViolation) as excinfo:
            conn.execute(sql)
    assert fragment in str(excinfo.value)


def test_migration_is_reversible_with_data(scratch_db):
    """降级前表里有数据也能干净降级（DDL 事务化，不留残余）。"""
    alembic_upgrade(scratch_db.url)
    with psycopg.connect(scratch_db.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO crm_lead (org_id, source) VALUES "
            "('11111111-1111-4111-8111-111111111111', 'walk_in')"
        )
    alembic_downgrade(scratch_db.url, "base")
    assert "crm_lead" not in table_names(scratch_db.dsn)
