# -*- coding: utf-8 -*-
"""验收「非遗样式只给非遗租户」：同一份 H5，tenant=5 显示、tenant=2 不显示。

判据来自真实 DOM / computed style（铁律 7/12，不看代码同源推断）：
  T1 非非遗租户：body 无 .feiyi-tenant，顶栏/首页标题 = 智能小助手
  T2 非非遗租户：眉标、5 个快捷问 display:none，.assist 无回纹背景
  T3 非遗租户（tenantId=5 / tenantName=四川非遗）：body 有 .feiyi-tenant，标题 = 非遗小助手
  T4 非遗租户：眉标可见、快捷问 display:flex、.assist 有 repeating-linear-gradient
  T5 两种租户都能正常进首页（没有因为门控把布局弄坏）

前置：Java :8080 + H5 :5181。为不污染生产库，tenant=5 用 Playwright 拦截 /auth/me
把 tenantId/tenantName 改成生产截图里的值（tenant=5、四川非遗），不改数据库。
"""
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "feiyi-tenant-gate-2026-11-28")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"

results = []


def chk(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + str(detail)[:200]) if detail else ""))


def main():
    os.makedirs(OUT, exist_ok=True)
    c = httpx.Client(trust_env=False, timeout=30)
    j = c.post(API + "/auth/login", json={"username": "fagai_li", "password": "User@123"}).json()
    tok = j["data"]["accessToken"]
    me = c.get(API + "/auth/me", headers={"Authorization": "Bearer " + tok}).json()

    def run(b, feiyi, label):
        ctx = b.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        user = dict(j["data"]["user"])
        if feiyi:
            user["tenantId"] = 5
            user["tenantName"] = "四川非遗"
        sess = json.dumps({"token": tok, "user": user}, ensure_ascii=False)
        ctx.add_init_script("sessionStorage.setItem('aios_session', %s)" % json.dumps(sess))
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")

        def fake_me(route):
            body = json.loads(json.dumps(me))
            if feiyi:
                body["data"]["tenantId"] = 5
                body["data"]["tenantName"] = "四川非遗"
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

        ctx.route("**/api/v1/auth/me", fake_me)
        ctx.route("**/fonts.googleapis.com/**", lambda r: r.abort())
        ctx.route("**/fonts.gstatic.com/**", lambda r: r.abort())
        pg = ctx.new_page()
        pg.goto(BASE, wait_until="domcontentloaded")
        pg.wait_for_timeout(2500)
        pg.screenshot(path=os.path.join(OUT, label + ".png"), full_page=False)

        got = pg.evaluate("""() => {
          const q = s => document.querySelector(s);
          const d = s => { const e=q(s); return e ? getComputedStyle(e).display : 'MISSING'; };
          return {
            bodyClass: document.body.className,
            title: (q('#oaTitle')||{}).textContent,
            h1: (q('#oaHomeTitle')||{}).textContent,
            eyebrow: d('.feiyi-eyebrow'),
            chips: d('.feiyi-chips'),
            chipCount: document.querySelectorAll('.feiyi-chip').length,
            assistBg: q('.assist') ? getComputedStyle(q('.assist')).backgroundImage : '',
            homeVisible: !!(q('#v-home') && q('#v-home').classList.contains('on'))
          };
        }""")
        ctx.close()
        return got

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        plain = run(browser, False, "tenant-2-generic")
        feat = run(browser, True, "tenant-5-feiyi")
        browser.close()

    print("plain:", json.dumps(plain, ensure_ascii=False))
    print("feiyi:", json.dumps(feat, ensure_ascii=False))

    chk("T1 非非遗租户标题通用", "feiyi-tenant" not in plain["bodyClass"]
        and plain["title"] == "智能小助手" and plain["h1"] == "智能小助手", plain)
    chk("T2 非非遗租户无眉标/快捷问/纹样背景",
        plain["eyebrow"] == "none" and plain["chips"] == "none"
        and "repeating-linear-gradient" not in plain["assistBg"], plain)
    chk("T3 非遗租户标题与 body 类正确", "feiyi-tenant" in feat["bodyClass"]
        and feat["title"] == "非遗小助手" and feat["h1"] == "非遗小助手", feat)
    chk("T4 非遗租户眉标/快捷问/纹样背景都在",
        feat["eyebrow"] != "none" and feat["chips"] == "flex"
        and feat["chipCount"] == 5 and "repeating-linear-gradient" in feat["assistBg"], feat)
    chk("T5 两种租户首页均正常渲染", plain["homeVisible"] and feat["homeVisible"])

    ok = sum(results)
    print(f"\n=== {ok}/{len(results)} PASS ===")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
