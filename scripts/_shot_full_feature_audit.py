#!/usr/bin/env python3
"""全项目功能点截图测试（管理端 · 两种身份逐路由）。

对 router/index.ts 里的**全部路由**在两种身份下逐一访问：
  · platform = admin / 默认租户（ROLE_ADMIN）
  · tenant   = dsj_admin / 某某市某某区大数据管理局（ROLE_TENANT_ADMIN）

每页采集：最终 URL（判断是否被权限重定向）、主标题、console 报错、4xx/5xx 请求、
整页截图。结果落 docs/screenshots/full-feature-audit-2026-11-30/report-<role>.json。

用法：agent/.venv/Scripts/python.exe scripts/_shot_full_feature_audit.py [platform|tenant]
"""
from __future__ import annotations

import json
import os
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
    # 普通成员（ROLE_MEMBER）：用于验证三级权限的最低档
    "member": {"username": "fagai_li", "password": "User@123",
               "tenantName": "某某市某某区大数据管理局"},
}

# (序号, 路由, 菜单名, 期望可见层级, 说明)
ROUTES = [
    ("01", "/home", "首页", "all", "工作台入口 + 子应用入口"),
    ("02", "/approvals", "审批中心", "all", "待办/已办/我发起"),
    ("03", "/kb", "知识库", "all", "文档与切片管理"),
    ("04", "/kb/sync", "主动缓存", "all", "三方入库任务"),
    ("05", "/kpi", "经营数据", "tenant", "租户级看板"),
    ("06", "/workers", "数字员工", "role", "数字人配置"),
    ("07", "/workers/grants", "数字人授权", "role", "席位+岗位授权"),
    ("08", "/experts", "专家配置", "role", "专家包管理"),
    ("09", "/tools", "业务工具", "tenant", "工具注册表"),
    ("10", "/biz-systems", "业务系统", "tenant", "业务系统接入"),
    ("11", "/forms", "表单设计器", "role", "动态表单"),
    ("12", "/connector-configs", "连接器配置", "tenant", "租户级连接器密钥"),
    ("13", "/connector-grants", "连接器授权", "platform", "V120 平台分配租户"),
    ("14", "/results", "成果沉淀", "tenant", "成果库"),
    ("15", "/pm/projects", "项目管理", "role", "PM 项目"),
    ("16", "/pm/code-sync", "代码入库", "role", "webhook 入库统计"),
    ("17", "/gitee/projects", "仓库总览", "role", "Gitee 仓库全量"),
    ("18", "/quotas", "配额管理", "tenant", "额度与预警"),
    ("19", "/billing", "计费与用量", "tenant", "计量明细/四维统计"),
    ("20", "/model-accounts", "模型账号", "all", "自有/共享/公司账号"),
    ("21", "/accounts", "账号管理", "role", "账号与计费归属"),
    ("22", "/audit", "操作审计", "tenant", "审计日志"),
    ("23", "/settings", "系统参数", "tenant", "平台参数"),
    ("24", "/settings/repo-config", "仓库配置", "role", "企业初始化/组织/令牌"),
    ("25", "/settings/org-config", "机构参数", "role", "机构级参数"),
    ("26", "/org-structure", "组织与员工", "role", "部门树/员工名册"),
    ("27", "/admin", "人员管理", "role", "人员页签"),
    ("28", "/institutions", "机构管理", "tenant", "机构 CRUD"),
    ("29", "/onboarding", "入驻进度", "tenant", "入驻流程"),
    ("30", "/resource-grants", "资源授权", "tenant", "资源池授权"),
    ("31", "/cost-alloc", "费用分摊", "tenant", "成本分摊"),
    ("32", "/tenants", "租户管理", "platform", "租户 CRUD"),
    ("33", "/sys-roles", "角色与权限", "platform", "角色/权限点"),
    ("34", "/sys-apps", "功能管理", "platform", "子应用管理"),
    ("35", "/sys-models", "模型管理", "platform", "模型与价格"),
    ("36", "/sys-permissions", "权限点（重定向）", "platform", "旧深链应重定向 /sys-roles"),
    ("37", "/approval-flows", "审批流配置", "tenant", "知会对象配置"),
    ("38", "/content-reviews", "内容审核", "platform", "数字员工/专家审核"),
    ("39", "/review-records", "审核记录", "role", "审核历史"),
    ("40", "/notifications", "消息中心", "all", "站内通知"),
    ("41", "/profile", "个人信息", "all", "资料与改密"),
    ("42", "/login", "登录页", "all", "公开页"),
]


