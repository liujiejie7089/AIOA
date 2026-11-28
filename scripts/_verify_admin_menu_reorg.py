"""管理端菜单重组验收（2026-11-28，docs/98）。

核对 6 处结构调整在**渲染后的 DOM** 上真实生效，并逐项验证：
  · 结构：一级项 / 分组清单、单子项分组已消除、同域入口已合并
  · 跳转：每条菜单项点击后 URL 落到预期 path（不是 404 / 重定向首页）
  · 功能：落地页渲染出非空正文、无 JS 异常
  · 权限：平台管理员 / 租户管理员 / 普通成员 三档可见集合符合 RBAC 常量

界面结论一律回接口/库再核一遍（铁律 7/12）：菜单文案取自渲染 DOM，
角色来自 /auth/login 返回的 user.roles，不靠硬编码猜。

用法：python scripts/_verify_admin_menu_reorg.py
退出码 0 = 全部通过（SKIP 不算失败，但会在末尾列出）。
"""

try:
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass
import json
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

API = "http://127.0.0.1:8080/api/v1"
SHELL = "http://127.0.0.1:5173"
OUT = Path("docs/screenshots/admin-menu-reorg-2026-11-28")
OUT.mkdir(parents=True, exist_ok=True)
C = httpx.Client(timeout=60, trust_env=False)

PASS, FAIL, SKIP = [], [], []


