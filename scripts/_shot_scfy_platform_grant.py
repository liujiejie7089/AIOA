#!/usr/bin/env python3
"""平台管理员「连接器授权」界面截图（V120 / docs/106）。

截图全部来自**真实管理端页面**（5173 dev server + 真实 8080 接口），
不是 harness 仿画：先用真实 admin 登录态写 localStorage，再打开
/connector-grants，临时给租户 2 分配一次非遗连接器，采集三张图后
原样恢复数据库现场（复用验收脚本的 snapshot/restore）。

用法：agent/.venv/Scripts/python.exe scripts/_shot_scfy_platform_grant.py
产物：docs/screenshots/scfy-platform-grant/*.png
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import _verify_scfy_platform_grant as v  # noqa: E402

OUT = ROOT / "docs" / "screenshots" / "scfy-platform-grant"
BASE = "http://127.0.0.1:5173"
API = "http://127.0.0.1:8080"

CHROME_CANDIDATES = [
    Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright" /
    "chromium_headless_shell-1243" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright" /
    "chromium_headless_shell-1234" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe",
]


def main() -> int:
    chrome = next((p for p in CHROME_CANDIDATES if p.exists()), None)
    if chrome is None:
        print("✗ 找不到 chrome-headless-shell")
        return 2

    r = httpx.Client(trust_env=False).post(
        API + "/api/v1/auth/login",
        json={"username": "admin", "password": "Admin@123", "tenantName": "默认租户"})
    data = r.json().get("data") or {}
    token, user = data.get("accessToken"), data.get("user")
    if not token:
        print("✗ admin 登录失败")
        return 2

    OUT.mkdir(parents=True, exist_ok=True)
    saved = v.snapshot()
    try:
        st, body = v.api("PUT", "/api/v1/admin/connector-grant/scfy/assignments/2",
                         token, {"grantMode": "PROVISIONED", "reason": "截图验收：分配给大数据管理局"})
        if st != 200 or (body.get("code") not in (0, None)):
            print("✗ 临时分配失败：", str(body)[:300])
            return 2

        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=str(chrome), headless=True,
                                        args=["--no-proxy-server"])
            page = browser.new_page(viewport={"width": 1560, "height": 1020},
                                    device_scale_factor=1)
            page.goto(BASE + "/", wait_until="domcontentloaded")
            page.evaluate("""([token, user]) => {
              localStorage.setItem('aios.token', token);
              localStorage.setItem('aios.user', JSON.stringify(user));
            }""", [token, user])
            page.goto(BASE + "/connector-grants", wait_until="networkidle")
            page.wait_for_selector("text=连接器授权（平台管理员）", timeout=20000)
            page.wait_for_selector("text=某某市某某区大数据管理局", timeout=20000)
            page.screenshot(path=str(OUT / "01-assignment-list.png"), full_page=True)

            page.get_by_role("button", name="分配租户").click()
            page.wait_for_selector(".el-dialog", timeout=10000)
            page.locator(".el-dialog .el-select").click()
            page.wait_for_selector(".el-select-dropdown__item:visible", timeout=10000)
            page.locator(".el-select-dropdown__item:visible", has_text="大数据管理局").first.click()
            page.get_by_text("并代租户启用").click()
            page.get_by_placeholder("会写入授权审计，必填").fill("截图验收：演示分配弹窗")
            page.wait_for_timeout(400)
            page.screenshot(path=str(OUT / "02-grant-dialog.png"), full_page=True)
            page.get_by_role("button", name="取消").click()

            page.get_by_role("tab", name="授权日志").click()
            page.wait_for_selector("text=GRANT", timeout=10000)
            page.screenshot(path=str(OUT / "03-grant-audit.png"), full_page=True)
            browser.close()

        for name in ("01-assignment-list.png", "02-grant-dialog.png", "03-grant-audit.png"):
            p = OUT / name
            print(f"✓ {p} ({p.stat().st_size} B)" if p.exists() else f"✗ 缺少 {p}")
        return 0 if all((OUT / n).exists() for n in (
                "01-assignment-list.png", "02-grant-dialog.png", "03-grant-audit.png")) else 1
    finally:
        v.restore(*saved)
        print("✓ 截图用临时授权已恢复")


if __name__ == "__main__":
    sys.exit(main())
