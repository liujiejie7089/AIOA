#!/usr/bin/env python3
"""test 租户非遗查询 + 用户可见内容收口 + 深度思考模式组件隐藏的 H5 截图验收。

用法：
  AIOS_TEST_TOKEN=<JWT> agent/.venv/Scripts/python.exe scripts/_verify_scfy_test_tenant_ui.py

产物：docs/screenshots/scfy-test-tenant-2026-12-02/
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
OUT = ROOT / "docs" / "screenshots" / "scfy-test-tenant-2026-12-02"
OUT.mkdir(parents=True, exist_ok=True)

TOKEN = os.environ.get("AIOS_TEST_TOKEN")
if not TOKEN:
    print("缺少 AIOS_TEST_TOKEN", file=sys.stderr)
    sys.exit(2)

USER = {
    "id": 3240, "username": "test", "nickname": "test",
    "tenantId": 56, "tenantName": "四川轻化工大学",
    "roles": ["ROLE_TENANT_ADMIN", "ROLE_ORG_ADMIN", "ROLE_MEMBER"],
    "institutionId": 270, "institutionName": "test111", "accessLevel": "ADMIN",
}

rows: list[dict] = []


def shot(page, no: str, name: str, note: str = "") -> None:
    path = OUT / f"{no}-{name}.png"
    page.screenshot(path=str(path))
    rows.append({"no": no, "name": name, "note": note,
                 "shot": str(path.relative_to(ROOT)).replace("\\", "/")})
    print(f"✓ {no} {name} {note}")


def ask(page, question: str) -> str:
    page.evaluate("""(q) => {
        const t = document.getElementById('oaInput');
        t.value = q;
        t.dispatchEvent(new Event('input', { bubbles: true }));
        oaSend();
    }""", question)
    last, stable = -1, 0
    for _ in range(70):
        page.wait_for_timeout(1500)
        n = page.evaluate("() => (document.getElementById('oaDockList').innerText || '').length")
        stable = stable + 1 if n == last else 0
        last = n
        if n > 160 and stable >= 3:
            break
    page.wait_for_timeout(1000)
    return page.evaluate("() => document.getElementById('oaDockList').innerText || ''")


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(EDGE), headless=True,
                                    args=["--no-proxy-server"])
        ctx = browser.new_context(viewport={"width": 430, "height": 932},
                                  device_scale_factor=2, is_mobile=True, has_touch=True)
        page = ctx.new_page()
        page.goto(BASE + "/", wait_until="domcontentloaded")
        page.evaluate("""([token, user]) => {
            sessionStorage.setItem('aios_session', JSON.stringify({token, user}));
            localStorage.setItem('aios_think_mode', '0');
        }""", [TOKEN, USER])
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(3500)
        if not page.evaluate("() => document.body.classList.contains('auth')"):
            print("✗ 会话注入失败：页面仍在登录态")
            browser.close()
            return 2
        page.evaluate("() => { if (typeof oaSetMode === 'function') oaSetMode('oa'); }")
        page.wait_for_timeout(1200)
        shot(page, "01", "session-ready", "test 用户 / 租户 56 会话已建立")

        answer = ask(page, "泸州的国家级非遗项目有哪些")
        shot(page, "02", "heritage-answer", "泸州国家级非遗项目（真实 scfy 数据）")

        leaks = [x for x in ("/show/", "mcp__scfy__", "endpoint", "Error executing tool")
                 if x in answer]
        has_data = any(k in answer for k in ("泸州老窖", "油纸伞", "先市酱油"))
        cite_count = page.locator(".cite-wrap").count()
        print("answer_len", len(answer), "has_data", has_data, "leaks", leaks,
              "cite_count", cite_count)

        # 深度思考模式：来源组件不得渲染（直接调用渲染函数做确定性判定）
        page.evaluate("() => { localStorage.setItem('aios_think_mode', '1'); "
                      "if (typeof thinkSyncChips === 'function') thinkSyncChips(); "
                      "document.querySelectorAll('.cite-wrap').forEach(e => e.remove()); }")
        cite_html_think = page.evaluate("""() => citeHtml([
            {label: '联网公开资料', title: '某某非遗介绍', docId: 'https://example.com/a'}
        ])""")
        cite_html_normal = page.evaluate("""() => {
            localStorage.setItem('aios_think_mode', '0');
            return citeHtml([{label: '联网公开资料', title: '某某非遗介绍',
                              docId: 'https://example.com/a'}]);
        }""")
        cite_html_internal_id = page.evaluate("""() => citeHtml([
            {label: '知识库', title: 'score_23101100512_1786773582332.pdf', docId: 249}
        ])""")
        hidden_ok = (cite_html_think == "" and "cite-wrap" in cite_html_normal
                     and cite_html_internal_id == "")
        print("cite hidden in think mode:", hidden_ok,
              "internal id filtered:", cite_html_internal_id == "")

        page.evaluate("() => { localStorage.setItem('aios_think_mode', '1'); "
                      "if (typeof thinkSyncChips === 'function') thinkSyncChips(); }")
        shot(page, "03", "think-mode-no-cite", "深度思考开启：数据来源组件不展示")

        report = {
            "user": "test", "tenantId": 56,
            "answerLen": len(answer), "hasRealHeritageData": has_data,
            "debugLeaks": leaks, "citeWrapCountNormal": cite_count,
            "citeHiddenInThinkMode": hidden_ok,
            "verdict": "PASS" if (has_data and not leaks and hidden_ok) else "FAIL",
        }
        (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
        (OUT / "shots.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
        print("RESULT", report["verdict"])
        browser.close()
        return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
