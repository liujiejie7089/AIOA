# -*- coding: utf-8 -*-
"""TRUST 免凭据连接器真机验证（2026-12-08）。

要证的链路（用户现场：scfy 关闭再打开 → 点连接报「不支持凭据连接方式」）：
  1. V123 迁移已执行，connector_def.scfy.auth_mode = TRUST；
  2. 用户端「连接」入口返回 mode=TRUST（不是 CREDENTIAL，不再弹凭据表单）；
  3. POST /connect/trust 真能把连接态写成 CONNECTED，且内置 MCP 被自动信任；
  4. 重复点连接幂等，不产生第二行；
  5. AI 侧工具闸门可用（mcp/access/scfy/check 不再因凭据缺失被挡）。

前置：8080（V123 已迁移）、8099 hub 已启动，本地 MySQL aios 库可连。
用法：agent/.venv/Scripts/python.exe scripts/_verify_scfy_trust_mode.py
"""
from __future__ import annotations

import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx
import pymysql

BASE = "http://127.0.0.1:8080/api/v1"
USER, PWD, TENANT_NAME = "scfy", "000000", "四川非遗"
CODE = "scfy"

_client = httpx.Client(trust_env=False, timeout=40.0)
_db = pymysql.connect(host="127.0.0.1", port=3306, user="root", password="",
                      database="aios", charset="utf8mb4", autocommit=True,
                      cursorclass=pymysql.cursors.DictCursor)

PASS, FAIL = [], []


def check(name: str, cond: bool, detail="") -> None:
    line = ("PASS" if cond else "FAIL") + " " + name + " " + str(detail)[:260]
    print(line, flush=True)
    (PASS if cond else FAIL).append(name)


def query(sql: str, args=()) -> list[dict]:
    with _db.cursor() as cur:
        cur.execute(sql, args)
        return list(cur.fetchall())


def login() -> str | None:
    r = _client.post(BASE + "/auth/login",
                     json={"username": USER, "password": PWD, "tenantName": TENANT_NAME})
    if r.status_code != 200:
        print("login failed:", r.status_code, r.text[:300])
        return None
    return (r.json().get("data") or {}).get("accessToken")


def api(method: str, path: str, token: str, body: dict | None = None):
    r = _client.request(method, BASE + path, headers={"Authorization": "Bearer " + token}, json=body)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {}


def data_of(res):
    return res[1].get("data") if isinstance(res[1], dict) else None


def main() -> int:
    mig = query("SELECT version, success FROM flyway_schema_history WHERE version='123'")
    check("V123 迁移已执行", bool(mig) and bool(mig[0].get("success")), mig)

    rows = query("SELECT tenant_id, code, auth_mode, config_keys FROM connector_def "
                 "WHERE code=%s AND tenant_id=0", (CODE,))
    check("scfy 定义存在", bool(rows), rows)
    if not rows:
        return 1
    check("auth_mode 已是 TRUST", rows[0].get("auth_mode") == "TRUST", rows[0])

    token = login()
    check("scfy 用户登录", bool(token))
    if not token:
        return 1

    st, start = api("POST", f"/connectors/{CODE}/connect/start", token)
    d = data_of((st, start))
    check("连接入口返回 TRUST（不再弹凭据表单）", st == 200 and d and d.get("mode") == "TRUST",
          (st, start))
    check("TRUST 入口不带凭据字段", bool(d) and not d.get("fields"), d)

    # 模拟「关闭」：disable 只关本次对话使用，不删连接态；这里用 disconnect 更贴近「重新打开前」。
    api("POST", f"/connectors/{CODE}/disconnect", token)
    st, conn = api("POST", f"/connectors/{CODE}/connect/trust", token)
    result = data_of((st, conn))
    check("免凭据直连成功", st == 200 and bool(result), (st, conn))
    check("连接态为 CONNECTED", bool(result) and result.get("status") == "CONNECTED", result)

    items = data_of(api("GET", "/connectors", token)) or []
    item = next((x for x in items if x.get("code") == CODE), None)
    check("列表回显 TRUST + CONNECTED",
          bool(item) and item.get("authMode") == "TRUST" and item.get("status") == "CONNECTED", item)

    # 重复点一次：幂等，不新增行。
    before = query("SELECT COUNT(*) AS n FROM connector_connection "
                   "WHERE tenant_id=5 AND user_id IN (SELECT id FROM sys_user WHERE username='scfy') "
                   "AND connector_code='scfy'")
    api("POST", f"/connectors/{CODE}/connect/trust", token)
    after = query("SELECT COUNT(*) AS n FROM connector_connection "
                  "WHERE tenant_id=5 AND user_id IN (SELECT id FROM sys_user WHERE username='scfy') "
                  "AND connector_code='scfy'")
    check("重复连接幂等（不新增行）", before == after, (before, after))

    trusts = query("SELECT code, trusted FROM mcp_server WHERE code LIKE %s OR name LIKE %s",
                   ("%scfy%", "%scfy%"))
    check("内置 MCP 已自动信任", bool(trusts) and any(t.get("trusted") == 1 for t in trusts), trusts)

    st, access = api("GET", f"/mcp/access/{CODE}/check?tool=project_count_by_area", token)
    ad = data_of((st, access))
    check("AI 侧工具闸门放行", st == 200 and bool(ad) and not ad.get("denied"), (st, access))

    print(f"\n结论：{len(PASS)} PASS / {len(FAIL)} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
