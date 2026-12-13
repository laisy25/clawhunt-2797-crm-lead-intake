"""迁移三步（本机真 PostgreSQL 一次性库，走真 Alembic CLI）：

    python scripts/migration_three_steps.py

1. upgrade head
2. downgrade -1（本仓库只有一个 revision，等价于 base）
3. upgrade head
4. alembic check（模型与库无差异）

每一步打印命令、原始输出与 exit code，最后打印库内表清单。脚本自己建库/删库。
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import uuid

import psycopg

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
ADMIN_DSN = os.environ.get(
    "CRM_TEST_ADMIN_DSN", "postgresql://postgres@127.0.0.1:55440/postgres"
).strip()


def create_db() -> tuple[str, str, str]:
    name = f"crm2797_ev_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    base = ADMIN_DSN.rsplit("/", 1)[0]
    return name, f"{base}/{name}", f"postgresql+psycopg://{base.split('://', 1)[1]}/{name}"


def drop_db(name: str) -> None:
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (name,),
        )
        conn.execute(f'DROP DATABASE IF EXISTS "{name}"')


def tables(dsn: str) -> list[str]:
    with psycopg.connect(dsn) as conn:
        return [
            row[0]
            for row in conn.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' ORDER BY table_name"
            ).fetchall()
        ]


def run_step(dsn: str, url: str, args: list[str]) -> int:
    env = os.environ.copy()
    env["CRM_DATABASE_URL"] = url
    command = [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args]
    print(f"$ python -m alembic -c alembic.ini {' '.join(args)}")
    completed = subprocess.run(
        command,
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = (completed.stdout + completed.stderr).strip()
    if output:
        print(output)
    print(f"exit={completed.returncode}")
    print(f"tables: {', '.join(tables(dsn)) or '(none)'}")
    return completed.returncode


def main() -> int:
    name, dsn, url = create_db()
    print(f"# scratch database: {name}")
    codes: list[int] = []
    try:
        codes.append(run_step(dsn, url, ["upgrade", "head"]))
        codes.append(run_step(dsn, url, ["downgrade", "-1"]))
        codes.append(run_step(dsn, url, ["upgrade", "head"]))
        codes.append(run_step(dsn, url, ["check"]))
    finally:
        drop_db(name)
        print(f"# dropped database: {name}")
    print(f"exit codes: {codes}")
    if any(code != 0 for code in codes):
        return 1
    print("迁移三步 + check 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
