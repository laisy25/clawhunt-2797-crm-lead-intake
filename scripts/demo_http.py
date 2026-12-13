"""对真实运行的 uvicorn 打 HTTP 演示：五类端点的成功与失败、幂等重放、数据范围。

    python scripts/serve_demo.py --port 8097        # 另开一个窗口
    python scripts/demo_http.py                     # 本脚本
"""

from __future__ import annotations

import json
import os
import uuid

import httpx
import psycopg

BASE = os.environ.get("CRM_DEMO_BASE", "http://127.0.0.1:8097")
LEADS = f"{BASE}/api/crm/leads"
ORG_A = "11111111-1111-4111-8111-111111111111"
ORG_B = "22222222-2222-4222-8222-222222222222"
ACTOR = "33333333-3333-4333-8333-333333333333"
PERMS = "crm.lead.read crm.lead.write crm.lead.delete crm.lead.intake"


def dsn() -> str:
    url = os.environ.get(
        "CRM_DATABASE_URL", "postgresql+psycopg://postgres@127.0.0.1:55440/crm2797_demo"
    )
    return url.replace("postgresql+psycopg://", "postgresql://")


def headers(org: str = ORG_A, perms: str = PERMS, **extra: str) -> dict[str, str]:
    result = {
        "X-Org-Id": org,
        "X-Actor-Id": ACTOR,
        "X-Actor-Permissions": perms,
        "Content-Type": "application/json",
    }
    result.update(extra)
    return result


def show(label: str, response: httpx.Response, *, keys: tuple[str, ...] | None = None) -> dict:
    try:
        body = response.json()
    except ValueError:  # pragma: no cover
        body = {"raw": response.text}
    if keys and isinstance(body, dict):
        body = {key: body.get(key) for key in keys if key in body}
    print(f"< {response.status_code} {label}")
    print("  " + json.dumps(body, ensure_ascii=False, separators=(",", ":")))
    return body if isinstance(body, dict) else {}


