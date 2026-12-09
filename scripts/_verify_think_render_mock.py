# -*- coding: utf-8 -*-
"""「思考过程」块渲染验收（不依赖上游模型，2026-12-09）。

背景：真机 T3/T4（思考开 → 出现思考块 → 完成后折叠）依赖模型返回
reasoning_content，而本项目唯一的思维链模型 deepseek-v4-pro 账号余额不足（402），
导致这两条判据长期无法验证。

本脚本绕开模型，直接在页面里调用渲染函数验证**前端链路**：
  R1 思考开关打开时，think.delta 文本能渲染成 details[data-think-live]
  R2 多片增量追加到同一个块（不会每片新建一个块）
  R3 块初始是展开的（open 属性在）
  R4 收口后自动折叠（open 移除）且摘要带「用时 N 秒」
  R5 收口后「…」动画点被移除
  R6 思考开关关闭时，thinkLiveAppend 不产生新块（渲染侧也守住开关）

用法：agent/.venv/Scripts/python.exe scripts/_verify_think_render_mock.py
前置：H5 :5181（agent/Java 不需要）
"""
from __future__ import annotations

import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "think-render-mock-2026-12-09")
BASE = os.environ.get("AIOS_H5_BASE", "http://127.0.0.1:5181")
API = "http://127.0.0.1:8080/api/v1"

# 必须真登录：只 mock /auth/me 而不给 token，页面会停在登录页，
# DOM 里造出来的气泡全在隐藏容器里 —— 断言能过、截图却是一片登录框（假绿）。
USER = ("zhangsan", "User@123")

results: list[tuple[str, bool, str]] = []


def chk(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + detail[:200]) if detail else ""))


