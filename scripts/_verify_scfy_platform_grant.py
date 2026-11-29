#!/usr/bin/env python3
"""V120 非遗连接器「平台管理员直调 + 指定租户使用」真机验收（docs/106）。

判据纪律（铁律 7/12）：可见性回 manifest 取、可调性真发 hub tools/call、
授权状态回接口/库取，不看界面文案。全程使用真实 8080 / 8099 / MySQL，
测试租户 2 的授权现场在 finally 中原样恢复，绝不留测试态。

用法：agent/.venv/Scripts/python.exe scripts/_verify_scfy_platform_grant.py
前置：8080（V120 已迁移）、8099 hub 已启动；admin/Admin@123、ttt/User@123（租户 2 企业管理员）。
"""
from __future__ import annotations

import asyncio
import json
import sys

import httpx
import pymysql

BASE = "http://127.0.0.1:8080"
HUB = "http://127.0.0.1:8099"
TENANT_ID = 2
MARK = "V120自动化验收"

_lines: list[str] = []
_fails: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    line = ("PASS" if cond else "FAIL") + " " + name + " " + str(detail)[:220]
    _lines.append(line)
    print(line, flush=True)
    if not cond:
        _fails.append(name)


_client = httpx.Client(trust_env=False, timeout=40.0)
_db = pymysql.connect(host="127.0.0.1", port=3306, user="root", password="",
                      database="aios", charset="utf8mb4", autocommit=True)


def login(username: str, password: str, tenant_name: str) -> str | None:
    r = _client.post(BASE + "/api/v1/auth/login",
                     json={"username": username, "password": password, "tenantName": tenant_name})
    if r.status_code != 200:
        return None
    return (r.json().get("data") or {}).get("accessToken")


def api(method: str, path: str, token: str | None, body: dict | None = None):
    headers = {"Authorization": "Bearer " + token} if token else {}
    r = _client.request(method, BASE + path, headers=headers, json=body)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {}


def data_of(res) -> object:
    return (res[1].get("data")) if isinstance(res[1], dict) else None


def manifest_codes(token: str) -> list[str]:
    d = data_of(api("GET", "/api/v1/mcp/manifest", token))
    return [str(x.get("code")) for x in d if isinstance(x, dict)] if isinstance(d, list) else []


def check_endpoint(token: str, tool: str = "project_count_by_area") -> dict:
    d = data_of(api("GET", f"/api/v1/mcp/access/scfy/check?tool={tool}", token))
    return d if isinstance(d, dict) else {}


