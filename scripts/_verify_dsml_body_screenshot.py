# -*- coding: utf-8 -*-
"""截图验收「思考过程 / 回答正文不再出现 DSML 工具调用块」（2026-11-28 二次截图）。

真机复现问题：统计网上的非遗信息，从 www.ihchina.cn 查询
判据（铁律 12：真实 DOM 渲染 + 截图，不靠接口同源推断）：
  S1 思考块 .think-body 文本无 DSML 标记（紧凑 / 空格 / 全角双竖线三形态）；
  S2 思考块无 DSML 词汇；
  S3 回答 .bub.ai .tx 无 DSML 标记与调用参数碎片；
  S4 回答非空且长度足够（验证「抑制后强制补齐」，不是停在「我先联网检索一下。」）；
  S5 无 JS 异常。
产物：docs/screenshots/dsml-body-clean-2026-11-28/{01-thinking.png,02-answer.png}
用法：agent/.venv/Scripts/python.exe scripts/_verify_dsml_body_screenshot.py
"""
import json
import os
import re
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import httpx
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "dsml-body-clean-2026-11-28")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
QUESTION = "统计网上的非遗信息，从 www.ihchina.cn 查询"

DSML_RE = re.compile(
    r"<\s*/?\s*[|｜][^<>]{0,400}\b(?:DSML|calls|invoke|parameter)\b[^<>]{0,400}>",
    re.I | re.S)
# 只认纯 DSL 属性/前缀；正常回答引用来源里的 www.ihchina.cn 不算碎片，不能误杀。
FRAG_RE = re.compile(r'site:|string="(?:true|false)"|<｜｜|\| DSML', re.I)

results = []


def chk(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL") + " | " + name +
          ((" | " + str(detail)[:200]) if detail else ""), flush=True)


def main():
    os.makedirs(OUT, exist_ok=True)
    c = httpx.Client(trust_env=False, timeout=30)
    j = c.post(API + "/auth/login",
               json={"username": "fagai_li", "password": "User@123"}).json()
    sess = json.dumps({"token": j["data"]["accessToken"], "user": j["data"]["user"]},
                      ensure_ascii=False)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900},
                                  device_scale_factor=1)
        ctx.add_init_script("sessionStorage.setItem('aios_session', %s)" % json.dumps(sess))
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        ctx.add_init_script("localStorage.setItem('aios_think_mode','1');")
        ctx.route("**/fonts.googleapis.com/**", lambda r: r.abort())
        ctx.route("**/fonts.gstatic.com/**", lambda r: r.abort())
        jserrs = []
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: jserrs.append(str(e)))
        pg.goto(BASE, wait_until="domcontentloaded")
        pg.wait_for_timeout(2500)

        pg.fill("#oaInput", QUESTION)
        pg.press("#oaInput", "Enter")

        # 思考中截图：等实时思考块有内容（折叠后 inner_text 读不到，用 text_content）
        started = time.time()
        while time.time() - started < 20:
            try:
                t = pg.locator("[data-think-live] .think-body").last.text_content(timeout=500) or ""
            except Exception:
                t = ""
            if len(t) > 20:
                break
            pg.wait_for_timeout(300)
        pg.screenshot(path=os.path.join(OUT, "01-thinking.png"), full_page=False)

        def all_answers():
            nodes = pg.locator(".bub.ai .tx")
            return "\n".join((nodes.nth(i).inner_text() or "")
                             for i in range(nodes.count()))

        def think_done():
            s = pg.locator("[data-think-live] summary")
            if not s.count():
                return False
            try:
                return "已完成" in (s.last.inner_text(timeout=1000) or "")
            except Exception:
                return False

        # 等回答真正收口：思考块标记「已完成」+ 累计正文够长 + 长度连续稳定。
        # 只看 last 气泡会在工具调用间隙（导语已显示、正文还没来）误判完成 ——
        # 实测第一次只拍到 62 字导语，必须等整轮交付完成再截图。
        started = time.time()
        last_len, stable = 0, 0
        while time.time() - started < 240:
            pg.wait_for_timeout(2000)
            ans = all_answers()
            if think_done() and len(ans) > 200 and len(ans) == last_len:
                stable += 1
                if stable >= 3:
                    break
            else:
                stable = 0
            last_len = len(ans)
        pg.screenshot(path=os.path.join(OUT, "02-answer.png"), full_page=False)

        # 聚合所有轮次（导语轮 + 补齐轮），避免只检查最后一轮漏判
        tnodes = pg.locator("[data-think-live] .think-body")
        think = "\n".join((tnodes.nth(i).text_content() or "")
                          for i in range(tnodes.count()))
        answer = all_answers()
        print(f"[diag] think_len={len(think)} answer_len={len(answer)} "
              f"answer_head={answer[:120]!r}", flush=True)

        chk("S1 思考块无 DSML 标记", not DSML_RE.search(think), f"len={len(think)}")
        chk("S2 思考块无 DSML 词汇", "DSML" not in think.upper())
        chk("S3 回答正文无 DSML 标记/参数碎片",
            not DSML_RE.search(answer) and not FRAG_RE.search(answer),
            f"head={answer[:80]!r}")
        chk("S4 回答正文完整（非只剩导语）", len(answer) > 200,
            f"len={len(answer)}")
        chk("S5 无 JS 异常", not jserrs, ";".join(jserrs)[:160])
        browser.close()

    ok = sum(results)
    print(f"\n=== {ok}/{len(results)} PASS ===")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
