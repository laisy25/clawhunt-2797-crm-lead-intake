"""HTTP 层：只做鉴权、参数绑定、状态码与错误映射，业务规则全在 service。

端点（前缀 ``/api/crm/leads``）：

- ``POST   /``          工作人员手工新建           crm.lead.write
- ``POST   /intake``    内部渠道入库（幂等）       crm.lead.intake
- ``GET    /{lead_id}`` 详情                     crm.lead.read
- ``PATCH  /{lead_id}`` 修改（乐观锁）            crm.lead.write
- ``DELETE /{lead_id}`` 软删除                   crm.lead.delete
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request, Response
from redis import Redis
from sqlalchemy.orm import Session

from .. import schemas
from ..constants import PERM_DELETE, PERM_INTAKE, PERM_READ, PERM_WRITE
from ..db import get_db
from ..errors import iso_utc
from ..iam import Principal, get_principal, require
from ..redis_store import IdempotencyStore, get_redis
from ..schemas import DeleteOut, IntakeOut, LeadCreate, LeadIntake, LeadOut, LeadPatch
from ..services import lead_service

router = APIRouter(prefix="/crm/leads", tags=["crm-leads"])


@router.post(
    "",
    response_model=LeadOut,
    status_code=201,
    summary="工作人员手工新建线索",
    responses={422: {"description": "请求参数或权限上下文不合法"}},
)
def create_lead(
    payload: LeadCreate,
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> dict:
    require(principal, PERM_WRITE)
    lead = lead_service.create_lead(session, principal, payload)
    return schemas.serialize_lead(lead)


@router.post(
    "/intake",
    response_model=IntakeOut,
    status_code=201,
    summary="内部渠道线索入库（Idempotency-Key，24 小时内重复提交返回首次创建的线索）",
)
def intake_lead(
    payload: LeadIntake,
    request: Request,
    response: Response,
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    redis_client: Redis = Depends(get_redis),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict:
    require(principal, PERM_INTAKE)
    store = IdempotencyStore(redis_client)
    lead, duplicate = lead_service.intake_lead(
        session, principal, payload, idempotency_key, store
    )
    if duplicate:
        # 重放命中：同一个 lead_id，200 而不是 201，调用方可据此判断"不是新建"。
        response.status_code = 200
    return {
        "lead_id": str(lead.id),
        "duplicate": duplicate,
        "duplicate_hint": None,
        "lead": schemas.serialize_lead(lead),
    }


@router.get(
    "/{lead_id}",
    response_model=LeadOut,
    summary="线索详情",
    responses={404: {"description": "不存在 / 已软删 / 属于其他组织"}},
)
def read_lead(
    lead_id: str,
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> dict:
    require(principal, PERM_READ)
    lead = lead_service.get_lead(
        session, principal, lead_service.parse_lead_id(lead_id)
    )
    return schemas.serialize_lead(lead)


@router.patch(
    "/{lead_id}",
    response_model=LeadOut,
    summary="修改线索（updated_at 乐观锁，冲突 409）",
    responses={409: {"description": "updated_at 不匹配"}},
)
def patch_lead(
    lead_id: str,
    payload: LeadPatch,
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> dict:
    require(principal, PERM_WRITE)
    lead = lead_service.patch_lead(
        session, principal, lead_service.parse_lead_id(lead_id), payload
    )
    return schemas.serialize_lead(lead)


@router.delete(
    "/{lead_id}",
    response_model=DeleteOut,
    summary="软删除线索（仅 new / disqualified / recycled）",
    responses={409: {"description": "当前状态不允许删除"}},
)
def delete_lead(
    lead_id: str,
    session: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
) -> dict:
    require(principal, PERM_DELETE)
    lead = lead_service.delete_lead(
        session, principal, lead_service.parse_lead_id(lead_id)
    )
    return {
        "id": str(lead.id),
        "status": lead.status,
        "deleted_at": iso_utc(lead.deleted_at),
        "deleted_by": str(lead.deleted_by) if lead.deleted_by else None,
    }
