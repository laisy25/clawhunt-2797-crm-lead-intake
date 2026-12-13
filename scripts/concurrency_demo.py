"""并发演示（真实 uvicorn + 真 PostgreSQL + fakeredis）：

1. 8 个请求拿同一个 ``updated_at`` 同时 PATCH → 只有 1 个 200，其余 409；
2. 8 个请求用同一个 ``Idempotency-Key`` 同时 intake → 同一个 lead_id，库中 1 条。
"""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor

import httpx
import psycopg

BASE = os.environ.get("CRM_DEMO_BASE", "http://127.0.0.1:8097")
LEADS = f"{BASE}/api/crm/leads"
ORG_A = "11111111-1111-4111-8111-111111111111"
ACTOR = "33333333-3333-4333-8333-333333333333"
PERMS = "crm.lead.read crm.lead.write crm.lead.intake"


def dsn() -> str:
    url = os.environ.get(
        "CRM_DATABASE_URL", "postgresql+psycopg://postgres@127.0.0.1:55440/crm2797_demo"
    )
    return url.replace("postgresql+psycopg://", "postgresql://")


def headers(perms: str = PERMS, **extra: str) -> dict[str, str]:
    result = {
        "X-Org-Id": ORG_A,
        "X-Actor-Id": ACTOR,
        "X-Actor-Permissions": perms,
        "Content-Type": "application/json",
    }
    result.update(extra)
    return result


def main() -> None:
    token = os.urandom(4).hex()
    with httpx.Client(timeout=20.0, trust_env=False) as client:
        created = client.post(
            LEADS,
            headers=headers(),
            json={"company_name": "并发改名目标", "contact_name": "赵示范"},
        ).json()
        lead_id = created["id"]
        expected = created["updated_at"]

        def patch_worker(index: int) -> tuple[int, str]:
            response = client.patch(
                f"{LEADS}/{lead_id}",
                headers=headers(),
                json={"updated_at": expected, "company_name": f"并发-{index}"},
            )
            return response.status_code, response.json().get("error", {}).get("code", "")

        with ThreadPoolExecutor(max_workers=8) as pool:
            patch_results = list(pool.map(patch_worker, range(8)))
        print("PATCH 并发（同一 updated_at）：")
        print("  " + json.dumps(patch_results, ensure_ascii=False))
        ok = [item for item in patch_results if item[0] == 200]
        conflicts = [item for item in patch_results if item[0] == 409]
        assert len(ok) == 1, patch_results
        assert len(conflicts) == 7, patch_results
        assert all(code == "CRM_LEAD_VERSION_CONFLICT" for _, code in conflicts)

        key = f"concurrent-{token}"
        body = {
            "source": "partner",
            "source_detail": "合作方推送",
            "company_name": "并发入库有限公司",
            "contact_name": "钱示范",
            "mobile": "13800000003",
        }

        def intake_worker(_index: int) -> tuple[int, str, bool]:
            response = client.post(
                f"{LEADS}/intake",
                headers=headers(
                    perms="crm.lead.intake", **{"Idempotency-Key": key}
                ),
                json=body,
            )
            payload = response.json()
            return (
                response.status_code,
                payload.get("lead_id", ""),
                payload.get("duplicate", False),
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            intake_results = list(pool.map(intake_worker, range(8)))
        print("intake 并发（同一 Idempotency-Key）：")
        print("  " + json.dumps(intake_results, ensure_ascii=False))
        lead_ids = {item[1] for item in intake_results}
        statuses = sorted(item[0] for item in intake_results)
        assert len(lead_ids) == 1, intake_results
        assert statuses.count(201) == 1, intake_results
        assert statuses.count(200) == 7, intake_results
        assert sum(1 for item in intake_results if item[2]) == 7

        with psycopg.connect(dsn()) as conn:
            rows = conn.execute(
                "SELECT count(*) FROM crm_lead WHERE intake_idempotency_key = %s",
                (key,),
            ).fetchone()[0]
            winners = conn.execute(
                "SELECT company_name FROM crm_lead WHERE id = %s", (lead_id,)
            ).fetchone()[0]
        print(f"库内：intake rows={rows}（应为 1）；PATCH 最终 company_name={winners}")
        assert rows == 1, rows
        assert winners.startswith("并发-"), winners
    print("并发演示全部通过")


if __name__ == "__main__":
    main()
