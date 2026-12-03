#!/usr/bin/env python3
"""删除本地复刻的「四川非遗」租户（tenant_id=5 / user_id=42 scfy_admin）全部数据。

背景：本地测试租户在管理端租户列表里显示「机构 0/成员 0/账号 0」与真实运行环境
对不上（本地没有真实机构/成员数据，只是测试账号），按用户要求删除，恢复干净本地库。

删除范围（全部是 tenant_id=5 / user_id=42 的本地测试数据）：
  运行数据：agent_run / agent_run_step / chat_conversation / chat_message /
            client_activity_log / mcp_tool_audit / sys_login_log / token_ledger
  业务数据：tenant_quota / connector_tenant_access
  主体数据：sys_user_role / sys_user / sys_tenant
  平台白名单：connector_allowed_tenant(connector_code='scfy', tenant_id=5)
             —— 这是 V119/V120 迁移种子，删后如需恢复重跑迁移即可（ON DUPLICATE KEY）。

幂等：重复运行无副作用（DELETE 已不存在的行返回 0）。事务：全成功或全回滚。
删除前已备份到 docs/db-backups/feiyi-tenant-local-data-before-delete-2026-12-03.json

用法：
  C:/Users/刘尖尖/AppData/Local/Programs/Python/Python312/python.exe scripts/_delete_feiyi_tenant_local.py
"""
from __future__ import annotations

import pymysql

DB = dict(host="127.0.0.1", port=3306, user="root", password="", database="aios",
          charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor)

TENANT_ID = 5
USER_ID = 42

# (表名, WHERE 条件) —— 条件用 tenant_id=5 或 user_id=42，精确到本次复刻的数据
DELETES = [
    ("agent_run",              "tenant_id=5 OR user_id=42 OR created_by=42"),
    ("agent_run_step",         "tenant_id=5 OR created_by=42"),
    ("chat_message",           "tenant_id=5 OR created_by=42"),
    ("chat_conversation",      "tenant_id=5 OR user_id=42 OR created_by=42"),
    ("client_activity_log",    "tenant_id=5 OR user_id=42"),
    ("mcp_tool_audit",         "tenant_id=5 OR user_id=42"),
    ("sys_login_log",          "tenant_id=5 OR user_id=42"),
    ("token_ledger",           "tenant_id=5 OR user_id=42 OR created_by=42"),
    ("tenant_quota",           "tenant_id=5 OR user_id=42 OR created_by=42"),
    ("connector_tenant_access","tenant_id=5"),
    ("sys_user_role",          "user_id=42"),
    ("sys_user",               "id=42 OR tenant_id=5"),
    ("sys_tenant",             "tenant_id=5"),
    ("connector_allowed_tenant","connector_code='scfy' AND tenant_id=5"),
]


def main() -> None:
    conn = pymysql.connect(**DB)
    total = 0
    try:
        with conn.cursor() as cur:
            for table, where in DELETES:
                # 表可能不存在（不同环境迁移版本不同），跳过
                cur.execute("SHOW TABLES LIKE %s", (table,))
                if not cur.fetchone():
                    print(f"  SKIP {table}: 表不存在")
                    continue
                cur.execute(f"DELETE FROM {table} WHERE {where}")
                n = cur.rowcount
                total += n
                print(f"  DEL  {table}: {n} rows")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    print(f"\n=== 完成：共删除 {total} 行 ===")
    print("恢复方式：重跑 scripts/_seed_feiyi_tenant_local.py（租户数据）"
          " 或 Flyway V119/V120（平台白名单种子）。")


if __name__ == "__main__":
    main()
