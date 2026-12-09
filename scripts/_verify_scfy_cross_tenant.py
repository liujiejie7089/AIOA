#!/usr/bin/env python3
"""跨租户非遗连接器授权/查询矩阵验证。

覆盖四种状态：
  - 已授权且启用（tenant 56 的管理员与普通成员）⇒ 必须查到真实数据；
  - 未平台授权（tenant 2/57/58）⇒ manifest 不得出现 scfy；
  - 平台授权但租户未启用（临时改 tenant 56）⇒ manifest 不得出现 scfy；
  - 机构范围不符（临时改 tenant 56）⇒ manifest 不得出现 scfy。

临时改库一律在 finally 中恢复原值。产物：
docs/screenshots/scfy-cross-tenant-2026-12-02/report.json
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import httpx
import jwt
import pymysql

ROOT = Path(__file__).resolve().parents[1]
# 2026-12-09 修复：脚本从 scripts/ 直接运行时 cwd 不在 agent/，
# 不插入路径会在 import ToolClient 时 ModuleNotFoundError。
import sys  # noqa: E402
sys.path.insert(0, str(ROOT / "agent"))
OUT = ROOT / "docs" / "screenshots" / "scfy-cross-tenant-2026-12-02"
OUT.mkdir(parents=True, exist_ok=True)
SECRET = os.environ.get("AIOS_JWT_SECRET", "aios-dev-jwt-secret-please-change-in-production")
SERVER = os.environ.get("AIOS_SERVER_BASE_URL", "http://127.0.0.1:8080")
# 必须在 import ToolClient 之前设置：settings 在模块导入时读环境变量。
os.environ.setdefault("AIOS_SERVER_BASE_URL", SERVER)
os.environ.setdefault("AIOS_MCP_HUB", "1")

from aios_ai.tools.client import ToolClient  # noqa: E402

USERS = [
    ("dsj_admin", 3, 2, "未平台授权"),
    ("jyj_admin", 3377, 57, "未平台授权"),
    ("gaj_admin", 3397, 58, "未平台授权"),
    ("fagai_li", 8, 2, "未平台授权/普通成员"),
    ("sc_ly", 3376, 56, "已授权启用/管理员"),
    ("zhangdd", 3481, 56, "已授权启用/普通成员"),
]


def profile(cur, uid: int):
    cur.execute("select r.role_code from sys_user_role ur join sys_role r on r.id=ur.role_id "
                "where ur.user_id=%s and ur.deleted_at is null", (uid,))
    roles = [r[0] for r in cur.fetchall()]
    cur.execute("select institution_id,department_id from org_member "
                "where user_id=%s and deleted_at is null and alive=1 "
                "order by is_primary desc,id limit 1", (uid,))
    row = cur.fetchone() or (None, None)
    return roles, row[0], row[1]


def token(name: str, uid: int, tid: int, roles: list[str], iid) -> str:
    now = int(time.time())
    return jwt.encode({"sub": name, "uid": uid, "tid": tid, "roles": roles, "iid": iid,
                       "typ": "access", "jti": f"cross-{uid}-{now}", "iat": now,
                       "exp": now + 3600}, SECRET, algorithm="HS256")


async def probe(tok: str) -> dict:
    h = {"Authorization": "Bearer " + tok}
    acc = httpx.get(f"{SERVER}/api/v1/connector-access/scfy", headers=h, timeout=20).json()
    mf = httpx.get(f"{SERVER}/api/v1/mcp/manifest", headers=h, timeout=20).json()
    codes = [s.get("code") for s in (mf.get("data") or [])]
    tc = ToolClient.from_request(tok)
    await tc.list_mcp_tools()
    out = await tc.invoke("heritage_query", {"area": "泸州", "level": "country", "limit": 2})
    data = out.data or {}
    intent = httpx.post(f"{SERVER}/api/v1/workers/intent", headers=h,
                        json={"text": "泸州的国家级非遗项目有哪些"}, timeout=20).json()
    return {
        "accessStatus": (acc.get("data") or {}).get("status"),
        "platformAllowed": (acc.get("data") or {}).get("platformAllowed"),
        "manifestScfy": "scfy" in codes,
        "hqOk": out.ok, "hqMode": data.get("mode"),
        "hqError": out.error or data.get("error"),
        "hqResults": [r.get("title") for r in data.get("results", [])],
        "workers": (intent.get("data") or {}).get("workers"),
    }


async def main() -> int:
    db = pymysql.connect(host="127.0.0.1", user="root", password="", database="aios",
                         charset="utf8mb4")
    cur = db.cursor()
    rows: list[dict] = []
    for name, uid, tid, scenario in USERS:
        roles, iid, _ = profile(cur, uid)
        r = await probe(token(name, uid, tid, roles, iid))
        r.update({"user": name, "uid": uid, "tenantId": tid, "scenario": scenario,
                  "expect": "DATA" if tid == 56 else "NO_SCFY"})
        rows.append(r)
        print(name, scenario, "manifestScfy=", r["manifestScfy"], "mode=", r["hqMode"])

    # 临时门控场景（只改 tenant 56，结束恢复）
    cur.execute("select enabled,scope_institutions from connector_tenant_access "
                "where tenant_id=56 and connector_code='scfy'")
    original = cur.fetchone()
    scenarios = []
    try:
        for label, enabled, scope in (("平台授权但租户未启用", 0, None),
                                      ("机构范围不符", 1, "[999]")):
            scope_sql = "NULL" if scope is None else "'" + scope + "'"
            cur.execute(f"update connector_tenant_access set enabled={enabled}, "
                        f"scope_institutions={scope_sql} "
                        "where tenant_id=56 and connector_code='scfy'")
            db.commit()
            r = await probe(token("sc_ly", 3376, 56, ["ROLE_TENANT_ADMIN"], 270))
            r.update({"user": "sc_ly", "uid": 3376, "tenantId": 56, "scenario": label,
                      "expect": "NO_SCFY"})
            scenarios.append(r)
            print(label, "manifestScfy=", r["manifestScfy"])
    finally:
        cur.execute("update connector_tenant_access set enabled=%s, scope_institutions=%s "
                    "where tenant_id=56 and connector_code='scfy'", original)
        db.commit()
        cur.execute("select enabled,scope_institutions from connector_tenant_access "
                    "where tenant_id=56 and connector_code='scfy'")
        print("restored:", cur.fetchone())
        db.close()

    all_rows = rows + scenarios
    ok = all((r["manifestScfy"] if r["expect"] == "DATA" else not r["manifestScfy"])
             and (r["hqMode"] == "api" if r["expect"] == "DATA" else r["hqMode"] != "api")
             and not r["workers"] for r in all_rows)
    report = {"verdict": "PASS" if ok else "FAIL", "rows": all_rows}
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
    print("RESULT", report["verdict"])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
