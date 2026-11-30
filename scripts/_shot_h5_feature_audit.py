#!/usr/bin/env python3
"""H5 用户端功能点截图（真实 5181 服务 + 真实 8000 agent）。

登录后默认是 **OA 协同工作台**（新版），故先遍历 OA 的 5 个 Tab 与全部子视图
（模型/数字员工/专家/定时/插件技能连接器/最近/账单/日志/授权/反馈）、目录抽屉、
「+」更多面板，再做一轮真实问答；随后切到经典形态遍历 tabbar 五个页与二级页。

用法：agent/.venv/Scripts/python.exe scripts/_shot_h5_feature_audit.py [账号] [密码]
产物：docs/screenshots/full-feature-audit-2026-11-30/h5/
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:5181"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

USER = sys.argv[1] if len(sys.argv) > 1 else "dsj_admin"
PASS = sys.argv[2] if len(sys.argv) > 2 else "Admin@123"
TAG = sys.argv[3] if len(sys.argv) > 3 else ""
OUT = ROOT / "docs" / "screenshots" / "full-feature-audit-2026-11-30" / ("h5" + TAG)
OUT.mkdir(parents=True, exist_ok=True)

rows: list[dict] = []


def shot(page, no: str, name: str, note: str = "") -> None:
    f = OUT / f"{no}-{name}.png"
    try:
        page.screenshot(path=str(f))
        rows.append({"no": no, "name": name, "note": note,
                     "shot": str(f.relative_to(ROOT)).replace("\\", "/")})
        print(f"✓ {no} {name} {note}")
    except Exception as exc:  # noqa: BLE001
        rows.append({"no": no, "name": name, "note": note, "error": str(exc)[:160]})
        print(f"✗ {no} {name} {str(exc)[:120]}")


def step(page, fn, label: str) -> None:
    try:
        fn()
        page.wait_for_timeout(900)
    except Exception as exc:  # noqa: BLE001
        print(f"  · 跳过 {label}: {str(exc)[:110]}")


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(EDGE), headless=True,
                                    args=["--no-proxy-server"])
        ctx = browser.new_context(viewport={"width": 430, "height": 932},
                                  device_scale_factor=2, is_mobile=True, has_touch=True)
        page = ctx.new_page()
        bad: list[str] = []
        errs: list[str] = []
        page.on("response", lambda r: bad.append(f"{r.status} {r.request.method} {r.url[:120]}")
                if r.status >= 400 and "/api/" in r.url else None)
        page.on("console", lambda m: errs.append(m.text[:180]) if m.type == "error" else None)

        page.goto(BASE + "/", wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        shot(page, "01", "login", "登录页")

        page.fill("#lgUser", USER)
        page.fill("#lgPass", PASS)
        page.click("#lgBtn")
        page.wait_for_timeout(4000)
        if not page.evaluate("() => document.body.classList.contains('auth')"):
            msg = page.locator("#lgErr").inner_text()
            print(f"✗ 登录失败：{msg}")
            shot(page, "01b", "login-failed", msg)
            browser.close()
            return 2
        print(f"✓ 登录成功 {USER}")
        mode = page.evaluate("() => (window.S && S.mode) || document.body.className")
        print("  当前形态:", mode)
        # 登录前的 401 是「未登录时页面抢先拉数据」的预期噪音，不计入本轮业务报错
        bad.clear()
        errs.clear()

        # ---------- A. OA 协同工作台（默认形态） ----------
        page.evaluate("oaSetMode('oa')")
        page.wait_for_timeout(2000)
        shot(page, "02", "oa-home", "OA 首页（数字人 + 四象限指标 + 非遗快捷问）")

        for no, view, name, note in [
            ("03", "collab", "oa-collab", "任务（任务/项目/审批/日程）"),
            ("04", "kb", "oa-kb", "知识库"),
            ("05", "org", "oa-org", "部门"),
            ("06", "me", "oa-me", "我的"),
            ("07", "model", "oa-model", "模型账号"),
            ("08", "workers", "oa-workers", "数字员工"),
            ("09", "experts", "oa-experts", "专家服务"),
            ("10", "timers", "oa-timers", "定时任务"),
            ("11", "skills", "oa-skills", "插件-技能-连接器"),
            ("12", "recent", "oa-recent", "最近会话"),
            ("13", "bill", "oa-bill", "账单与用量"),
            ("14", "log", "oa-log", "运行日志"),
            ("15", "perm", "oa-perm", "授权管理"),
            ("16", "feedback", "oa-feedback", "意见反馈"),
        ]:
            page.evaluate(f"oaGo('{view}')")
            page.wait_for_timeout(1100)
            shot(page, no, name, note)

        page.evaluate("oaGo('home')")
        page.wait_for_timeout(600)
        step(page, lambda: page.click("#oaLeft"), "左侧目录抽屉")
        shot(page, "17", "oa-drawer", "左侧目录抽屉")

        page.evaluate("() => { const o = document.getElementById('oaOverlay'); o && o.click(); }")
        page.wait_for_timeout(700)

        step(page, lambda: page.evaluate(
            "() => document.getElementById('oaAttachBtn').click()"), "更多面板")
        shot(page, "18", "oa-more-panel", "「+」更多：上传文档 / 连接器开关")
        # 收起「+」面板，否则它会盖住接下来的对话区
        page.evaluate("() => document.getElementById('oaAttachBtn').click()")
        page.wait_for_timeout(700)

        # 一轮真实问答（OA 形态，走 agent SSE）：以「对话坞文本长度连续三次不变」判定收口
        page.evaluate("oaGo('home')")
        page.wait_for_timeout(800)
        page.evaluate("""() => {
            const t = document.getElementById('oaInput');
            t.value = '用一句话说明你能替我做什么';
            t.dispatchEvent(new Event('input', { bubbles: true }));
            oaSend();
        }""")
        last, stable = -1, 0
        for _ in range(60):
            page.wait_for_timeout(1500)
            n = page.evaluate("() => (document.getElementById('oaDockList').innerText || '').length")
            stable = stable + 1 if n == last else 0
            last = n
            if n > 160 and stable >= 3:
                break
        page.wait_for_timeout(1200)
        shot(page, "19", "oa-answer", "OA 形态真实问答（含思考/来源）")

        # ---------- B. 经典形态 ----------
        page.evaluate("oaSetMode('classic')")
        page.wait_for_timeout(1500)
        shot(page, "20", "classic-home", "经典工作台首页")

        for no, pid, name, note in [
            ("21", "page-todo", "classic-todo", "待办中心"),
            ("22", "page-chat", "classic-chat", "对话页"),
            ("23", "page-agent", "classic-agent", "数字员工 / 专家服务"),
            ("24", "page-me", "classic-me", "我的"),
            ("25", "page-bill", "classic-bill", "账单"),
            ("26", "page-buy", "classic-buy", "购买额度"),
            ("27", "page-log", "classic-log", "运行日志"),
            ("28", "page-result", "classic-result", "成果"),
            ("29", "page-perm", "classic-perm", "授权"),
            ("30", "page-feedback", "classic-feedback", "反馈"),
        ]:
            page.evaluate(f"go('{pid}'); setTitle('{pid}')")
            page.wait_for_timeout(1100)
            shot(page, no, name, note)

        # 经典对话页：思考模式 + 会话记录抽屉
        page.evaluate("go('page-chat'); setTitle('page-chat')")
        page.wait_for_timeout(700)
        step(page, lambda: page.click("#thinkChip"), "思考模式")
        shot(page, "31", "classic-think-on", "经典对话：思考模式已开")
        step(page, lambda: page.click("#historyBtn"), "会话记录")
        shot(page, "32", "classic-history", "经典对话：会话记录抽屉")

        browser.close()

    (OUT / "report-h5.json").write_text(
        json.dumps({"user": USER, "generatedAt": time.strftime("%F %T"), "rows": rows,
                    "api4xx5xx": list(dict.fromkeys(bad))[:20],
                    "console": list(dict.fromkeys(errs))[:20]}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    print(f"\n=== H5 汇总：{len(rows)} 张截图 ===")
    print("4xx/5xx:", list(dict.fromkeys(bad))[:10])
    print("console:", list(dict.fromkeys(errs))[:10])
    return 0


if __name__ == "__main__":
    sys.exit(main())
