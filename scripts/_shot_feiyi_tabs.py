# -*- coding: utf-8 -*-
"""非遗租户五个 tab 页截图 + 青绿残留扫描（2026-12-09）。

改版后令牌统一挂在 `.feiyi-tenant .oa` 上，子页面理应自动跟随。
但首页/抽屉/办公协同之外的三页（知识库 / 部门 / 我的）一直没截图核对过。

判据：
  T1 五个 tab 都能切过去且内容非空
  T2 页面里不再出现原青绿系颜色（#2f6fed / #12b39a / #0b7d6c 等）
  T3 无 JS 错误

用法：AIOS_TEST_TOKEN=<scfy JWT> agent/.venv/Scripts/python.exe scripts/_shot_feiyi_tabs.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("AIOS_H5_BASE", "http://127.0.0.1:5181")
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
OUT = ROOT / "docs" / "screenshots" / "feiyi-tabs-2026-12-09"
TOKEN = os.environ.get("AIOS_TEST_TOKEN")
if not TOKEN:
    print("缺少 AIOS_TEST_TOKEN", file=sys.stderr)
    sys.exit(2)

ME = {"id": 42, "username": "scfy_admin", "nickname": "非遗管理员",
      "roles": ["ROLE_TENANT_ADMIN", "ROLE_MEMBER"],
      "tenantId": 5, "tenantName": "四川非遗", "accessLevel": "ADMIN"}

# 原青绿系（改版前主题色），命中即说明某处令牌没跟随
TEAL = ["rgb(47, 111, 237)", "rgb(18, 179, 154)", "rgb(11, 125, 108)",
        "rgb(13, 148, 128)", "rgb(10, 109, 94)", "rgb(234, 241, 255)"]

# tab 的 data-view 只有 home/collab/kb/org/me，没有 tasks（「任务」对应的就是 collab）
TABS = [("home", "首页"), ("collab", "任务"), ("kb", "知识库"), ("org", "部门"), ("me", "我的")]

rows: list[tuple[str, bool, str]] = []


def chk(name: str, cond: bool, detail: str = "") -> None:
    rows.append((name, bool(cond), detail))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + detail[:160]) if detail else ""))


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=str(EDGE), headless=True,
                              args=["--no-proxy-server"])
        ctx = b.new_context(viewport={"width": 430, "height": 932},
                            device_scale_factor=2, is_mobile=True, has_touch=True)
        pg = ctx.new_page()
        errs: list[str] = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
        pg.route("**/fonts.gstatic.com/**", lambda r: r.abort())
        # ★ 2026-12-09：必须 mock /auth/me。页面 init() 会用它**真实的**返回覆盖
        #   sessionStorage 里注入的 user —— 不 mock 的话 tenantId 变回真实值（不是 5），
        #   `.feiyi-tenant` 门控不触发，5 个 tab 全爆青绿残留（实测 6/11，看着像主题坏了，
        #   其实只是脚本没把身份钉住）。_verify_feiyi_ui_revamp.py 一直是这么做的。
        pg.route("**/v1/auth/me", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"code": 0, "data": ME}, ensure_ascii=False)))
        pg.goto(BASE + "/", wait_until="domcontentloaded")
        pg.evaluate("""([t,u]) => {
            sessionStorage.setItem('aios_session', JSON.stringify({token:t, user:u}));
            localStorage.setItem('aios_think_mode','0');
        }""", [TOKEN, ME])
        pg.reload(wait_until="domcontentloaded")
        pg.wait_for_timeout(3400)
        pg.evaluate("() => { if (typeof oaSetMode === 'function') oaSetMode('oa'); }")
        pg.wait_for_timeout(4200)

        for key, label in TABS:
            pg.evaluate("""(k) => {
                const t = document.querySelector('#oaTabs .tab[data-view="' + k + '"]');
                if (t) t.click();
            }""", key)
            pg.wait_for_timeout(1100)
            info = pg.evaluate("""(k) => {
                const v = document.getElementById('v-' + k);
                const rect = v ? v.getBoundingClientRect() : null;
                /* 扫描可见元素里是否有青绿系颜色 */
                const hits = [];
                const teal = ['rgb(47, 111, 237)','rgb(18, 179, 154)','rgb(11, 125, 108)',
                              'rgb(13, 148, 128)','rgb(10, 109, 94)','rgb(234, 241, 255)'];
                document.querySelectorAll('.oa *').forEach(el => {
                    const cs = getComputedStyle(el);
                    if (cs.display === 'none' || !el.getClientRects().length) return;
                    [cs.backgroundColor, cs.color, cs.borderTopColor,
                     cs.backgroundImage].forEach(val => {
                        if (!val) return;
                        for (const t of teal) if (val.includes(t)) {
                            hits.push((el.className || el.tagName) + ':' + val.slice(0, 40));
                        }
                    });
                });
                return {visible: !!rect && rect.width > 0 && rect.height > 0,
                        textLen: v ? (v.innerText || '').trim().length : 0,
                        teal: hits.slice(0, 6), tealCount: hits.length};
            }""", key)
            pg.screenshot(path=str(OUT / f"{key}.png"))
            chk(f"{label} 页可见且有内容", info["visible"] and info["textLen"] > 10,
                f"len={info['textLen']}")
            chk(f"{label} 页无青绿残留", info["tealCount"] == 0,
                f"count={info['tealCount']} {info['teal']}")

        chk("无页面 JS 错误", len(errs) == 0, str(errs[:2]))
        b.close()

    passed = sum(1 for _, ok, _ in rows if ok)
    print(f"\n== {passed}/{len(rows)} PASS ==  截图：{OUT}")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
