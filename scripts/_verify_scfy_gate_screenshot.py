# -*- coding: utf-8 -*-
"""非遗连接器 RESTRICTED 门控 UI 截图验收（V119）。

真实登录管理端 admin（tenant 0，非平台白名单），进入连接器配置页，
断言 scfy 卡片显示「平台未授权」+ 开关/保存按钮禁用，并截图留证。
再把 tenant 0 临时加入白名单，断言标签消失 + 开关可用，截图对比。
finally 恢复数据库现场。

判据纪律：DOM 真实渲染 + 截图（铁律 12），不仅看接口。
产物：docs/screenshots/scfy-restricted-gate-2026-11-28/
用法：agent/.venv/Scripts/python.exe scripts/_verify_scfy_gate_screenshot.py
"""
import os
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from playwright.sync_api import sync_playwright  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "scfy-restricted-gate-2026-11-28")
BASE = "http://127.0.0.1:8080/aios/web"
MYSQL = r"D:\dev\mysql\mysql-8.4.10-winx64\bin\mysql.exe"

results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + str(detail)[:180]) if detail else ""))


def sql(s):
    return subprocess.run([MYSQL, "-uroot", "aios", "-e", s],
                          capture_output=True, text=True, encoding="utf-8", errors="replace").stdout or ""


def open_connector_page(browser):
    page = browser.new_page(viewport={"width": 1440, "height": 960})
    page.goto(BASE + "/", wait_until="domcontentloaded")
    page.wait_for_selector("input", timeout=20000)
    inputs = page.locator("input")
    inputs.nth(0).fill("默认租户")
    inputs.nth(1).fill("admin")
    inputs.nth(2).fill("Admin@123")
    page.locator("button.login-btn").click()
    page.wait_for_timeout(3000)
    page.goto(BASE + "/connector-configs", wait_until="domcontentloaded")
    page.wait_for_timeout(3500)
    return page


def main():
    os.makedirs(OUT, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        try:
            # ---- 状态 1：非白名单（DEFAULT）----
            page = open_connector_page(browser)
            body = page.inner_text("body")
            check("S1 页面显示连接器接入卡片", "连接器接入（按租户）" in body, body[:120])
            check("S2 非遗卡片出现「平台未授权」标签", "平台未授权" in body)
            # 找 scfy 那张卡片里的开关与保存按钮
            card = page.locator(".access-item").filter(has_text="四川非遗")
            if card.count() == 0:
                card = page.locator(".access-item").filter(has_text="scfy")
            check("S3 定位到非遗连接器卡片", card.count() >= 1, f"cards={card.count()}")
            if card.count():
                sw = card.first.locator(".el-switch")
                sw_cls = sw.get_attribute("class") or ""
                check("S4 启用开关被禁用", "is-disabled" in sw_cls, sw_cls)
                btn = card.first.locator("button", has_text="保存配置")
                check("S5 保存按钮被禁用", "is-disabled" in (btn.get_attribute("class") or ""),
                      btn.get_attribute("class"))
                alert = card.first.locator(".el-alert")
                check("S6 警示文案说明仅平台名单内租户可用",
                      alert.count() > 0 and "平台授权名单" in alert.first.inner_text(),
                      alert.first.inner_text() if alert.count() else "no alert")
            page.screenshot(path=os.path.join(OUT, "01-denied-non-whitelist.png"), full_page=True)
            page.close()

            # ---- 状态 2：临时加入白名单 ----
            sql("INSERT INTO connector_allowed_tenant (connector_code, tenant_id, enabled, remark, created_by) "
                "VALUES ('scfy', 0, 1, 'verify-temp', 0) "
                "ON DUPLICATE KEY UPDATE enabled=1;")
            sql("UPDATE connector_tenant_access SET enabled=1, deleted_at=NULL, updated_at=NOW(6) "
                "WHERE tenant_id=0 AND connector_code='scfy';")
            page2 = open_connector_page(browser)
            body2 = page2.inner_text("body")
            check("S7 白名单内不再显示「平台未授权」", "平台未授权" not in body2)
            card2 = page2.locator(".access-item").filter(has_text="四川非遗")
            if card2.count() == 0:
                card2 = page2.locator(".access-item").filter(has_text="scfy")
            if card2.count():
                sw2 = card2.first.locator(".el-switch")
                check("S8 启用开关恢复可用", "is-disabled" not in (sw2.get_attribute("class") or ""),
                      sw2.get_attribute("class"))
            page2.screenshot(path=os.path.join(OUT, "02-allowed-whitelist.png"), full_page=True)
            page2.close()
        finally:
            browser.close()
            sql("DELETE FROM connector_allowed_tenant "
                "WHERE connector_code='scfy' AND tenant_id=0 AND remark='verify-temp';")
            sql("UPDATE connector_tenant_access SET enabled=0, deleted_at=NOW(6) "
                "WHERE tenant_id=0 AND connector_code='scfy';")

    ok = sum(results)
    print(f"\n=== {ok}/{len(results)} PASS ===")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
