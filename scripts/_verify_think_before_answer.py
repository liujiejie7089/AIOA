# -*- coding: utf-8 -*-
"""「回答前先显示分析思路」真机验收：两形态（经典/OA）各验一遍。

★★ 2026-12-09 标注：**本脚本已退役，不要拿它当回归门槛**。
   「回答思路」块在 2026-12-06 按用户口径删除（见 user-client/index.html 里
   `thinkSetModel / thinkToWait / thinkToError 三个函数一并退役` 的注释），
   本脚本的 T2 依赖的 `window.thinkSetModel` 因此不存在 —— 跑起来必然
   `FAIL OA-HOOK 思路块模型留痕可挂载`，那是**功能已下线**，不是回归。
   思考通道现在由 `_verify_think_render_mock.py`（渲染+时长）、
   `_verify_think_dsml_clean.py`（DSML/接口话术）与
   `agent/tests/test_think_channel_sanitize.py`（清洗口径）守。

判据（全部来自真实 DOM / 页面内函数实调，不放宽、不读后端接口编造）：
  T1 提问后、正文到达前：.think 可见，含「理解角度/关注信息/执行路径」
  T2 run.started 到达时：页面确实把真实模型名写进思路块的目标节点
     （首段正文可能与 run.started 同帧到达并立刻移除思路块，故在页面内对
      thinkSetModel 做同步留痕；仍只记录函数实调 + 目标节点存在的情况）
  T3 正文到达后：.think 从该气泡移除，答案气泡有正文
  T4 思路块不泄漏到最终回答（正文里不含「理解角度：」）
产物：docs/screenshots/think-before-answer-2026-11-27/
"""
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "think-before-answer-2026-11-27")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
QUESTION = "四川非遗的省级非遗项目有多少个？"
TIMEOUT = 300_000

results = []


def offline_fonts(pg):
    """本机不通 fonts.googleapis.com；abort 外部字体避免截图等 document.fonts.ready 挂死。

    H5 单文件在 <head> 引了 Google Fonts，离线环境下 `Page.screenshot` 会卡在
    "waiting for fonts to load..." 直到 30s 超时（2026-11-27 实证）。验收只关心 DOM
    与事件链，字体是纯外观依赖，直接拦掉既让截图稳定，也让脚本不依赖外网。
    """
    def _abort(route):
        route.abort()
    pg.route("**/fonts.googleapis.com/**", _abort)
    pg.route("**/fonts.gstatic.com/**", _abort)


def chk(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + str(detail)[:180]) if detail else ""))


# 在页面内同步记录 thinkSetModel 的真实调用：必须目标节点存在且带真实 model 才留痕。
HOOK = """
() => {
  window.__thinkTrace = [];
  var orig = window.thinkSetModel;
  if (typeof orig !== 'function') return false;
  window.thinkSetModel = function (bubble, p) {
    var el = bubble && bubble.querySelector && bubble.querySelector('[data-think-model]');
    var r = orig.apply(this, arguments);
    if (el && p && p.model) window.__thinkTrace.push('模型 ' + p.model);
    return r;
  };
  return true;
}
"""


