#!/usr/bin/env python3
"""回归哨兵：sys_tenant 主键 id ≠ 业务 tenant_id 混用修复（2026-12-05）。

三处 bug（四川非遗 id=66 / tenant_id=5 实测暴露）：
  1) TenantController.resetAdminPassword：前端传列表主键 66，接口直接用 u.tenant_id=66
     ⇒ 404「该租户没有租户管理员账号」，重置密码永远失败。
  2) TenantController.changeStatus：冻结/解冻账号用 u.tenant_id=66 ⇒ 影响不到真实账号。
  3) AuthService.tenantNameOf / tenantNameMatches：用 selectById(tenantId=5) 查主键
     ⇒ 租户名为空，登录响应 tenantName 缺失、错误提示「租户『未知』」、按名称匹配失效。

用法：agent/.venv/Scripts/python.exe scripts/_verify_tenant_id_mixup_fix.py
"""
from __future__ import annotations

import sys

import httpx
import pymysql

BASE = "http://127.0.0.1:8080"
DB = dict(host="127.0.0.1", port=3306, user="root", password="", database="aios",
          charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor)


def call(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    r = httpx.request(method, BASE + path, json=body, headers=headers, timeout=15,
                      follow_redirects=False)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {}

checks: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    checks.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (" | " + detail if detail else ""))


def main() -> int:
    conn = pymysql.connect(**DB)
    cur = conn.cursor()
    cur.execute("SELECT id,tenant_id,code FROM sys_tenant WHERE code='SC-FEIYI' AND deleted_at IS NULL LIMIT 1")
    t = cur.fetchone()
    if not t:
        print("缺少 SC-FEIYI 租户，跳过")
        return 2
    pk, tid = t["id"], t["tenant_id"]
    print(f"租户: id={pk} tenant_id={tid}")

    # 平台管理员登录
    st, js = call("POST", "/api/v1/auth/login",
                  body={"username": "admin", "password": "Admin@123"})
    if st != 200 or js.get("code") != 0:
        print("平台管理员登录失败", st, js)
        return 2
    token = js["data"]["accessToken"]
    headers = {"Authorization": "Bearer " + token}

    # 1) 重置密码：用列表主键调用应成功，且返回的 tenantId 归一为业务号
    TEST_PWD = "TmpReset@12345"
    st, js = call("POST", f"/api/v1/admin/tenants/{pk}/reset-admin-password",
                  body={"password": TEST_PWD}, headers=headers)
    ok = st == 200 and js.get("code") == 0 and (js.get("data") or {}).get("tenantId") == tid
    check("主键调用重置密码成功且 tenantId 归一", ok, f"status={st} resp={js}")

    # 恢复 scfy 管理员密码为 000000（测试副作用复位）
    st, js = call("POST", f"/api/v1/admin/tenants/{pk}/reset-admin-password",
                  body={"password": "000000"}, headers=headers)
    check("重置密码可反复调用（复位 000000）", st == 200 and js.get("code") == 0, f"status={st}")

    # 2) 登录：用业务租户名 + scfy/000000 登录，响应 tenantName 应为「四川非遗」而非空/未知
    st, js = call("POST", "/api/v1/auth/login",
                  body={"tenantName": "四川非遗", "username": "scfy", "password": "000000"})
    data = js.get("data") or {}
    user = data.get("user") or {}
    login_ok = st == 200 and js.get("code") == 0
    check("按租户名+scfy/000000 登录成功", login_ok, f"status={st} msg={js.get('message')}")
    check("登录响应 tenantName 正确（非未知）", user.get("tenantName") == "四川非遗",
          f"tenantName={user.get('tenantName')!r}")
    check("登录响应 tenantId 为业务号", user.get("tenantId") == tid,
          f"tenantId={user.get('tenantId')}")

    # 错误租户名提示应回显真实租户名，而非「未知」
    st, js = call("POST", "/api/v1/auth/login",
                  body={"tenantName": "错误租户名XYZ", "username": "scfy", "password": "000000"})
    msg = js.get("message") or ""
    check("错租户名提示回显真实名称", "四川非遗" in msg and "未知" not in msg, f"msg={msg}")

    # 3) 停用/启用账号同步：停主键后该租户账号应被冻结，启用后恢复
    st, js = call("POST", f"/api/v1/admin/tenants/{pk}/status",
                  body={"status": "DISABLED"}, headers=headers)
    check("停用租户接口成功", st == 200 and js.get("code") == 0, f"status={st}")
    conn.commit()  # 刷新快照：后端在另一连接写的，本连接需结束当前事务才看得到
    cur.execute("SELECT status FROM sys_user WHERE tenant_id=%s AND deleted_at IS NULL", (tid,))
    statuses = [r["status"] for r in cur.fetchall()]
    check("停用后业务租户账号被冻结", statuses and all(s == "DISABLED" for s in statuses),
          f"statuses={statuses}")

    st, js = call("POST", f"/api/v1/admin/tenants/{pk}/status",
                  body={"status": "ENABLED"}, headers=headers)
    check("启用租户接口成功", st == 200 and js.get("code") == 0, f"status={st}")
    conn.commit()
    cur.execute("SELECT status FROM sys_user WHERE tenant_id=%s AND deleted_at IS NULL", (tid,))
    statuses = [r["status"] for r in cur.fetchall()]
    check("启用后业务租户账号恢复", statuses and all(s == "ENABLED" for s in statuses),
          f"statuses={statuses}")

    conn.close()
    failed = [c for c in checks if not c[1]]
    print(f"\nRESULT {'PASS' if not failed else 'FAIL'} ({len(checks)-len(failed)}/{len(checks)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
