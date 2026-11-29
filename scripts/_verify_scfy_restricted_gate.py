# -*- coding: utf-8 -*-
"""非遗连接器 RESTRICTED 平台白名单门控：真机 HTTP 验收（V119）。

与 _verify_scfy_tenant_access.py（V115 TENANT 两层）的区别：
本脚本验收**新增的平台白名单层**——非遗只能 tenant 5 用。因为 scfy_admin 只在生产、
本地库没有 tenant 5，采用「反向 + 白名单开关」两种判别力验证，不依赖生产账号：

  反向（核心）：tenant 0 非白名单 ⇒ manifest 无 scfy + check 拒绝 + 管理端 enable 403 + 审计留痕；
  正向（开关）：临时把 tenant 0 写进 connector_allowed_tenant 并启用接入 ⇒ 立即恢复可见可调；
  收口：移除白名单 ⇒ 立即再次失效。证明白名单是实时生效的真闸门，而非摆设。

判据纪律（铁律 7/12）：可见性回 /api/v1/mcp/manifest 取；可调性真发 hub tools/call；
所有断言回接口/库，不看界面文案。finally 恢复数据库现场，绝不留测试态。

用法：agent/.venv/Scripts/python.exe scripts/_verify_scfy_restricted_gate.py
产物：scripts/_verify_scfy_restricted_gate_result.txt
前置：8080 / 8099 已启动，V119 已迁移（scfy=RESTRICTED，白名单仅 tenant 5）。
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8080"
HUB = "http://127.0.0.1:8099"
MYSQL = r"D:\dev\mysql\mysql-8.4.10-winx64\bin\mysql.exe"
RESULT = Path(__file__).resolve().parent / "_verify_scfy_restricted_gate_result.txt"

_LINES: list[str] = []
_FAILS: list[str] = []
_SNAPSHOT: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    line = ("PASS" if cond else "FAIL") + " " + name + " " + str(detail)[:260]
    _LINES.append(line)
    print(line, flush=True)
    if not cond:
        _FAILS.append(name)


def sql(statement: str) -> str:
    p = subprocess.run([MYSQL, "-uroot", "aios", "-e", statement],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.stdout or ""


def _one(statement: str) -> str:
    out = sql(statement)
    lines = [ln for ln in out.splitlines() if ln.strip()]
    return lines[1].strip() if len(lines) >= 2 else ""


_client = httpx.Client(trust_env=False, timeout=30.0)


def login(username: str, password: str, tenant_name: str) -> "str | None":
    r = _client.post(BASE + "/api/v1/auth/login",
                     json={"username": username, "password": password,
                           "tenantName": tenant_name})
    if r.status_code != 200:
        return None
    return (r.json().get("data") or {}).get("accessToken")


def api(method: str, path: str, token: str, body: "dict | None" = None):
    r = _client.request(method, BASE + path,
                        headers={"Authorization": "Bearer " + token}, json=body)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {}


def manifest_codes(token: str) -> list[str]:
    st, body = api("GET", "/api/v1/mcp/manifest", token)
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        return []
    return [str(x.get("code")) for x in data if isinstance(x, dict)]


def check_endpoint(token: str, tool: str = "project_count_by_area") -> dict:
    st, body = api("GET", "/api/v1/mcp/access/scfy/check?tool=" + tool, token)
    return (body.get("data") or {}) if isinstance(body, dict) else {}


def hub_call(token: str, tool: str = "project_count_by_area") -> dict:
    async def _run() -> dict:
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + token}
        async with httpx.AsyncClient(trust_env=False, timeout=40.0) as c:
            r = await c.post(HUB + "/mcp/scfy", headers=headers, json={
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "restricted-gate-verify", "version": "1.0"}}})
            session = r.headers.get("mcp-session-id")
            h2 = dict(headers)
            if session:
                h2["Mcp-Session-Id"] = session
            await c.post(HUB + "/mcp/scfy", headers=h2, json={
                "jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
            rr = await c.post(HUB + "/mcp/scfy", headers=h2, json={
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": tool, "arguments": {"area": "甘孜州"}}})
            raw = rr.text
            parsed = None
            for line in raw.splitlines():
                if line.startswith("data:"):
                    try:
                        parsed = json.loads(line[5:].strip())
                        break
                    except Exception:
                        continue
            if parsed is None:
                try:
                    parsed = json.loads(raw)
                except Exception:
                    return {"_transport_error": raw[:200]}
            content = (parsed.get("result") or {}).get("content") or []
            if not content:
                return {"_no_content": parsed}
            try:
                return json.loads(content[0].get("text", "{}"))
            except Exception:
                return {"_bad_content": str(content[0])[:200]}
    return asyncio.run(_run())


def main() -> int:
    # ---- 数据面：V119 迁移结果 ----
    mode = _one("SELECT access_mode FROM connector_def WHERE code='scfy';")
    check("D1 scfy access_mode = RESTRICTED", mode == "RESTRICTED", mode)
    allowed_ids = _one("SELECT GROUP_CONCAT(tenant_id ORDER BY tenant_id) AS ids "
                       "FROM connector_allowed_tenant "
                       "WHERE connector_code='scfy' AND enabled=1;")
    check("D2 平台白名单仅 tenant 5", allowed_ids == "5", allowed_ids)
    soft = _one("SELECT COUNT(*) FROM connector_tenant_access "
                "WHERE connector_code='scfy' AND deleted_at IS NOT NULL;")
    check("D3 非白名单存量授权已软删", soft == "9", "softdeleted=" + soft)

    admin = login("admin", "Admin@123", "默认租户")
    check("L1 平台管理员登录", bool(admin), "tenant=0")
    # V120 起平台管理员可直调（docs/106），不能再拿它当「非白名单租户」的反例；
    # 反例改用 tenant 2 的真实租户用户。
    tenant = login("ttt", "User@123", "某某市某某区大数据管理局")
    check("L2 tenant 2 用户登录", bool(tenant), "tenant=2")
    if not (admin and tenant):
        return finish()
    orig_deleted = _one("SELECT deleted_at FROM connector_tenant_access "
                        "WHERE tenant_id=2 AND connector_code='scfy';")

    try:
        # ---- 反向：非白名单租户全链拒绝 ----
        codes = manifest_codes(tenant)
        check("N1 非白名单租户 manifest 不含 scfy", "scfy" not in codes, codes)
        vd = check_endpoint(tenant)
        check("N2 check 判定 ok=false", vd.get("ok") is False, vd)
        reason = str(vd.get("reason") or "")
        check("N3 拒绝文案指平台白名单（可执行）",
              "专项能力" in reason or "平台授权名单" in reason, reason)
        r = hub_call(tenant)
        check("N4 hub 直调被拒（accessDenied）",
              r.get("ok") is False and r.get("accessDenied") is True, str(r)[:220])
        st, body = api("POST", "/api/v1/admin/connector-access/scfy/enable", tenant)
        check("N5 非白名单租户管理端启用被拒（403/400）",
              st in (400, 403), (st, str(body)[:160]))

        # ---- 正向：加入平台白名单后立即恢复（证明白名单是真闸门）----
        sql("INSERT INTO connector_allowed_tenant (connector_code, tenant_id, enabled, remark, created_by) "
            "VALUES ('scfy', 2, 1, 'verify-temp', 0) "
            "ON DUPLICATE KEY UPDATE enabled=1;")
        # 软删行复活（唯一键占位，需裸 SQL 复活）
        sql("UPDATE connector_tenant_access SET enabled=1, deleted_at=NULL, updated_at=NOW(6) "
            "WHERE tenant_id=2 AND connector_code='scfy';")
        codes_on = manifest_codes(tenant)
        check("P1 加入白名单后 manifest 立即含 scfy", "scfy" in codes_on, codes_on)
        r_on = hub_call(tenant)
        check("P2 加入白名单后 hub 直调恢复",
              r_on.get("ok") is True and bool(r_on.get("data")), str(r_on)[:220])

        # ---- 收口：移除白名单后再次失效（实时生效）----
        sql("UPDATE connector_allowed_tenant SET enabled=0 "
            "WHERE connector_code='scfy' AND tenant_id=2;")
        codes_off2 = manifest_codes(tenant)
        check("P3 移除白名单后 manifest 立即不含 scfy", "scfy" not in codes_off2, codes_off2)
        r_off2 = hub_call(tenant)
        check("P4 移除白名单后 hub 立即被拒",
              r_off2.get("ok") is False and r_off2.get("accessDenied") is True,
              str(r_off2)[:220])

        # ---- 审计：被拒调用按 tenant 留痕 ----
        n0 = _one("SELECT COUNT(*) FROM mcp_tool_audit WHERE server_code='scfy' AND tenant_id=0;")
        check("A1 准入判定按 tenant=0 留痕", n0.isdigit() and int(n0) >= 1, "rows=" + n0)

        # ---- check 端点需登录 ----
        r_anon = _client.get(BASE + "/api/v1/mcp/access/scfy/check",
                             params={"tool": "project_count_by_area"})
        check("S1 check 端点拒绝匿名", r_anon.status_code in (401, 403), r_anon.status_code)
    finally:
        # 恢复现场：删除临时白名单行；把 tenant 2 接入行恢复回「软删/停用」原状
        try:
            sql("DELETE FROM connector_allowed_tenant "
                "WHERE connector_code='scfy' AND tenant_id=2 AND remark='verify-temp';")
            sql("UPDATE connector_tenant_access SET enabled=0, deleted_at='" + orig_deleted + "' "
                "WHERE tenant_id=2 AND connector_code='scfy';")
            left = _one("SELECT COUNT(*) FROM connector_allowed_tenant "
                        "WHERE connector_code='scfy' AND enabled=1;")
            check("R1 现场恢复：白名单仅剩 tenant 5", left == "1", "rows=" + left)
        except Exception as e:  # noqa: BLE001
            check("R1 现场恢复", False, repr(e))

    return finish()


def finish() -> int:
    RESULT.write_text("\n".join(_LINES) + "\nRESULT: " +
                      ("ALL PASS" if not _FAILS else "FAIL " + ",".join(_FAILS)) + "\n",
                      encoding="utf-8")
    print("\n=== " + ("ALL PASS" if not _FAILS else "FAIL " + ",".join(_FAILS)) + " ===")
    return 0 if not _FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