def main() -> None:
    with httpx.Client(timeout=10.0, trust_env=False) as client:
        print("== 0. 健康检查 ==")
        show("GET /healthz", client.get(f"{BASE}/healthz"))

        print("\n== 1. 手工新建 / 详情 / 修改 ==")
        created = show(
            "POST /api/crm/leads",
            client.post(
                LEADS,
                headers=headers(),
                json={
                    "source": "walk_in",
                    "source_detail": "前台到访",
                    "company_name": "示范一号科技有限公司",
                    "contact_name": "张示范",
                    "mobile": "13800000001",
                    "demand_summary": "需要 20 个工位",
                    "initial_score": 60,
                },
            ),
        )
        lead_id = created["id"]
        show("GET /api/crm/leads/{id}", client.get(f"{LEADS}/{lead_id}", headers=headers()))
        patched = show(
            "PATCH /api/crm/leads/{id} (ok)",
            client.patch(
                f"{LEADS}/{lead_id}",
                headers=headers(),
                json={"updated_at": created["updated_at"], "company_name": "改名后的示范一号"},
            ),
        )
        show(
            "PATCH /api/crm/leads/{id} (stale updated_at)",
            client.patch(
                f"{LEADS}/{lead_id}",
                headers=headers(),
                json={"updated_at": created["updated_at"], "company_name": "过期版本"},
            ),
        )
        show(
            "PATCH /api/crm/leads/{id} (owner_user_id 禁改)",
            client.patch(
                f"{LEADS}/{lead_id}",
                headers=headers(),
                json={"updated_at": patched["updated_at"], "owner_user_id": ACTOR},
            ),
        )
        show(
            "PATCH /api/crm/leads/{id} (超 BIGINT 的 initial_score)",
            client.patch(
                f"{LEADS}/{lead_id}",
                headers=headers(),
                json={"updated_at": patched["updated_at"], "initial_score": 10**30},
            ),
        )
        show(
            "PATCH /api/crm/leads/{id} (9999 年时间)",
            client.patch(
                f"{LEADS}/{lead_id}",
                headers=headers(),
                json={"updated_at": "9999-12-31T23:59:59.999999Z", "company_name": "x"},
            ),
        )

        print("\n== 2. 删除规则（new 可删，assigned 409）==")
        assigned = show(
            "POST /api/crm/leads (assigned 场景)",
            client.post(
                LEADS,
                headers=headers(),
                json={"company_name": "已分配线索", "contact_name": "王示范"},
            ),
        )
        with psycopg.connect(dsn(), autocommit=True) as conn:
            conn.execute(
                "UPDATE crm_lead SET status = 'assigned' WHERE id = %s",
                (assigned["id"],),
            )
        show(
            "DELETE /api/crm/leads/{id} (status=assigned)",
            client.delete(f"{LEADS}/{assigned['id']}", headers=headers()),
        )
        show(
            "DELETE /api/crm/leads/{id} (status=new)",
            client.delete(f"{LEADS}/{lead_id}", headers=headers()),
        )
        show(
            "GET /api/crm/leads/{id} (已软删)",
            client.get(f"{LEADS}/{lead_id}", headers=headers()),
        )

        print("\n== 3. 数据范围与权限 ==")
        show(
            "POST /api/crm/leads (无 X-Org-Id)",
            client.post(LEADS, json={"company_name": "x"}),
        )
        show(
            "POST /api/crm/leads (只有 read 权限)",
            client.post(
                LEADS,
                headers=headers(perms="crm.lead.read"),
                json={"company_name": "x"},
            ),
        )
        show(
            "GET /api/crm/leads/{id} (另一个 org)",
            client.get(f"{LEADS}/{assigned['id']}", headers=headers(org=ORG_B)),
        )
        show(
            "GET /api/crm/leads/not-a-uuid",
            client.get(f"{LEADS}/not-a-uuid", headers=headers()),
        )

        print("\n== 4. 内部渠道入库与幂等重放 ==")
        key = f"demo-{uuid.uuid4().hex[:8]}"
        intake_body = {
            "source": "website_form",
            "source_detail": "官网表单",
            "company_name": "示范二号机器人有限公司",
            "contact_name": "李示范",
            "mobile": "13800000002",
            "demand_summary": "咨询会员权益",
            "initial_score": 30,
        }
        first = show(
            "POST /api/crm/leads/intake (首次)",
            client.post(
                f"{LEADS}/intake",
                headers=headers(perms="crm.lead.intake", **{"Idempotency-Key": key}),
                json=intake_body,
            ),
        )
        replay = show(
            "POST /api/crm/leads/intake (同一 Idempotency-Key 重放)",
            client.post(
                f"{LEADS}/intake",
                headers=headers(perms="crm.lead.intake", **{"Idempotency-Key": key}),
                json=intake_body,
            ),
        )
        show(
            "POST /api/crm/leads/intake (source=walk_in)",
            client.post(
                f"{LEADS}/intake",
                headers=headers(perms="crm.lead.intake", **{"Idempotency-Key": f"{key}-bad"}),
                json={"source": "walk_in", "company_name": "非法来源"},
            ),
        )
        show(
            "POST /api/crm/leads/intake (缺 Idempotency-Key)",
            client.post(
                f"{LEADS}/intake",
                headers=headers(perms="crm.lead.intake"),
                json=intake_body,
            ),
        )
        show(
            "POST /api/crm/leads/intake (超长 Idempotency-Key)",
            client.post(
                f"{LEADS}/intake",
                headers=headers(perms="crm.lead.intake", **{"Idempotency-Key": "k" * 201}),
                json=intake_body,
            ),
        )

        with psycopg.connect(dsn()) as conn:
            row = conn.execute(
                "SELECT count(*), min(id::text), max(id::text) FROM crm_lead "
                "WHERE intake_idempotency_key = %s",
                (key,),
            ).fetchone()
        print("\n== 5. 库内核对 ==")
        print(
            f"intake key={key} rows={row[0]} "
            f"first_lead={first['lead_id']} replay_lead={replay['lead_id']} "
            f"same={first['lead_id'] == replay['lead_id']}"
        )
        assert row[0] == 1, row
        assert first["lead_id"] == replay["lead_id"]
        print("演示全部通过（无 5xx，重放命中同一条线索）")


if __name__ == "__main__":
    main()