def check_form(pg, prefix, think_sel, ans_sel, shot_prefix):
    """两形态共用判据；选择器不同，验收口径完全相同。"""
    pg.wait_for_selector(think_sel, timeout=30_000, state="attached")
    think = pg.locator(think_sel).last
    txt = think.inner_text()
    chk(prefix + "-T1 思路块先显示且含三角度",
        all(k in txt for k in ("理解角度", "关注信息", "执行路径")), txt[:160])
    pg.screenshot(path=os.path.join(OUT, shot_prefix + "-think.png"), timeout=15_000)

    # 首段正文可能把思路块整块移除；实时 DOM 与页面内留痕都是真实渲染证据。
    got_model, model_seen = False, ""
    for _ in range(20):
        live = think.inner_text() if think.count() else ""
        if "模型 " in live:
            got_model, model_seen = True, live
            break
        trace = pg.evaluate("() => (window.__thinkTrace || []).join('\\n')")
        if "模型 " in trace:
            got_model, model_seen = True, "页面内留痕：" + trace
            break
        pg.wait_for_timeout(500)
    chk(prefix + "-T2 思路块曾显示真实模型名", got_model,
        model_seen[:180] or "未观察到模型名")

    pg.wait_for_selector(ans_sel, timeout=TIMEOUT)
    pg.wait_for_timeout(800)
    still = pg.locator(think_sel).count()
    ans = pg.locator(ans_sel).last.inner_text()
    chk(prefix + "-T3 正文到达后思路块消失", still == 0, "残留 .think=" + str(still))
    chk(prefix + "-T3b 正文非空", len(ans.strip()) > 10, ans[:120])
    chk(prefix + "-T4 正文不含思路模板文字", "理解角度：" not in ans, ans[:120])
    pg.screenshot(path=os.path.join(OUT, shot_prefix + "-answer.png"),
                  full_page=True, timeout=15_000)


def main():
    os.makedirs(OUT, exist_ok=True)
    s = httpx.Client(timeout=30, trust_env=False)
    # 必须用有额度的普通用户：admin 日常回归把今日免费额度耗尽后，POST runs 会返回
    # 403 QUOTA_EXCEEDED，脚本会一直等正文直到 TIMEOUT，看着像思路预览坏了（2026-11-27 实证）。
    login = s.post(API + "/auth/login", json={"username": "zhangsan", "password": "User@123"}).json()
    tok = login["data"]["accessToken"]
    me = login["data"].get("user", login["data"])
    session = json.dumps({"token": tok, "user": me}, ensure_ascii=False)

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)

        # ---------- OA 形态 ----------
        ctx = b.new_context(viewport={"width": 480, "height": 960}, device_scale_factor=2)
        ctx.add_init_script(f"localStorage.setItem('aios_session', {json.dumps(session)})")
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        pg = ctx.new_page()
        offline_fonts(pg)
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_timeout(1500)
        if "oa-mode" not in str(pg.evaluate("() => document.querySelector('.phone').className")):
            pg.reload(wait_until="domcontentloaded")
            pg.wait_for_timeout(1200)
        if not pg.evaluate(HOOK):
            chk("OA-HOOK 思路块模型留痕可挂载", False, "window.thinkSetModel 不存在")
            pg.close(); ctx.close(); b.close()
            sys.exit(1)
        pg.fill("#oaInput", QUESTION)
        pg.press("#oaInput", "Enter")
        print("[sent OA]", QUESTION)
        check_form(pg, "OA", "#oaDockList .think", "#oaDockList .bub.ai.ans", "oa")
        pg.close(); ctx.close()

        # ---------- 经典形态 ----------
        ctx2 = b.new_context(viewport={"width": 480, "height": 960}, device_scale_factor=2)
        ctx2.add_init_script(f"localStorage.setItem('aios_session', {json.dumps(session)})")
        ctx2.add_init_script("localStorage.setItem('aios_mode','classic');")
        pg2 = ctx2.new_page()
        offline_fonts(pg2)
        pg2.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg2.wait_for_timeout(1500)
        # 经典形态默认落在首页；必须切到会话页，输入框才在视口里。
        pg2.locator('.tab[data-page="page-chat"]').click()
        pg2.wait_for_selector("#chatInput", state="visible", timeout=10_000)
        if not pg2.evaluate(HOOK):
            chk("CLASSIC-HOOK 思路块模型留痕可挂载", False, "window.thinkSetModel 不存在")
            pg2.close(); ctx2.close(); b.close()
            sys.exit(1)
        pg2.fill("#chatInput", QUESTION)
        pg2.press("#chatInput", "Enter")
        print("[sent CLASSIC]", QUESTION)
        check_form(pg2, "CLASSIC", "#msgs .think", "#msgs .bubble.ans", "classic")
        pg2.close(); ctx2.close()

        b.close()

    print("\n== %d/%d PASS ==" % (sum(results), len(results)))
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
