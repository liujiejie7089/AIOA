# -*- coding: utf-8 -*-
"""生成失败时仍保留「回答前分析思路」真机验收（2026-11-27）。

用户截图实证：模型断流 47s 后界面只剩一行红字，看不到任何分析过程。
本脚本用真实 H5 + 真实建 run，拦截事件流注入一条 error 帧，验证：
  T1 失败后思路块仍在，并切换为「分析已完成，但本次生成中断」
  T2 思路三角度仍在，错误原因以独立行展示，不覆盖思路
  T3 经典 / OA 两形态同口径

产物：docs/screenshots/think-on-error-2026-11-27/
"""
import json
import os
import re
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "think-on-error-2026-11-27")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
QUESTION = "四川非遗的省级非遗项目有多少个？"
SSE = (
    'event: run.started\ndata: {"model":"qwen-plus","gateway_key":"dashscope"}\n\n'
    'event: error\ndata: {"code":"MODEL_STREAM_ERROR","message":"生成过程中断，内容可能不完整",'
    '"suggestion":"重试一次","errorId":"run_verify_error"}\n\n'
)

results = []


def chk(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + str(detail)[:200]) if detail else ""))


def main():
    os.makedirs(OUT, exist_ok=True)
    s = httpx.Client(timeout=30, trust_env=False)
    login = s.post(API + "/auth/login", json={"username": "zhangsan", "password": "User@123"}).json()["data"]
    session = json.dumps({"token": login["accessToken"], "user": login.get("user") or {}}, ensure_ascii=False)

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        for mode, prefix, think_sel in [("oa", "OA", "#oaDockList .think.failed"),
                                        ("classic", "CLASSIC", "#msgs .think.failed")]:
            ctx = b.new_context(viewport={"width": 480, "height": 960}, device_scale_factor=2)
            ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(session))
            ctx.add_init_script("localStorage.setItem('aios_mode', %s);" % json.dumps(mode))
            pg = ctx.new_page()
            # 本机不通 Google Fonts：不拦掉的话截图会卡在 "waiting for fonts to load"
            # 直到 30s 超时（与被测功能无关的外部依赖）。
            pg.route("**/fonts.googleapis.com/**", lambda route: route.abort())
            pg.route("**/fonts.gstatic.com/**", lambda route: route.abort())
            pg.route(re.compile(r".*/api/v1/runs/[^/]+/events"),
                     lambda route: route.fulfill(status=200, content_type="text/event-stream", body=SSE))
            pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
            pg.wait_for_timeout(1500)
            if mode == "classic":
                pg.locator('.tab[data-page="page-chat"]').click()
            inp = "#oaInput" if mode == "oa" else "#chatInput"
            pg.wait_for_selector(inp, state="visible", timeout=10_000)
            pg.fill(inp, QUESTION)
            pg.press(inp, "Enter")

            pg.wait_for_selector(think_sel, timeout=30_000, state="attached")
            pg.wait_for_timeout(400)
            txt = pg.locator(think_sel).last.inner_text()
            chk(prefix + "-T1 失败后思路块仍在并标明中断",
                "分析已完成，但本次生成中断" in txt, txt[:150])
            chk(prefix + "-T2 思路三角度未被错误覆盖",
                all(k in txt for k in ("理解角度", "关注信息", "执行路径")), txt[:180])
            chk(prefix + "-T2b 错误原因单独展示", "生成失败：生成过程中断" in txt, txt[:180])
            pg.screenshot(path=os.path.join(OUT, mode + "-failed-think.png"),
                          full_page=True, timeout=15_000)
            pg.close(); ctx.close()
        b.close()

    print("\n== %d/%d PASS ==" % (sum(results), len(results)))
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