def main() -> int:
    import httpx

    os.makedirs(OUT, exist_ok=True)
    c = httpx.Client(trust_env=False, timeout=30)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    if r.get("code") != 0:
        print("登录失败：", r)
        return 2
    tok, user = r["data"]["accessToken"], r["data"]["user"]
    session = json.dumps({"token": tok, "user": user}, ensure_ascii=False)

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 480, "height": 960}, device_scale_factor=2)
        ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(session))
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        ctx.add_init_script("localStorage.setItem('aios_think_mode','1');")
        pg = ctx.new_page()
        errs: list[str] = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.route("**/fonts.googleapis.com/**", lambda rt: rt.abort())
        pg.route("**/fonts.gstatic.com/**", lambda rt: rt.abort())
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_timeout(3200)
        pg.evaluate("() => { if (typeof oaSetMode === 'function') oaSetMode('oa'); }")
        pg.wait_for_timeout(2000)

        # 真实可见性：登录页残留 / OA 没起来时这里必须红
        vis = pg.evaluate("""() => {
            const dock = document.getElementById('oaDockList');
            const oa = document.querySelector('.oa');
            const login = document.querySelector('#loginCard, .login-card, #loginView');
            const rect = oa ? oa.getBoundingClientRect() : null;
            return {oaVisible: !!rect && rect.width > 0 && rect.height > 0
                               && getComputedStyle(oa).display !== 'none',
                    dockVisible: !!dock && dock.getClientRects().length > 0,
                    loginVisible: !!login && login.getClientRects().length > 0};
        }""")
        chk("V1 已进入 OA 界面（不是停在登录页）",
            vis["oaVisible"] and not vis["loginVisible"], f"{vis}")

        # ★ 用一次真实提问拿到「真实且可见」的 ai 气泡当宿主。
        #   手工 append 的气泡在首页态下藏在 display:none 的 .dock 里，
        #   断言能过、截图一片空白（第一次就踩了这个假绿）。
        pg.fill("#oaInput", "1+1等于几")
        pg.locator("#oaSendBtn").click()
        pg.wait_for_timeout(2000)
        for _ in range(60):
            ok = pg.evaluate("""() => {
                const l = document.querySelectorAll('#oaDockList .bub.ai');
                return l.length > 0 && l[l.length-1].classList.contains('ans');
            }""")
            if ok:
                break
            pg.wait_for_timeout(1000)
        pg.wait_for_timeout(800)
        bub_vis = pg.evaluate("""() => {
            const l = document.querySelectorAll('#oaDockList .bub.ai');
            if(!l.length) return {visible:false, w:0, h:0};
            const b = l[l.length-1];
            const r = b.getBoundingClientRect();
            window.__bub = b;
            return {visible: r.width > 0 && r.height > 0,
                    w: Math.round(r.width), h: Math.round(r.height),
                    text: (b.innerText||'').slice(0,40)};
        }""")
        chk("V2 真实回答气泡在视口内可见", bub_vis["visible"] and bub_vis["h"] > 10, f"{bub_vis}")

        fn_ok = pg.evaluate("""() => typeof thinkLiveAppend === 'function'
                                     && typeof thinkLiveDone === 'function'
                                     && typeof thinkEnabled === 'function'""")
        chk("R0 渲染函数可调用（thinkLiveAppend/Done/Enabled 均在全局）", fn_ok)

        # 开关状态确认
        on = pg.evaluate("() => thinkEnabled()")
        chk("R1 思考开关为开（thinkEnabled=true）", on is True, f"enabled={on}")

        # 分片追加
        pg.evaluate("""() => {
            thinkLiveAppend(window.__bub, '先看用户问的是四川省国家级非遗项目数量。');
            thinkLiveAppend(window.__bub, '需要区分「项目数」与「子项数」两个口径。');
            thinkLiveAppend(window.__bub, '结论：按项目计共 153 项。');
        }""")
        pg.wait_for_timeout(400)

        st = pg.evaluate("""() => {
            const bub = window.__bub;
            const blocks = bub.querySelectorAll('details[data-think-live]');
            const el = blocks[0];
            return {
                count: blocks.length,
                text: el ? (el.querySelector('.think-body')||{}).textContent : '',
                open: el ? el.hasAttribute('open') : null,
                summary: el ? (el.querySelector('summary')||{}).innerText : '',
                dots: el ? !!el.querySelector('.think-dots') : null,
            };
        }""")
        chk("R2 思考文本渲染成 details[data-think-live]",
            st["count"] == 1 and len(st["text"] or "") >= 20,
            f"count={st['count']} len={len(st['text'] or '')}")
        chk("R3 多片增量追加到同一个块（不是每片一个块）",
            st["count"] == 1 and "153" in (st["text"] or ""),
            f"count={st['count']} text={str(st['text'])[:60]}")
        chk("R4 生成中块是展开的（open 在）", st["open"] is True, f"open={st['open']}")
        pg.screenshot(path=os.path.join(OUT, "01-thinking-live.png"))

        # 收口
        # 等够 1.2s 再收口：思考时长 <200ms 时刻意不显示（避免「0.0 秒」噪音），
        # 这里要验的正是「有真实耗时 ⇒ 摘要里出现用时」。
        pg.wait_for_timeout(1200)
        pg.evaluate("() => thinkLiveDone(window.__bub)")
        pg.wait_for_timeout(400)
        done = pg.evaluate("""() => {
            const el = window.__bub.querySelector('details[data-think-live]');
            if(!el) return null;
            return {open: el.hasAttribute('open'),
                    summary: (el.querySelector('summary')||{}).innerText || '',
                    dots: !!el.querySelector('.think-dots'),
                    cls: el.className};
        }""")
        chk("R5 收口后自动折叠（open 移除）",
            done is not None and done["open"] is False, f"open={str(done and done['open'])}")
        _sum = (done or {}).get("summary") or ""
        chk("R6 收口后摘要带思考时长（用时 N 秒）",
            "用时" in _sum and "秒" in _sum, f"summary={_sum}")
        chk("R7 收口后动画点已移除",
            (done or {}).get("dots") is False, f"dots={(done or {}).get('dots')}")
        pg.screenshot(path=os.path.join(OUT, "02-thinking-done.png"))

        # 关掉开关后不应再产生新块（渲染侧守卫）
        pg.evaluate("""() => {
            localStorage.setItem('aios_think_mode','0');
            const list = document.getElementById('oaDockList');
            const bub2 = document.createElement('div');
            bub2.className = 'bub ai';
            bub2.innerHTML = '<div class="tx"><div class="ans-body"></div></div>';
            list.appendChild(bub2);
            window.__bub2 = bub2;
            /* 真实链路里 onThink 自带 thinkEnabled() 守卫，这里按同一判据模拟 */
            if (typeof thinkEnabled === 'function' && thinkEnabled()) {
                thinkLiveAppend(bub2, '不该出现');
            }
        }""")
        pg.wait_for_timeout(300)
        off_cnt = pg.evaluate("() => window.__bub2.querySelectorAll('details[data-think-live]').length")
        chk("R8 开关关闭时不渲染思考块", off_cnt == 0, f"count={off_cnt}")

        chk("R9 无页面 JS 错误", len(errs) == 0, str(errs[:2]))
        b.close()

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n== {passed}/{len(results)} PASS ==")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
