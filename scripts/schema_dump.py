"""打印 crm_lead 的列 / 索引 / 约束 / 迁移版本，便于评审逐项核对。

    CRM_DATABASE_URL=... python scripts/schema_dump.py
"""

from __future__ import annotations

import os

import psycopg


def main() -> None:
    url = os.environ["CRM_DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(url) as conn:
        print("== columns ==")
        for row in conn.execute(
            """
            SELECT column_name, data_type, character_maximum_length,
                   is_nullable, column_default
            FROM information_schema.columns
            WHERE table_name = 'crm_lead'
            ORDER BY ordinal_position
            """
        ):
            name, data_type, max_len, nullable, default = row
            size = f"({max_len})" if max_len else ""
            print(
                f"{name:<26} {data_type + size:<28} null={nullable:<3} "
                f"default={default}"
            )

        print("\n== indexes ==")
        for row in conn.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'crm_lead' "
            "ORDER BY indexname"
        ):
            print(f"{row[0]}: {row[1]}")

        print("\n== constraints ==")
        for row in conn.execute(
            """
            SELECT conname, pg_get_constraintdef(oid)
            FROM pg_constraint WHERE conrelid = 'crm_lead'::regclass
            ORDER BY conname
            """
        ):
            print(f"{row[0]}: {row[1]}")

        print("\n== alembic version ==")
        for row in conn.execute("SELECT version_num FROM alembic_version"):
            print(row[0])


if __name__ == "__main__":
    main()