def hub_call(token: str, tool: str = "project_count_by_area") -> dict:
    async def _run() -> dict:
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + token}
        async with httpx.AsyncClient(trust_env=False, timeout=40.0) as c:
            r = await c.post(HUB + "/mcp/scfy", headers=headers, json={
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "v120-grant-verify", "version": "1.0"}}})
            session = r.headers.get("mcp-session-id")
            h2 = dict(headers)
            if session:
                h2["Mcp-Session-Id"] = session
            await c.post(HUB + "/mcp/scfy", headers=h2, json={
                "jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
            rr = await c.post(HUB + "/mcp/scfy", headers=h2, json={
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": tool, "arguments": {"area": "甘孜州"}}})
            parsed = None
            for line in rr.text.splitlines():
                if line.startswith("data:"):
                    try:
                        parsed = json.loads(line[5:].strip())
                        break
                    except Exception:
                        continue
            if parsed is None:
                try:
                    parsed = json.loads(rr.text)
                except Exception:
                    return {"_transport_error": rr.text[:160]}
            content = (parsed.get("result") or {}).get("content") or []
            if not content:
                return {"_no_content": parsed}
            try:
                return json.loads(content[0].get("text", "{}"))
            except Exception:
                return {"_bad_content": str(content[0])[:160]}
    return asyncio.run(_run())


def snapshot():
    with _db.cursor() as cur:
        cur.execute("SELECT * FROM connector_allowed_tenant "
                    "WHERE connector_code='scfy' AND tenant_id=%s", (TENANT_ID,))
        allowed = cur.fetchone()
        cur.execute("SELECT * FROM connector_tenant_access "
                    "WHERE connector_code='scfy' AND tenant_id=%s", (TENANT_ID,))
        access = cur.fetchone()
    return allowed, access


def col(name: str, row, fields: tuple[str, ...]):
    return row[fields.index(name)] if row else None


def restore(allowed, access):
    fields_a = ("id", "connector_code", "tenant_id", "enabled", "remark", "grant_mode", "reason",
                "assigned_by", "assigned_at", "revoked_by", "revoked_at", "created_by",
                "created_at", "updated_at")
    fields_t = ("id", "tenant_id", "connector_code", "enabled", "scope_institutions", "config_json",
                "enabled_by", "enabled_at", "created_by", "updated_by", "created_at", "updated_at",
                "deleted_at")
    with _db.cursor() as cur:
        cur.execute("DELETE FROM connector_allowed_tenant "
                    "WHERE connector_code='scfy' AND tenant_id=%s", (TENANT_ID,))
        if allowed:
            cur.execute(
                "INSERT INTO connector_allowed_tenant "
                "(id,connector_code,tenant_id,enabled,remark,grant_mode,reason,assigned_by,"
                "assigned_at,revoked_by,revoked_at,created_by,created_at,updated_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                tuple(col(f, allowed, fields_a) for f in fields_a))
        if access:
            cur.execute(
                "UPDATE connector_tenant_access SET enabled=%s, scope_institutions=%s, "
                "config_json=%s, enabled_by=%s, enabled_at=%s, created_by=%s, updated_by=%s, "
                "created_at=%s, updated_at=%s, deleted_at=%s WHERE id=%s",
                tuple(col(f, access, fields_t) for f in (
                    "enabled", "scope_institutions", "config_json", "enabled_by", "enabled_at",
                    "created_by", "updated_by", "created_at", "updated_at", "deleted_at", "id")))
        else:
            cur.execute("DELETE FROM connector_tenant_access "
                        "WHERE connector_code='scfy' AND tenant_id=%s", (TENANT_ID,))
        # 测试审计记录也清掉，避免把验收数据混进生产审计
        cur.execute("DELETE FROM connector_access_grant_log WHERE connector_code='scfy' "
                    "AND reason LIKE %s", ("%" + MARK + "%",))


def main() -> int:
    saved_allowed, saved_access = snapshot()
    admin = tenant = None
    try:
        # ---------- 数据面 / 管理 API ----------
        with _db.cursor() as cur:
            cur.execute("SELECT platform_call_enabled FROM connector_def WHERE code='scfy'")
            flag = cur.fetchone()
        check("D1 V120 迁移：scfy 平台直调开关已置 1", bool(flag and flag[0] == 1), flag)

        admin = login("admin", "Admin@123", "默认租户")
        tenant = login("ttt", "User@123", "某某市某某区大数据管理局")
        check("L1 平台管理员 / 租户用户均可登录", bool(admin and tenant),
              f"admin={bool(admin)} tenant={bool(tenant)}")
        if not (admin and tenant):
            return 2

        st, body = api("GET", "/api/v1/admin/connector-grant/connectors", admin)
        codes = [x.get("code") for x in (data_of((st, body)) or []) if isinstance(x, dict)]
        check("A1 平台可列出可分配连接器且含 scfy", st == 200 and "scfy" in codes, codes)

        st, body = api("GET", "/api/v1/admin/connector-grant/scfy/assignments", tenant)
        check("A2 非平台管理员不能读取分配清单", st == 403 or (body.get("code") == 403),
              f"http={st} code={body.get('code')}")

        # ---------- 平台直调 ----------
        admin_codes = manifest_codes(admin)
        check("P1 平台管理员 manifest 直接可见 scfy", "scfy" in admin_codes,
              f"codes={admin_codes[:6]}...")

        verdict = check_endpoint(admin)
        check("P2 平台 check 放行且标 PLATFORM / tenant=0 / 无 baseUrl 覆盖",
              verdict.get("ok") is True and verdict.get("callerScope") == "PLATFORM"
              and verdict.get("effectiveTenantId") == 0 and not verdict.get("baseUrl"),
              verdict)

        hub = hub_call(admin)
        check("P3 平台管理员真发 hub tools/call 拿到非遗数据",
              hub.get("ok") is True and bool(hub.get("data")), str(hub)[:200])

        st, body = api("GET", "/api/v1/admin/connector-grant/scfy/tool-audit?scope=PLATFORM", admin)
        audits = data_of((st, body)) or []
        check("P4 工具调用审计可按 PLATFORM 分账", st == 200 and any(
              isinstance(x, dict) and x.get("callerScope") == "PLATFORM" for x in audits),
              f"rows={len(audits)}")

        # ---------- 分配前（租户侧仍拒绝）----------
        before = check_endpoint(tenant)
        check("G1 未分配时租户 check 拒绝", before.get("ok") is False, before.get("reason"))

        st, body = api("PUT", f"/api/v1/admin/connector-grant/scfy/assignments/{TENANT_ID}",
                       admin, {"grantMode": "ELIGIBILITY_ONLY", "reason": MARK + " 资格"})
        assigned = data_of((st, body)) or {}
        check("G2 平台分配租户成功（资格模式）", st == 200 and assigned.get("enabled") is True
              and assigned.get("tenantEnabled") is False, assigned)
        check("G3 分配后租户仍未启用，check 仍拒绝（资格 ≠ 可用）",
              check_endpoint(tenant).get("ok") is False)

        # ---------- 代启用 ----------
        st, body = api("POST", f"/api/v1/admin/connector-grant/scfy/assignments/{TENANT_ID}/provision",
                       admin, {"reason": MARK + " 代启用"})
        provisioned = data_of((st, body)) or {}
        check("G4 PROVISIONED 分配后租户接入行已启用",
              st == 200 and provisioned.get("tenantEnabled") is True, provisioned)

        tenant_verdict = check_endpoint(tenant)
        check("G5 租户 check 放行且标 TENANT / 真实 tenantId",
              tenant_verdict.get("ok") is True
              and tenant_verdict.get("callerScope") == "TENANT"
              and tenant_verdict.get("effectiveTenantId") == TENANT_ID, tenant_verdict)
        check("G6 租户 manifest 同时可见 scfy", "scfy" in manifest_codes(tenant))

        # ---------- 撤销即时失效 ----------
        st, body = api("DELETE", f"/api/v1/admin/connector-grant/scfy/assignments/{TENANT_ID}",
                       admin, {"reason": MARK + " 撤销"})
        revoked = data_of((st, body)) or {}
        check("G7 撤销返回已停用", st == 200 and revoked.get("enabled") is False, revoked)
        check("G8 撤销后租户 check 立即拒绝（无缓存）",
              check_endpoint(tenant).get("ok") is False)
        check("G9 撤销后租户 manifest 立即隐藏 scfy", "scfy" not in manifest_codes(tenant))

        st, body = api("GET", "/api/v1/admin/connector-grant/scfy/grant-log", admin)
        logs = data_of((st, body)) or []
        actions = {x.get("action") for x in logs if isinstance(x, dict)}
        check("G10 授权日志含 GRANT / REVOKE 且带原因",
              {"GRANT", "REVOKE"} <= actions
              and any(MARK in str(x.get("reason")) for x in logs), actions)

        # ---------- 平台开关 ----------
        st, body = api("PUT", "/api/v1/admin/connector-grant/scfy/platform-call",
                       admin, {"enabled": False, "reason": MARK + " 关开关"})
        check("S1 关闭平台直调开关成功", st == 200 and (data_of((st, body)) or {}).get("enabled") is False)
        check("S2 关开关后平台管理员 check 被拒", check_endpoint(admin).get("ok") is False)
        st, body = api("PUT", "/api/v1/admin/connector-grant/scfy/platform-call",
                       admin, {"enabled": True, "reason": MARK + " 恢复开关"})
        check("S3 恢复开关后平台管理员 check 重新放行",
              st == 200 and check_endpoint(admin).get("ok") is True)
        return 0 if not _fails else 1
    finally:
        restore(saved_allowed, saved_access)
        check("Z 测试租户授权现场已原样恢复（数据库 + 审计）",
              snapshot() == (saved_allowed, saved_access))
        _db.close()
        print(f"\n{len(_lines) - len(_fails)}/{len(_lines)} 通过")
        if _fails:
            print("失败项：" + "、".join(_fails))


if __name__ == "__main__":
    sys.exit(main())