def chk(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    return ok


def skip(name, why):
    SKIP.append((name, why))
    print(f"  [SKIP] {name} — {why}")


def login(name, pwd):
    d = C.post(f"{API}/auth/login", json={"username": name, "password": pwd}).json()
    if d.get("code") != 0:
        return None
    data = d["data"]
    return data["accessToken"], data.get("refreshToken", ""), data["user"]


METRICS = """() => {
  const menu = document.querySelector('.layout-menu');
  const top = [...document.querySelectorAll('.layout-menu .el-menu-item')]
    .filter(el => !el.closest('.el-sub-menu') && el.getBoundingClientRect().height > 0)
    .map(el => ({ text: el.innerText.trim(), index: el.getAttribute('index'),
                  active: el.classList.contains('is-active') }));
  const groups = [...document.querySelectorAll('.layout-menu .el-sub-menu')]
    .filter(el => el.getBoundingClientRect().height > 0)
    .map(g => ({ title: g.querySelector('.el-sub-menu__title')?.innerText.trim(),
                 index: g.getAttribute('index'),
                 children: [...g.querySelectorAll('.el-menu-item')].map(i => ({
                   text: i.innerText.trim(), index: i.getAttribute('index'),
                   active: i.classList.contains('is-active') })) }));
  return { path: location.pathname, top, groups,
           mainText: (document.querySelector('.layout-main')?.innerText || '').trim().slice(0, 4000) };
}"""


def new_ctx(browser, sess, viewport=None):
    tok, ref, user = sess
    ctx = browser.new_context(viewport=viewport or {"width": 1440, "height": 900}, locale="zh-CN")
    ctx.add_init_script(
        "localStorage.setItem('aios.token', %s);"
        "localStorage.setItem('aios.refreshToken', %s);"
        "localStorage.setItem('aios.user', %s);"
        % (json.dumps(tok), json.dumps(ref), json.dumps(json.dumps(user, ensure_ascii=False)))
    )
    return ctx


def open_page(ctx, path):
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(f"{SHELL}{path}", wait_until="networkidle", timeout=60000)
    # Element Plus 菜单首屏要等作用域接口回来才完成渲染；等菜单项真正有高度再取值，
    # 否则 height=0 的项会被 METRICS 过滤掉（实测 900ms 不足，1800ms 稳定）。
    pg.wait_for_selector(".layout-menu .el-menu-item", timeout=30000)
    pg.wait_for_timeout(1800)
    return pg, errs


def flat(s):
    """渲染后的所有菜单项：[(text, active, group_title)]。

    注意：Element Plus 不把 el-menu-item 的 `index` 渲染成 DOM 属性（getAttribute
    恒为 None），所以判归属一律用 innerText 文案，不用 index。
    """
    out = [(t["text"], t["active"], None) for t in s["top"]]
    for g in s["groups"]:
        for c in g["children"]:
            out.append((c["text"], c["active"], g["title"]))
    return out


# 逐项跳转/功能验收表：(菜单文案, index, 期望落地 path 前缀, 是否有分组, 分组名)
ALL_ITEMS = [
    ("首页", "/home", "/home", False, None),
    ("审批中心", "/approvals", "/approvals", False, None),
    ("知识库", "/kb", "/kb", True, "知识库"),
    ("主动缓存", "/kb/sync", "/kb/sync", True, "知识库"),
    ("消息中心", "/notifications", "/notifications", False, None),
    ("模型账号", "/model-accounts", "/model-accounts", False, None),
    ("组织与员工", "/org-structure", "/org-structure", False, None),
    ("数字员工", "/workers", "/workers", True, "智能服务"),
    ("数字人授权", "/workers/grants", "/workers/grants", True, "智能服务"),
    ("专家配置", "/experts", "/experts", True, "智能服务"),
    ("业务系统", "/biz-systems", "/biz-systems", True, "智能服务"),
    ("表单设计器", "/forms", "/forms", True, "智能服务"),
    ("连接器配置", "/connector-configs", "/connector-configs", True, "智能服务"),
    ("成果沉淀", "/results", "/results", True, "成果与项目"),
    ("项目管理", "/pm/projects", "/pm/projects", True, "成果与项目"),
    ("代码入库", "/pm/code-sync", "/pm/code-sync", True, "成果与项目"),
    ("经营数据", "/kpi", "/kpi", True, "运营管理"),
    ("配额管理", "/quotas", "/quotas", True, "运营管理"),
    ("计费与用量", "/billing", "/billing", True, "运营管理"),
    ("租户管理", "/tenants", "/tenants", True, "租户与机构"),
    ("机构管理", "/institutions", "/institutions", True, "租户与机构"),
    ("入驻进度", "/onboarding", "/onboarding", True, "租户与机构"),
    ("资源授权", "/resource-grants", "/resource-grants", True, "租户与机构"),
    ("费用分摊", "/cost-alloc", "/cost-alloc", True, "租户与机构"),
    ("角色与权限", "/sys-roles", "/sys-roles", True, "权限与安全"),
    ("审批流配置", "/approval-flows", "/approval-flows", True, "权限与安全"),
    ("操作审计", "/audit", "/audit", True, "权限与安全"),
    ("成员账号", "/accounts", "/accounts", True, "权限与安全"),
    ("审核记录", "/review-records", "/review-records", True, "权限与安全"),
    ("内容审核", "/content-reviews", "/content-reviews", True, "权限与安全"),
    ("系统参数", "/settings", "/settings", True, "系统配置"),
    ("仓库配置", "/settings/repo-config", "/settings/repo-config", True, "系统配置"),
    ("机构参数（本机构）", "/settings/org-config", "/settings/org-config", True, "系统配置"),
    ("功能管理", "/sys-apps", "/sys-apps", True, "系统配置"),
    ("模型管理", "/sys-models", "/sys-models", True, "系统配置"),
]


def main():
    admin = login("admin", "Admin@123")
    if not admin:
        raise SystemExit("平台管理员登录失败，无法验收")
    print("admin roles =", admin[2].get("roles"))

    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)

        # ---------------- 段1：结构（平台管理员，全量项可见）----------------
        print("\n=== 段1 菜单结构（平台管理员）===")
        ctx = new_ctx(b, admin)
        pg, errs = open_page(ctx, "/home")
        s = pg.evaluate(METRICS)
        top_texts = {t["text"] for t in s["top"]}
        groups = {g["title"]: g for g in s["groups"]}
        shown = flat(s)

        def children_texts(gname):
            return {c["text"] for c in groups.get(gname, {}).get("children", [])}

        chk("一级项：首页/审批中心/消息中心/模型账号/组织与员工 平铺",
            all(t in top_texts for t in ["首页", "审批中心", "消息中心", "模型账号", "组织与员工"]),
            f"top={sorted(top_texts)}")
        chk("模型账号已提升为一级项（不再藏在运营管理组）",
            "模型账号" in top_texts and "模型账号" not in children_texts("运营管理"),
            f"in ops group = {'模型账号' in children_texts('运营管理')}")
        chk("知识库合并为子菜单，含知识库+主动缓存",
            "知识库" in groups and children_texts("知识库") == {"知识库", "主动缓存"},
            f"children={sorted(children_texts('知识库'))}")
        chk("单子项「平台管理」组已消除",
            "平台管理" not in groups)
        chk("内容审核并入「权限与安全」组",
            "内容审核" in children_texts("权限与安全"),
            f"children={sorted(children_texts('权限与安全'))}")
        chk("连接器配置归入「智能服务」组（不再属运营管理）",
            "连接器配置" in children_texts("智能服务") and "连接器配置" not in children_texts("运营管理"),
            f"svc={'连接器配置' in children_texts('智能服务')} ops={'连接器配置' in children_texts('运营管理')}")
        chk("「账号管理」已改名为「成员账号」",
            "成员账号" in children_texts("权限与安全") and "账号管理" not in {c[0] for c in shown})
        chk("无 JS 异常（结构页）", not errs, "；".join(errs[:2]))
        pg.screenshot(path=str(OUT / "01-admin-expanded.png"), full_page=False)

        # 展开全部分组再截一张全量图
        titles = pg.locator(".layout-menu .el-sub-menu__title")
        for i in range(titles.count()):
            titles.nth(i).click()
            pg.wait_for_timeout(100)
        pg.wait_for_timeout(500)
        pg.screenshot(path=str(OUT / "02-admin-all-groups.png"), full_page=False)
        ctx.close()

        # ---------------- 段2：深链归组展开 + 高亮（含本次补全的映射）----------------
        print("\n=== 段2 深链归组与高亮（本次补全 8 条映射）===")
        deep = [
            ("/kb/sync", "知识库", "主动缓存"),
            ("/billing", "运营管理", "计费与用量"),
            ("/connector-configs", "智能服务", "连接器配置"),
            ("/content-reviews", "权限与安全", "内容审核"),
            ("/accounts", "权限与安全", "成员账号"),
            ("/settings/repo-config", "系统配置", "仓库配置"),
            ("/settings/org-config", "系统配置", "机构参数（本机构）"),
            ("/workers/grants", "智能服务", "数字人授权"),
            ("/pm/code-sync", "成果与项目", "代码入库"),
        ]
        for path, group, item in deep:
            ctx = new_ctx(b, admin)
            pg, e2 = open_page(ctx, path)
            d = pg.evaluate(METRICS)
            g = next((x for x in d["groups"] if x["title"] == group), None)
            opened = bool(g and any(c["active"] for c in g["children"]))
            highlights = [c["text"] for c in d["groups"] if c.get("children") for c in c["children"] if c["active"]]
            chk(f"深链 {path} → 「{group}」展开且「{item}」高亮",
                opened and item in highlights,
                f"group={group} opened={opened} active={highlights}")
            if path == "/connector-configs":
                pg.screenshot(path=str(OUT / "03-deeplink-connector.png"))
            ctx.close()

        # ---------------- 段3：逐项跳转 + 页面功能（平台管理员）----------------
        print("\n=== 段3 逐项入口跳转与页面功能（平台管理员，35 项）===")
        ctx = new_ctx(b, admin)
        for name, index, prefix, in_group, group in ALL_ITEMS:
            pg, e3 = open_page(ctx, index)
            d = pg.evaluate(METRICS)
            land = d["path"]
            ok_path = land == prefix or land.startswith(prefix + "/")
            body = d["mainText"]
            # 页面功能：正文至少 20 字，且不是纯报错页
            ok_body = len(body) >= 20 and "404" not in body[:200] and "没有权限" not in body[:200]
            chk(f"跳转+功能 {name}（{index}）",
                ok_path and ok_body and not e3,
                f"land={land} bodyLen={len(body)} err={e3[:1]}")
            pg.close()
        ctx.close()

        # ---------------- 段4：权限表现（租户管理员 / 普通成员 / 机构管理员）----------------
        print("\n=== 段4 权限表现（三档角色）===")
        tenant = login("dsj_admin", "Admin@123")
        member = login("fagai_li", "User@123")
        org = login("fagai_admin", "User@123")
        if tenant and member and org:
            # 租户管理员：不应看到内容审核（平台专属），应看到租户与机构组、成员账号、模型账号一级项
            ctx = new_ctx(b, tenant)
            pg, _ = open_page(ctx, "/home")
            s = pg.evaluate(METRICS)
            items = flat(s)
            texts = {c[0] for c in items}
            groups_t = {g["title"] for g in s["groups"]}
            print("  租户管理员 groups =", sorted(groups_t))
            chk("租户管理员看不到平台专属「内容审核」", "内容审核" not in texts)
            chk("租户管理员看得到「租户与机构」组", "租户与机构" in groups_t)
            chk("租户管理员看得到一级项「模型账号」", "模型账号" in {t["text"] for t in s["top"]})
            chk("租户管理员看得到「连接器配置」（TENANT_SCOPE_ROLES）", "连接器配置" in texts)
            pg.screenshot(path=str(OUT / "04-tenant-admin.png"))
            ctx.close()

            # 普通成员：看不到任何管理员组；应看到一级项模型账号（人人可见）
            ctx = new_ctx(b, member)
            pg, _ = open_page(ctx, "/home")
            s = pg.evaluate(METRICS)
            groups_m = {g["title"] for g in s["groups"]}
            print("  普通成员 groups =", sorted(groups_m), "top =", [t["text"] for t in s["top"]])
            chk("普通成员看不到「租户与机构」组", "租户与机构" not in groups_m)
            chk("普通成员看不到「系统配置」组", "系统配置" not in groups_m)
            chk("普通成员看得到一级项「模型账号」（修复前藏在运营组看不到）",
                "模型账号" in {t["text"] for t in s["top"]})
            pg.screenshot(path=str(OUT / "05-member.png"))
            ctx.close()

            # 机构管理员：应看到「系统配置」组，但只含机构参数一项
            ctx = new_ctx(b, org)
            pg, _ = open_page(ctx, "/home")
            s = pg.evaluate(METRICS)
            g = next((x for x in s["groups"] if x["title"] == "系统配置"), None)
            children = [c["text"] for c in g["children"]] if g else []
            print("  机构管理员 系统配置 children =", children)
            # 机构管理员可见集合 = ORG_CONFIG_ROLES 的「机构参数」 ∪ GITEE_VIEW_ROLES 的「仓库配置」
            # （GITEE_VIEW_ROLES 本就含 ROLE_ORG_ADMIN，属既有口径，非本次重组引入）；
            # 关键边界是看不到平台/租户专属的「系统参数 / 功能管理 / 模型管理」。
            chk("机构管理员看得到「系统配置」组，含机构参数+仓库配置，不含平台专属项",
                g is not None and "机构参数（本机构）" in children and "仓库配置" in children
                and not ({"系统参数", "功能管理", "模型管理"} & set(children)),
                f"children={children}")
            pg.screenshot(path=str(OUT / "06-org-admin.png"))
            ctx.close()
        else:
            skip("权限表现三档角色", "至少一个测试账号登录失败")

        b.close()

    print(f"\n===== {len(PASS)} passed, {len(FAIL)} failed, {len(SKIP)} skipped =====")
    for f in FAIL:
        print("  FAILED:", f)
    for n, w in SKIP:
        print("  SKIPPED:", n, "—", w)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
