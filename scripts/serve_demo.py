"""演示/联调用的启动脚本：真 PostgreSQL + 本进程内 fakeredis。

本机没有 redis-server，``scripts/serve_demo.py`` 用 fakeredis 覆盖 ``get_redis`` 依赖，
这样 HTTP 层、service 层、SQL 层与生产完全一致，只有 Redis 服务端是内存实现；
演示里的幂等/重放/并发结论与真 Redis 同协议。生产用 ``uvicorn crm.main:app``，
通过 ``CRM_REDIS_URL`` 连真 Redis。

    python scripts/serve_demo.py [--port 8097]
"""

from __future__ import annotations

import argparse
import os
import pathlib
import sys

import fakeredis
import uvicorn

DEFAULT_DSN = "postgresql+psycopg://postgres@127.0.0.1:55440/crm2797_demo"

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8097)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    os.environ.setdefault("CRM_DATABASE_URL", DEFAULT_DSN)
    os.environ.setdefault("CRM_IAM_MODE", "stub")

    from crm.main import create_app
    from crm.redis_store import get_redis

    app = create_app()
    shared = fakeredis.FakeRedis(decode_responses=True)
    app.dependency_overrides[get_redis] = lambda: shared
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
