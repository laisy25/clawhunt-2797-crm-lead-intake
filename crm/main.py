"""应用工厂。``uvicorn crm.main:app`` 启动。"""

from __future__ import annotations

import logging

from fastapi import FastAPI

from .api.leads import router as leads_router
from .config import load_settings
from .errors import register_exception_handlers

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
)


def create_app() -> FastAPI:
    settings = load_settings()  # 配置缺失/非法时启动即失败
    app = FastAPI(
        title="会员空间平台 · CRM 线索（S2-CRM-013）",
        version="1.0.0",
        description=(
            "线索增删改查 + 外部渠道幂等入库。数据范围由 X-Org-Id 决定（缺失一律拒绝）；"
            "权限码 crm.lead.read / write / delete / intake（S2-IAM 未就绪，用请求头桩）。"
            "配置只从环境变量读取：CRM_DATABASE_URL / CRM_REDIS_URL / CRM_IAM_MODE / "
            "CRM_IDEM_TTL_SECONDS / CRM_API_PREFIX。"
        ),
    )
    register_exception_handlers(app)
    app.include_router(leads_router, prefix=settings.api_prefix)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
