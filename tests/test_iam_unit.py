"""小单元：IAM 解析、时间序列化、指纹稳定性。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from crm.iam import parse_permissions
from crm.schemas import LeadIntake


def test_parse_permissions_variants():
    assert parse_permissions(None) == frozenset()
    assert parse_permissions("") == frozenset()
    assert parse_permissions("crm.lead.read") == frozenset({"crm.lead.read"})
    assert parse_permissions("crm.lead.read,crm.lead.write") == frozenset(
        {"crm.lead.read", "crm.lead.write"}
    )
    assert parse_permissions("crm.lead.read  crm.lead.write") == frozenset(
        {"crm.lead.read", "crm.lead.write"}
    )
    assert parse_permissions(" ,  ") == frozenset()


def test_iso_utc_converts_offsets():
    from crm.errors import iso_utc

    assert iso_utc(None) is None
    shanghai = datetime(2026, 3, 1, 8, 0, tzinfo=timezone(timedelta(hours=8)))
    assert iso_utc(shanghai) == "2026-03-01T00:00:00Z"
    assert iso_utc(datetime(2026, 3, 1, 0, 0, tzinfo=UTC)) == "2026-03-01T00:00:00Z"


def test_payload_fingerprint_is_stable_and_normalizes_source():
    from crm.services.lead_service import payload_fingerprint

    first = LeadIntake(source="website_form", company_name="示范", contact_name="张三")
    second = LeadIntake(source="WEBSITE_FORM", contact_name="张三", company_name="示范")
    third = LeadIntake(source="website_form", company_name="另一家", contact_name="张三")
    assert payload_fingerprint(first) == payload_fingerprint(second)
    assert payload_fingerprint(first) != payload_fingerprint(third)


def test_clock_accepts_frozen_now(monkeypatch):
    from crm.clock import now_utc

    monkeypatch.setenv("CRM_NOW", "2026-03-01T00:00:00Z")
    assert now_utc() == datetime(2026, 3, 1, tzinfo=UTC)


@pytest.mark.parametrize("value", ["", "not-a-date", "2026-03-01T00:00:00"])
def test_clock_rejects_bad_frozen_now(monkeypatch, value):
    from crm.clock import now_utc
    from crm.config import ConfigError

    monkeypatch.setenv("CRM_NOW", value)
    if value == "":
        assert now_utc().tzinfo is not None
    else:
        with pytest.raises(ConfigError):
            now_utc()
