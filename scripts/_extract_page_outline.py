#!/usr/bin/env python3
"""从真实页面抽取「功能点证据」：页头标题、说明条、卡片标题、主按钮文案。

用于生成功能清单时**不靠猜**：每个功能点的能力描述都取自该页真实渲染的文案。
用法：agent/.venv/Scripts/python.exe scripts/_extract_page_outline.py [platform|tenant|member]
产物：docs/screenshots/full-feature-audit-2026-11-30/outline-<role>.json
"""
from __future__ import annotations

import json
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
    "member": {"username": "fagai_li", "password": "User@123",
               "tenantName": "某某市某某区大数据管理局"},
}

ROUTES = [
    "/home", "/approvals", "/kb", "/kb/sync", "/kpi", "/workers", "/workers/grants",
    "/experts", "/tools", "/biz-systems", "/forms", "/connector-configs", "/connector-grants",
    "/results", "/pm/projects", "/pm/code-sync", "/gitee/projects", "/quotas", "/billing",
    "/model-accounts", "/accounts", "/audit", "/settings", "/settings/repo-config",
    "/settings/org-config", "/org-structure", "/admin", "/institutions", "/onboarding",
    "/resource-grants", "/cost-alloc", "/tenants", "/sys-roles", "/sys-apps", "/sys-models",
    "/approval-flows", "/content-reviews", "/review-records", "/notifications", "/profile",
]

JS = """() => {
  const pick = (sel, n) => Array.from(document.querySelectorAll(sel))
      .map(e => (e.innerText || '').trim().replace(/\\s+/g, ' '))
      .filter(t => t && t.length < 120).slice(0, n);
  return {
    hero: pick('.cfg-hero-title, .page-title, h1, h2', 3),
    alerts: pick('.el-alert__title', 4),
    cards: pick('.card-header span, .el-card__header', 8),
    buttons: pick('.el-button, button.btn', 14),
    tabs: pick('[role=tab]', 12),
    tables: pick('.el-table__header th', 14),
    empties: pick('.el-empty__description', 4),
  };
}"""


def main(role: str) -> int:
    r = httpx.Client(trust_env=False, timeout=20).post(API + "/api/v1/auth/login", json=ACCOUNTS[role])
    d = r.json()["data"]
    out: dict[str, dict] = {}
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=str(EDGE), headless=True, args=["--no-proxy-server"])
        page = b.new_page(viewport={"width": 1560, "height": 1020})
        page.goto(BASE + "/login", wait_until="domcontentloaded")
        page.evaluate("""([t,u])=>{localStorage.setItem('aios.token',t);
            localStorage.setItem('aios.user',JSON.stringify(u));}""", [d["accessToken"], d["user"]])
        for path in ROUTES:
            try:
                page.goto(BASE + path, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1600)
                if page.url.replace(BASE, "").split("?")[0] != path:
                    out[path] = {"denied": True}
                    print(f"↪ {path}")
                    continue
                out[path] = page.evaluate(JS)
                print(f"✓ {path} tabs={len(out[path]['tabs'])} cards={len(out[path]['cards'])}")
            except Exception as exc:  # noqa: BLE001
                out[path] = {"error": str(exc)[:160]}
                print(f"✗ {path} {str(exc)[:90]}")
        b.close()
    (OUT / f"outline-{role}.json").write_text(
        json.dumps({"role": role, "at": time.strftime("%F %T"), "pages": out},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "platform"))