def login(role: str) -> tuple[str, dict]:
    acc = ACCOUNTS[role]
    r = httpx.Client(trust_env=False, timeout=20).post(API + "/api/v1/auth/login", json=acc)
    data = r.json().get("data") or {}
    if not data.get("accessToken"):
        raise SystemExit(f"✗ {role} 登录失败：{str(r.json())[:300]}")
    return data["accessToken"], data["user"]


def sweep(role: str) -> int:
    token, user = login(role)
    out_dir = OUT / role
    out_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(EDGE), headless=True,
                                    args=["--no-proxy-server", "--disable-dev-shm-usage"])
        ctx = browser.new_context(viewport={"width": 1560, "height": 1020},
                                  device_scale_factor=1)
        page = ctx.new_page()

        errs: list[str] = []
        bad: list[str] = []
        page.on("console", lambda m: errs.append(m.text[:300]) if m.type == "error" else None)
        page.on("pageerror", lambda e: errs.append("pageerror: " + str(e)[:300]))
        page.on("response", lambda r: bad.append(f"{r.status} {r.request.method} {r.url[:160]}")
                if r.status >= 400 and "/api/" in r.url else None)

        page.goto(BASE + "/login", wait_until="domcontentloaded")
        page.evaluate("""([token, user]) => {
          localStorage.setItem('aios.token', token);
          localStorage.setItem('aios.user', JSON.stringify(user));
        }""", [token, user])

        for no, path, name, tier, note in ROUTES:
            errs.clear()
            bad.clear()
            t0 = time.time()
            try:
                page.goto(BASE + path, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1800)
            except Exception as exc:  # noqa: BLE001
                rows.append({"no": no, "path": path, "name": name, "tier": tier, "note": note,
                             "finalUrl": "", "heading": "", "redirected": False,
                             "console": [str(exc)[:300]], "http4xx5xx": [], "shot": ""})
                continue
            final = page.url.replace(BASE, "")
            heading = ""
            try:
                heading = (page.evaluate(
                    """() => {
                        const el = document.querySelector('h1,h2,.page-title,.el-page-header__content');
                        return el ? el.innerText.trim().slice(0,80) : '';
                    }""") or "").strip()
            except Exception:  # noqa: BLE001
                pass
            fname = f"{no}-{path.strip('/').replace('/', '-') or 'root'}.png"
            fpath = out_dir / fname
            try:
                page.screenshot(path=str(fpath), full_page=True)
            except Exception:  # noqa: BLE001
                pass
            rows.append({
                "no": no, "path": path, "name": name, "tier": tier, "note": note,
                "finalUrl": final,
                "heading": heading,
                "redirected": final.split("?")[0] != path.split("?")[0],
                "console": list(dict.fromkeys(errs))[:8],
                "http4xx5xx": list(dict.fromkeys(bad))[:8],
                "shot": str(fpath.relative_to(ROOT)).replace("\\", "/"),
                "ms": int((time.time() - t0) * 1000),
            })
            flag = "↪" if rows[-1]["redirected"] else " "
            print(f"{flag} {no} {path:26s} {len(rows[-1]['http4xx5xx'])}xx "
                  f"err={len(rows[-1]['console'])} {rows[-1]['ms']}ms  {heading[:28]}")

        browser.close()

    (OUT / f"report-{role}.json").write_text(
        json.dumps({"role": role, "user": user, "generatedAt": time.strftime("%F %T"),
                    "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")

    denied = [r for r in rows if r["redirected"]]
    withErr = [r for r in rows if r["http4xx5xx"] or r["console"]]
    print(f"\n=== {role} 汇总：{len(rows)} 页 / 重定向 {len(denied)} / 有报错 {len(withErr)} ===")
    for r in denied:
        print(f"  ↪ {r['no']} {r['path']} -> {r['finalUrl']}")
    for r in withErr:
        print(f"  ! {r['no']} {r['path']} 4xx={r['http4xx5xx'][:3]} console={r['console'][:2]}")
    return 0


if __name__ == "__main__":
    role = sys.argv[1] if len(sys.argv) > 1 else "platform"
    if not EDGE.exists():
        raise SystemExit(f"✗ 缺少 Edge：{EDGE}")
    sys.exit(sweep(role))
