#!/usr/bin/env python3
"""验证本地新建的「四川非遗」租户（tenant 5 / scfy_admin）在真实登录态下：
  1) 前端门控自动识别为非遗租户（不再 mock /auth/me）——熊猫 + 场景卡 + 四卡隐藏；
  2) 用真实 token 问非遗问题，返回真实 scfy 数据且无接口/调试信息泄漏。

用法：
  AIOS_TEST_TOKEN=<scfy_admin 的 JWT> agent/.venv/Scripts/python.exe scripts/_verify_feiyi_local_tenant.py
产物：docs/screenshots/feiyi-local-tenant-2026-12-02/
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("AIOS_H5_BASE", "http://127.0.0.1:5181")
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
OUT = ROOT / "docs" / "screenshots" / "feiyi-local-tenant-2026-12-02"
OUT.mkdir(parents=True, exist_ok=True)

TOKEN = os.environ.get("AIOS_TEST_TOKEN")
if not TOKEN:
    print("缺少 AIOS_TEST_TOKEN", file=sys.stderr)
    sys.exit(2)

# 真实的 /auth/me 返回（由本地库 tenant 5 提供），这里只用于 sessionStorage 初始值；
# 页面 init() 会用真实 /auth/me 覆盖它 —— 正好验证「真实登录态」下门控生效。
ME = {"id": 42, "username": "scfy_admin", "nickname": "非遗管理员",
      "roles": ["ROLE_TENANT_ADMIN", "ROLE_MEMBER"],
      "tenantId": 5, "tenantName": "四川非遗", "accessLevel": "ADMIN"}

rows: list[dict] = []


def shot(page, no: str, name: str, note: str = "") -> None:
    path = OUT / f"{no}-{name}.png"
    page.screenshot(path=str(path))
    rows.append({"no": no, "name": name, "note": note,
                 "shot": str(path.relative_to(ROOT)).replace("\\", "/")})
    print(f"SHOT {no} {name} {note}")


def main() -> int:
    result = {"base": BASE, "shots": rows, "checks": []}
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(EDGE), headless=True,
                                    args=["--no-proxy-server"])
        ctx = browser.new_context(viewport={"width": 430, "height": 932},
                                  device_scale_factor=2, is_mobile=True, has_touch=True)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        page.goto(BASE + "/", wait_until="domcontentloaded")
        page.evaluate("""([t, u]) => {
            sessionStorage.setItem('aios_session', JSON.stringify({token: t, user: u}));
            localStorage.setItem('aios_think_mode', '0');
        }""", [TOKEN, ME])
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(3500)
        page.evaluate("() => { if (typeof oaSetMode === 'function') oaSetMode('oa'); }")
        page.wait_for_timeout(1500)

        # 真实 /auth/me 覆盖后的状态（验证门控确实由真实后端数据驱动）
        state = page.evaluate("""() => {
            const vis = e => !!e && e.getClientRects().length > 0;
            const img = document.getElementById('oaRobotImg');
            const scenes = [...document.querySelectorAll('#oaFeiyiScenes .feiyi-scene')];
            const kpis = [...document.querySelectorAll('#v-home .kpi-float')];
            return {
              auth: document.body.classList.contains('auth'),
              feiyi: document.body.classList.contains('feiyi-tenant'),
              feiyiAttr: document.documentElement.getAttribute('data-feiyi-tenant'),
              title: (document.getElementById('oaHomeTitle')||{}).textContent,
              sub: (document.getElementById('oaHomeSub')||{}).textContent,
              imgSrc: img ? img.getAttribute('src').slice(0,50) : '',
              isPanda: !!img && img.classList.contains('is-panda'),
              kpiVisible: kpis.filter(vis).length,
              sceneVisible: scenes.filter(vis).length,
              userTenant: (typeof state !== 'undefined' && state.user) ? state.user.tenantId : null,
            };
        }""")
        result["state"] = state
        print("STATE", json.dumps(state, ensure_ascii=False))
        shot(page, "01", "real-login-home", f"真实登录态非遗首页 feiyi={state['feiyi']}")

        # 真实 scfy 查询（通过场景卡点击触发 oaSend）
        page.evaluate("""() => {
            const s = document.querySelector('#oaFeiyiScenes .feiyi-scene');
            if (s) s.click();
        }""")
        last, stable = -1, 0
        for _ in range(60):
            page.wait_for_timeout(1500)
            n = page.evaluate("() => (document.getElementById('oaDockList').innerText || '').length")
            stable = stable + 1 if n == last else 0
            last = n
            if n > 200 and stable >= 3:
                break
        page.wait_for_timeout(1000)
        answer = page.evaluate("() => document.getElementById('oaDockList').innerText || ''")
        result["answerLen"] = len(answer)
        leaks = [x for x in ("/show/", "mcp__scfy__", "endpoint", "Error executing tool",
                             "缺失项", "行政区划编码", "下一轮可再查") if x in answer]
        result["leaks"] = leaks
        result["hasData"] = any(k in answer for k in ("国家级", "非遗", "项目", "四川"))
        shot(page, "02", "real-scfy-answer", f"真实 scfy 查询 answer_len={len(answer)} leaks={leaks}")
        print("ANSWER", "len", len(answer), "leaks", leaks, "tail", answer[-200:])

        result["pageErrors"] = errors
        browser.close()

    checks = []
    s = result["state"]
    checks.append(("真实登录态建立", s["auth"]))
    checks.append(("真实 /auth/me 驱动非遗门控", s["feiyi"] and s["feiyiAttr"] == "1"))
    checks.append(("用户 tenantId=5", s["userTenant"] == 5))
    checks.append(("标题为非遗小助手", "非遗" in (s["title"] or "")))
    checks.append(("熊猫形象显示", s["isPanda"] and "feiyi-panda" in s["imgSrc"]))
    checks.append(("四卡隐藏", s["kpiVisible"] == 0))
    checks.append(("场景卡显示", s["sceneVisible"] == 4))
    checks.append(("scfy 查询有回答", result["answerLen"] > 100))
    checks.append(("无接口/调试信息泄漏", len(result["leaks"]) == 0))
    checks.append(("无页面JS错误", len(result["pageErrors"]) == 0))
    result["checks"] = [{"name": k, "pass": bool(v)} for k, v in checks]

    (OUT / "report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    failed = [c for c in result["checks"] if not c["pass"]]
    print("\n===== CHECKS =====")
    for c in result["checks"]:
        print(("PASS " if c["pass"] else "FAIL ") + c["name"])
    if result["pageErrors"]:
        print("PAGE ERRORS:", result["pageErrors"][:5])
    print(f"\nRESULT {'PASS' if not failed else 'FAIL'} ({len(checks)-len(failed)}/{len(checks)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
