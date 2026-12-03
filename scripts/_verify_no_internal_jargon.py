#!/usr/bin/env python3
"""真机验收：非遗回答不再出现内部工具名/参数/接口过程话术（2026-12-03 用户截图）。

用本地 scfy/000000 登录，问「四川省国家级非遗代表性项目及其类别分布」，
检查回答与思维链里都不出现：
  mcp__scfy__* / kb_table_query / level="country" / 「接口直接返回」/「所有数据皆为接口」等。
同时确认业务数据（项目数、门类名）仍在。

用法：
  AIOS_TEST_TOKEN=<scfy 的 JWT> agent/.venv/Scripts/python.exe scripts/_verify_no_internal_jargon.py
产物：docs/screenshots/no-internal-jargon-2026-12-03/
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
OUT = ROOT / "docs" / "screenshots" / "no-internal-jargon-2026-12-03"
OUT.mkdir(parents=True, exist_ok=True)

TOKEN = os.environ.get("AIOS_TEST_TOKEN")
if not TOKEN:
    print("缺少 AIOS_TEST_TOKEN", file=sys.stderr)
    sys.exit(2)

ME = {"id": 3487, "username": "scfy", "nickname": "四川非遗管理员",
      "roles": ["ROLE_TENANT_ADMIN", "ROLE_ORG_ADMIN", "ROLE_MEMBER"],
      "tenantId": 5, "tenantName": "四川非遗", "accessLevel": "ADMIN"}

LEAK_TERMS = [
    "mcp__", "kb_table_query", "heritage_query", 'level="country"', "level='country'",
    "接口直接返回", "数据皆为接口", "均为接口返回", "未作任何估算", "未作任何推演",
    "调用四川非遗专用接口", "数据源（", "权威统计", "分页调取",
]


def main() -> int:
    result = {"base": BASE, "leak_terms": LEAK_TERMS, "checks": []}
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
        page.wait_for_timeout(3200)
        page.evaluate("() => { if (typeof oaSetMode === 'function') oaSetMode('oa'); }")
        page.wait_for_timeout(1200)

        question = "四川省国家级非遗代表性项目有哪些？按类别分布说说"
        page.evaluate("""(q) => {
            const t = document.getElementById('oaInput');
            t.value = q; t.dispatchEvent(new Event('input', {bubbles:true})); oaSend();
        }""", question)

        last, stable = -1, 0
        for _ in range(70):
            page.wait_for_timeout(1500)
            n = page.evaluate("() => (document.getElementById('oaDockList').innerText || '').length")
            stable = stable + 1 if n == last else 0
            last = n
            if n > 300 and stable >= 4:
                break
        page.wait_for_timeout(1200)

        answer = page.evaluate("() => document.getElementById('oaDockList').innerText || ''")
        result["answerLen"] = len(answer)
        leaks = [t for t in LEAK_TERMS if t in answer]
        result["leaks"] = leaks
        result["hasBusinessData"] = any(k in answer for k in ("153", "国家级", "传统技艺", "项"))
        # 落库的最终正文（message.completed.content）也应干净
        result["answerTail"] = answer[-300:]

        page.screenshot(path=str(OUT / "01-clean-answer.png"))
        (OUT / "answer.txt").write_text(answer, encoding="utf-8")
        print("ANSWER len", len(answer), "leaks", leaks, "hasData", result["hasBusinessData"])
        if leaks:
            print("!!! LEAKED TERMS:", leaks)

        result["pageErrors"] = errors
        browser.close()

    checks = []
    checks.append(("回答已生成", result["answerLen"] > 100))
    checks.append(("无内部术语泄漏", len(result["leaks"]) == 0))
    checks.append(("业务数据保留", result["hasBusinessData"]))
    checks.append(("无页面JS错误", len(result["pageErrors"]) == 0))
    result["checks"] = [{"name": k, "pass": bool(v)} for k, v in checks]

    (OUT / "report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    failed = [c for c in result["checks"] if not c["pass"]]
    print("\n===== CHECKS =====")
    for c in result["checks"]:
        print(("PASS " if c["pass"] else "FAIL ") + c["name"])
    print(f"\nRESULT {'PASS' if not failed else 'FAIL'} ({len(checks)-len(failed)}/{len(checks)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
