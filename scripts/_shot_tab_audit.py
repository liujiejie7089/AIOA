#!/usr/bin/env python3
"""页签级功能点截图：把多页签页面逐页签点开截图。

管理端每个 `el-tabs` 页签都是一个独立功能点（不同接口 + 不同表格）。
按路由进入后枚举可见页签，逐个点击并截图，同时记录该页签下的 4xx/5xx 与控制台报错。

用法：agent/.venv/Scripts/python.exe scripts/_shot_tab_audit.py [platform|tenant]
产物：docs/screenshots/full-feature-audit-2026-11-30/<role>/tabs/
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "screenshots" / "full-feature-audit-2026-11-30"
BASE = "http://127.0.0.1:5173"
API = "http://127.0.0.1:8080"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

ACCOUNTS = {
    "platform": {"username": "admin", "password": "Admin@123", "tenantName": "默认租户"},
    "tenant": {"username": "dsj_admin", "password": "Admin@123",
               "tenantName": "某某市某某区大数据管理局"},
}

# 有多页签的页面（来自 `grep -c el-tab-pane`），按业务域排序
TAB_PAGES = [
    ("t01", "/approvals", "审批中心"),
    ("t02", "/kb", "知识库"),
    ("t03", "/kb/sync", "主动缓存"),
    ("t04", "/workers/grants", "数字人授权"),
    ("t05", "/model-accounts", "模型账号"),
    ("t06", "/accounts", "账号管理"),
    ("t07", "/billing", "计费与用量"),
    ("t08", "/resource-grants", "资源授权"),
    ("t09", "/org-structure", "组织与员工"),
    ("t10", "/notifications", "消息中心"),
    ("t11", "/sys-roles", "角色与权限"),
    ("t12", "/sys-apps", "功能管理"),
    ("t13", "/sys-models", "模型管理"),
    ("t14", "/connector-grants", "连接器授权"),
]


def login(role: str) -> tuple[str, dict]:
    r = httpx.Client(trust_env=False, timeout=20).post(API + "/api/v1/auth/login", json=ACCOUNTS[role])
    d = r.json().get("data") or {}
    if not d.get("accessToken"):
        raise SystemExit(f"✗ {role} 登录失败：{str(r.json())[:200]}")
    return d["accessToken"], d["user"]


def slug(s: str) -> str:
    s = re.sub(r"[\\/:*?\"<>|\s]+", "-", s.strip())
    return s[:28] or "tab"


def main(role: str) -> int:
    token, user = login(role)
    root = OUT / role / "tabs"
    root.mkdir(parents=True, exist_ok=True)
    report: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(EDGE), headless=True,
                                    args=["--no-proxy-server"])
        page = browser.new_page(viewport={"width": 1560, "height": 1020})
        bad: list[str] = []
        errs: list[str] = []
        page.on("response", lambda r: bad.append(f"{r.status} {r.request.method} {r.url[:140]}")
                if r.status >= 400 and "/api/" in r.url else None)
        page.on("console", lambda m: errs.append(m.text[:200]) if m.type == "error" else None)

        page.goto(BASE + "/login", wait_until="domcontentloaded")
        page.evaluate("""([t,u])=>{localStorage.setItem('aios.token',t);
            localStorage.setItem('aios.user',JSON.stringify(u));}""", [token, user])

        for no, path, name in TAB_PAGES:
            bad.clear()
            errs.clear()
            try:
                page.goto(BASE + path, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1600)
            except Exception as exc:  # noqa: BLE001
                report.append({"no": no, "path": path, "name": name, "tabs": [],
                               "error": str(exc)[:200]})
                continue
            if page.url.replace(BASE, "").split("?")[0] != path:
                report.append({"no": no, "path": path, "name": name, "tabs": [],
                               "error": f"redirected -> {page.url}"})
                print(f"↪ {no} {path} 被重定向，跳过")
                continue

            labels = [t.strip() for t in page.locator("[role=tab]").all_inner_texts() if t.strip()]
            # 去重但保留顺序（el-tabs 有时会把内部 span 也标 role=tab）
            seen: list[str] = []
            for lb in labels:
                if lb not in seen:
                    seen.append(lb)
            rows = []
            for i, lb in enumerate(seen):
                bad.clear()
                errs.clear()
                try:
                    page.get_by_role("tab", name=lb, exact=True).first.click()
                    page.wait_for_timeout(1100)
                    shot = root / f"{no}-{i + 1}-{slug(lb)}.png"
                    page.screenshot(path=str(shot), full_page=True)
                    rows.append({"tab": lb, "shot": str(shot.relative_to(ROOT)).replace("\\", "/"),
                                 "http4xx5xx": list(dict.fromkeys(bad))[:6],
                                 "console": list(dict.fromkeys(errs))[:4]})
                except Exception as exc:  # noqa: BLE001
                    rows.append({"tab": lb, "shot": "", "error": str(exc)[:160]})
                flag = "!" if rows[-1].get("http4xx5xx") or rows[-1].get("console") else " "
                print(f"{flag} {no} {path} [{i + 1}/{len(seen)}] {lb}")
            report.append({"no": no, "path": path, "name": name, "tabs": rows})
            page.wait_for_timeout(200)

        browser.close()

    (OUT / f"report-{role}-tabs.json").write_text(
        json.dumps({"role": role, "generatedAt": time.strftime("%F %T"), "pages": report},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    total = sum(len(r["tabs"]) for r in report)
    badcnt = sum(1 for r in report for t in r["tabs"] if t.get("http4xx5xx") or t.get("console"))
    print(f"\n=== {role} 页签汇总：{len(report)} 页 / {total} 个页签 / 有报错 {badcnt} ===")
    for r in report:
        for t in r["tabs"]:
            if t.get("http4xx5xx") or t.get("console"):
                print(f"  ! {r['path']} · {t['tab']} 4xx={t.get('http4xx5xx')} console={t.get('console')}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "platform"))
