# -*- coding: utf-8 -*-
"""重点非遗租户（tenant 5）接入闸门开关验收。

为什么单独做这一条：`_verify_scfy_tenant_access.py` 的基线假设「平台租户 0 已接入」，
而本环境 tenant 0 自 11-30 起就是 enabled=0 ⇒ 那套 A10/A1 负向用例的前提不成立。
真正要证明的是**用户实际在用的非遗租户（tenant 5）**：
  启用时：manifest 有 scfy、heritage_query 出数；
  停用瞬时：manifest 立刻没有 scfy、同一调用被拒且文案指向「接入受控」；
  恢复后：立刻可用。
判据全部取自接口（manifest / 工具调用），不看界面。

用法（仓库根目录）：
    ./agent/.venv/Scripts/python.exe scripts/_verify_scfy_tenant5_gate.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx  # noqa: E402
import pymysql  # noqa: E402

from aios_ai.tools.client import ToolClient  # noqa: E402

SERVER = "http://127.0.0.1:8080"
TENANT = 5
USER = ("scfy", "000000")
RESULTS: list[tuple[bool, str]] = []


def check(ok: bool, title: str, detail=None) -> None:
    RESULTS.append((bool(ok), title))
    print(("PASS " if ok else "FAIL ") + title + ("" if detail is None else f" -> {detail}"))


def set_enabled(enabled: int) -> None:
    db = pymysql.connect(host="127.0.0.1", port=3306, user="root", password="",
                         database="aios", charset="utf8mb4", autocommit=True)
    cur = db.cursor()
    cur.execute("UPDATE connector_tenant_access SET enabled=%s "
                "WHERE tenant_id=%s AND connector_code='scfy' AND deleted_at IS NULL",
                (enabled, TENANT))
    db.close()


def read_enabled() -> int:
    db = pymysql.connect(host="127.0.0.1", port=3306, user="root", password="",
                         database="aios", charset="utf8mb4")
    cur = db.cursor()
    cur.execute("SELECT enabled FROM connector_tenant_access "
                "WHERE tenant_id=%s AND connector_code='scfy' AND deleted_at IS NULL", (TENANT,))
    row = cur.fetchone()
    db.close()
    return int(row[0]) if row else -1


def login() -> str:
    r = httpx.post(SERVER + "/api/v1/auth/login",
                   json={"username": USER[0], "password": USER[1]}, timeout=20,
                   trust_env=False).json()
    return r["data"]["accessToken"]


def manifest_has_scfy(tok: str) -> bool:
    h = {"Authorization": "Bearer " + tok}
    mf = httpx.get(SERVER + "/api/v1/mcp/manifest", headers=h, timeout=20,
                   trust_env=False).json()
    return "scfy" in [s.get("code") for s in (mf.get("data") or [])]


async def call_heritage(tok: str) -> dict:
    tc = ToolClient.from_request(tok)
    await tc.list_mcp_tools()          # 每次重拉：作废该 token 的旧清单缓存
    out = await tc.invoke("heritage_query", {"area": "泸州市", "level": "country", "limit": 2})
    data = out.data or {}
    return {"ok": out.ok, "mode": data.get("mode"),
            "error": str(out.error or data.get("error") or ""),
            "results": [r.get("title") for r in data.get("results", [])]}


async def main() -> int:
    original = read_enabled()
    print(f"tenant {TENANT} 初始 enabled={original}")
    tok = login()
    try:
        # ---- 1) 启用态基线 ----
        set_enabled(1)
        has = manifest_has_scfy(tok)
        check(has, "T1 启用时 manifest 含 scfy", has)
        r = await call_heritage(tok)
        check(r["ok"] and r["mode"] == "api", "T2 启用时 heritage_query 出数（mode=api）",
              {"ok": r["ok"], "mode": r["mode"], "results": r["results"][:2]})

        # ---- 2) 停用（瞬时生效，不改代码）----
        set_enabled(0)
        has2 = manifest_has_scfy(tok)
        check(not has2, "T3 停用后 manifest 立刻不含 scfy（判别力）", has2)
        r2 = await call_heritage(tok)
        check(not r2["ok"], "T4 停用后同一调用被拒", {"ok": r2["ok"], "mode": r2["mode"]})
        text = (r2["error"] or "") + str(r2.get("mode"))
        check("接入" in text or "受控" in text or r2["mode"] == "denied",
              "T5 拒绝文案指向「接入受控」（不是「服务器未就绪」）", text[:120])

        # ---- 3) 恢复 ----
        set_enabled(1)
        has3 = manifest_has_scfy(tok)
        check(has3, "T6 恢复后 manifest 立刻含 scfy", has3)
        r3 = await call_heritage(tok)
        check(r3["ok"], "T7 恢复后立即可用（无需重启）", {"ok": r3["ok"], "mode": r3["mode"]})
    finally:
        set_enabled(original if original in (0, 1) else 1)
        back = read_enabled()
        check(back == (original if original in (0, 1) else 1),
              f"R1 现场恢复 enabled={back}", back)

    fails = [t for ok, t in RESULTS if not ok]
    print("\nRESULT: " + ("PASS" if not fails else "FAIL " + ", ".join(fails)))
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
