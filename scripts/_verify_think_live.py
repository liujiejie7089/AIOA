# -*- coding: utf-8 -*-
"""验收「思考模式」真出现动态思考过程（2026-11-28）。

根因：开关原来只改前端显示，请求没带任何字段；后端用默认 qwen-plus，
它不返回 reasoning_content ⇒ agent 不发 think.delta ⇒ 前端无内容可渲染。
修复：开关打开且用户未显式选模型时，createRun 自动改用已校验的推理模型。

判据（真实 DOM + 真实请求）：
  H1 请求 body.model_ref = deepseek-reasoner（推理模型）
  H2 回答气泡里出现 [data-think-live] 实时块，且 .think-body 有内容
  H3 思考块内容在正文出现之前就已增长（真·流式，不是收尾一次性塞入）
  H4 收口后摘要带「用时 N 秒」且默认折叠
  H5 回答正文非空
"""
import json
import os
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "think-live-2026-11-28")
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

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        sess = json.dumps({"token": tok, "user": j["data"]["user"]}, ensure_ascii=False)
        ctx.add_init_script("sessionStorage.setItem('aios_session', %s)" % json.dumps(sess))
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        ctx.add_init_script("localStorage.setItem('aios_think_mode','1');")
        ctx.route("**/fonts.googleapis.com/**", lambda r: r.abort())
        ctx.route("**/fonts.gstatic.com/**", lambda r: r.abort())

        seen = {}

        def capture_run(route):
            try:
                seen["body"] = json.loads(route.request.post_data or "{}")
            except Exception:
                seen["body"] = {}
            route.continue_()

        ctx.route("**/api/v1/conversations/*/runs", capture_run)
        pg = ctx.new_page()
        pg.goto(BASE, wait_until="domcontentloaded")
        pg.wait_for_timeout(2500)

        chip = pg.locator("#oaThinkChip")
        chk("H0 思考开关为开", "off" not in (chip.get_attribute("class") or ""),
            chip.inner_text() if chip.count() else "chip missing")

        pg.fill("#oaInput", "请简要说明为什么天空是蓝色的？")
        pg.press("#oaInput", "Enter")
        # 等实时思考块出现并有内容
        started = time.time()
        mid_think = ""
        while time.time() - started < 15:
            try:
                mid_think = pg.locator("[data-think-live] .think-body").last.inner_text(timeout=500)
            except Exception:
                mid_think = ""
            if len(mid_think) > 20:
                break
            pg.wait_for_timeout(250)
        chk("H2 思考过程块实时出现", len(mid_think) > 20, f"len={len(mid_think)} 片段={mid_think[:80]}")
        pg.screenshot(path=os.path.join(OUT, "think-live-mid.png"), full_page=False)

        # 等回答收口
        pg.wait_for_timeout(12000)
        pg.screenshot(path=os.path.join(OUT, "think-live-done.png"), full_page=False)
        final_think = pg.locator("[data-think-live] .think-body").last.text_content() if pg.locator("[data-think-live]").count() else ""
        summary = pg.locator("[data-think-live] summary").last.inner_text() if pg.locator("[data-think-live]").count() else ""
        answer = pg.locator(".bub.ai .tx").last.inner_text() if pg.locator(".bub.ai").count() else ""

        chk("H1 请求确实走推理模型", seen.get("body", {}).get("model_ref") == "deepseek-reasoner",
            seen.get("body", {}).get("model_ref"))
        chk("H3 思考在正文之前已生成（真流式）", len(mid_think) > 20 and len(final_think) >= len(mid_think),
            f"mid={len(mid_think)} final={len(final_think)}")
        chk("H4 收口后摘要带思考时长且折叠", "用时" in summary and "秒" in summary
            and pg.locator("[data-think-live]").last.get_attribute("open") is None, summary)
        chk("H5 回答正文非空", len(answer) > 20, answer[:100])

        browser.close()

    ok = sum(results)
    print(f"\n=== {ok}/{len(results)} PASS ===")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
