#!/usr/bin/env python3
"""验收：管理端租户列表统计用业务 tenant_id（不是 sys_tenant 主键 id）。

背景（2026-12-03）：TenantController.list() 原用 t.getId() 查机构/成员/账号/资源池，
多数租户 id==tenant_id 所以一直没暴露；四川非遗 id=66 / tenant_id=5 时全显示 0，
与真实数据对不上。修复后统一用 t.getTenantId()。

本脚本对每个租户：调 /api/v1/admin/tenants 接口，拿 institutionCount/memberCount/
userCount/quotaTokens，与直接查库的真实值逐一比对。任一租户 id != tenant_id 的
（如四川非遗）尤其关键——这是回归哨兵。

用法：
  C:/Users/刘尖尖/AppData/Local/Programs/Python/Python312/python.exe scripts/_verify_tenant_list_stats.py
"""
from __future__ import annotations

import httpx
import pymysql

BASE = "http://127.0.0.1:8080"
DB = dict(host="127.0.0.1", port=3306, user="root", password="", database="aios",
          charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor)


def real_count(cur, table: str, tenant_id: int) -> int:
    cur.execute(f"SELECT COUNT(*) n FROM {table} WHERE tenant_id=%s AND deleted_at IS NULL", (tenant_id,))
    return int(cur.fetchone()["n"])


def main() -> int:
    c = httpx.Client(timeout=15, trust_env=False)
    login = c.post(BASE + "/api/v1/auth/login",
                   json={"username": "admin", "password": "Admin@123"}).json()
    if login.get("code") != 0:
        print("平台管理员登录失败:", login.get("message"))
        return 2
    token = login["data"]["accessToken"]
    resp = c.get(BASE + "/api/v1/admin/tenants",
                 headers={"Authorization": "Bearer " + token}).json()
    rows = resp.get("data") or []

    conn = pymysql.connect(**DB)
    failed = []
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, tenant_id FROM sys_tenant WHERE deleted_at IS NULL")
            id_map = {r["id"]: r["tenant_id"] for r in cur.fetchall()}

            print(f"{'租户':<24} {'id':>4} {'tid':>4}  机构(接口/库) 成员(接口/库) 账号(接口/库)")
            for r in rows:
                tid = id_map.get(r["id"], r["id"])
                inst = real_count(cur, "org_institution", tid)
                mem = real_count(cur, "org_member", tid)
                usr = real_count(cur, "sys_user", tid)
                ok = (r["institutionCount"] == inst and r["memberCount"] == mem
                      and r["userCount"] == usr)
                flag = "OK " if ok else "FAIL"
                print(f"{r['name']:<24} {r['id']:>4} {tid:>4}  "
                      f"{r['institutionCount']:>3}/{inst:<3} {r['memberCount']:>3}/{mem:<3} "
                      f"{r['userCount']:>3}/{usr:<3}  {flag}")
                if not ok:
                    failed.append(r["name"])
                # 资源池也校验
                cur.execute("""SELECT IFNULL(SUM(token_total),0) n FROM tenant_resource_pool
                               WHERE tenant_id=%s AND deleted_at IS NULL""", (tid,))
                pool = int(cur.fetchone()["n"])
                if int(r.get("quotaTokens") or 0) != pool:
                    print(f"  FAIL 资源池 {r['name']}: 接口={r.get('quotaTokens')} 库={pool}")
                    failed.append(r["name"] + "(资源池)")
    finally:
        conn.close()

    # 关键回归点：必须存在 id != tenant_id 的租户且统计正确（否则哨兵失去意义）
    mismatched = [r for r in rows if id_map.get(r["id"]) != r["id"]]
    print(f"\nid != tenant_id 的租户: {[(r['name'], r['id'], id_map.get(r['id'])) for r in mismatched]}")
    if not mismatched:
        print("WARN: 当前无 id != tenant_id 的租户，本哨兵的回归价值下降")

    print(f"\nRESULT {'PASS' if not failed else 'FAIL'} "
          f"({len(rows)} 租户, 失败 {len(failed)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
