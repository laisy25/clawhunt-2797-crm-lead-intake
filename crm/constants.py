"""本单范围内的枚举与边界值（唯一事实来源，schema / service / 迁移约束都引用这里）。

改名或增删状态时，必须同时改 ``migrations/versions/0001_crm_lead.py`` 里的 CHECK 约束，
否则 ``alembic check`` 会报出模型与库不一致。
"""

from __future__ import annotations

#: 线索状态。本工单只固定了 ``new`` 与 ``assigned`` 两个值：
#: intake 入库后必为 ``new``，删除仅允许 ``new / disqualified / recycled``。
LEAD_STATUSES: tuple[str, ...] = (
    "new",
    "assigned",
    "contacted",
    "qualified",
    "proposal",
    "negotiation",
    "won",
    "lost",
    "disqualified",
    "recycled",
)

#: 允许软删除的状态。其余状态（已分配 / 跟进中 / 成交 / 关闭）一律 409。
DELETABLE_STATUSES: frozenset[str] = frozenset({"new", "disqualified", "recycled"})

#: 内部入库接口接受的来源（工单逐字给出，不含 walk_in）。
INTAKE_SOURCES: tuple[str, ...] = ("website_form", "mini_program", "event", "partner")

#: 手工新建允许的默认来源。手工创建不做枚举限制（walk_in / referral / 展会等都可能），
#: 只要求非空且长度受控；未传时按 walk_in 记。
DEFAULT_MANUAL_SOURCE = "walk_in"

#: PATCH 不允许修改的字段：由线索状态流转工单的分配 / 跟进接口负责写入。
#: 传入（哪怕是 null）直接 422 ``CRM_LEAD_FIELD_IMMUTABLE``。
IMMUTABLE_PATCH_FIELDS: tuple[str, ...] = (
    "status",
    "owner_user_id",
    "assigned_at",
    "follow_up_due_at",
)

#: 其余不可经 PATCH 覆盖的列（主键、租户、审计字段）。
PROTECTED_PATCH_FIELDS: tuple[str, ...] = (
    "id",
    "org_id",
    "site_id",
    "created_at",
    "created_by",
    "updated_at",
    "updated_by",
    "deleted_at",
    "deleted_by",
    "intake_idempotency_key",
    "intake_caller",
)

FIELD_LIMITS: dict[str, int] = {
    "source": 32,
    "source_detail": 500,
    "company_name": 200,
    "contact_name": 100,
    "mobile": 32,
    "demand_summary": 2000,
}

#: 请求头上限：超长直接 422，绝不让它落到数据库列上变成 500。
#: ``Idempotency-Key`` 的长度由 service 的幂等键校验负责（返回
#: ``CRM_IDEMPOTENCY_KEY_INVALID``，不是 ``CRM_HEADER_TOO_LONG``），故不在此表。
HEADER_LIMITS: dict[str, int] = {
    "X-Org-Id": 64,
    "X-Site-Id": 64,
    "X-Actor-Id": 64,
    "X-Caller-Service": 64,
    "X-Actor-Permissions": 4096,
}

#: 权限码。
PERM_READ = "crm.lead.read"
PERM_WRITE = "crm.lead.write"
PERM_DELETE = "crm.lead.delete"
PERM_INTAKE = "crm.lead.intake"

#: Redis 幂等键前缀：``crm:idem:lead:{key}``。键本身是 hash，field=org_id，
#: 避免同一 key 被两个 org 命中时把 A 的线索返回给 B。
IDEMPOTENCY_KEY_PREFIX = "crm:idem:lead:"
