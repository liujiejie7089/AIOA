# -*- coding: utf-8 -*-
"""手机视口（375×812）+ 关闭思考 的端到端渲染验收（2026-12-10）。

背景：用户报「用手机适配端打开，关闭思考后会有『回答已简化』，生成不完整」。
本脚本锁三件事：
  M1 思考关（chip 显示「思考 关」）
  M2 若出现「（回答已简化）」，其前面的正文必须含完整表格（有分隔线 + ≥1 数据行）
  M3 表格在 375px 下不撑破视口（document 宽度不超出 375）

用法：agent/.venv/Scripts/python.exe scripts/_verify_mobile_fast.py
前置：Java :8080 / agent :8000 / hub :8099 / H5 :5181
"""
from __future__ import annotations

import json
import os
import re
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "mobile-fast-2026-12-10")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
USER = ("scfy", "000000")          # tenant 5，manifest 带 scfy
QUESTION = (sys.argv[1] if len(sys.argv) > 1 else
            "请直接输出一张表，逐条列出四川国家级非遗代表性项目，每行写项目名称、类别、申报地区，尽量列满 100 行")

results: list[tuple[str, bool, str]] = []


def chk(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + detail[:300]) if detail else ""))


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    c = httpx.Client(trust_env=False, timeout=60)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    if r.get("code") != 0:
        print("登录失败", json.dumps(r, ensure_ascii=False)[:400])
        return 2
    tok, user = r["data"]["accessToken"], r["data"]["user"]
    session = json.dumps({"token": tok, "user": user}, ensure_ascii=False)

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 375, "height": 812}, device_scale_factor=2,
                            is_mobile=True, has_touch=True,
                            user_agent=("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                                        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"))
        ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(session))
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        ctx.add_init_script("localStorage.setItem('aios_think_mode','0');")   # 关闭思考
        pg = ctx.new_page()
        pg.route("**/fonts.googleapis.com/**", lambda rt: rt.abort())
        pg.route("**/fonts.gstatic.com/**", lambda rt: rt.abort())
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaThinkChip", timeout=30_000)
        pg.wait_for_timeout(1500)

        chip = pg.locator("#oaThinkChipText").inner_text().strip()
        chk("M1 思考关生效", chip == "思考 关", f"chip={chip}")

        pg.fill("#oaInput", QUESTION)
        pg.locator("#oaSendBtn").click()
        pg.wait_for_timeout(2000)

        done = False
        for _ in range(120):
            done = pg.evaluate("""() => {
                const list = document.querySelectorAll('#oaDockList .bub.ai');
                if(!list.length) return false;
                return list[list.length-1].classList.contains('ans');
            }""")
            if done:
                break
            pg.wait_for_timeout(1000)

        # 等文本稳定再读（.ans 类在流式收尾前就可能挂上）
        body, prev = "", None
        for _ in range(25):
            cur = pg.evaluate("""() => {
                const list = document.querySelectorAll('#oaDockList .bub.ai');
                if(!list.length) return '';
                const last = list[list.length-1];
                const ans = last.querySelector('.ans-body') || last;
                return ans.innerText || last.innerText || '';
            }""") or ""
            if cur == prev and cur.strip():
                body = cur
                break
            prev = cur
            pg.wait_for_timeout(700)
        body = body or (prev or "")

        pg.screenshot(path=os.path.join(OUT, "01-mobile-full.png"), full_page=False)
        try:
            pg.locator("#oaDockList .bub.ai").last.screenshot(
                path=os.path.join(OUT, "02-mobile-bubble.png"))
        except Exception as exc:  # noqa: BLE001
            print("气泡截图失败：", exc)

        # DOM 层判据：有没有渲染出真表格（table 元素 + ≥1 个 tbody tr）
        dom = pg.evaluate("""() => {
            const list = document.querySelectorAll('#oaDockList .bub.ai');
            if(!list.length) return {tables:0, rows:0, emptyNote:0, docW:0, bodyW:0};
            const last = list[list.length-1];
            const tbs = last.querySelectorAll('table.ans-table');
            let rows = 0;
            tbs.forEach(t => { rows += t.querySelectorAll('tbody tr').length; });
            return {
                tables: tbs.length,
                rows: rows,
                emptyNote: last.querySelectorAll('.ans-empty-table').length,
                docW: document.documentElement.scrollWidth,
                bodyW: document.body.scrollWidth
            };
        }""")
        print("DOM：", json.dumps(dom, ensure_ascii=False))

        simplified = "回答已简化" in body
        chk("M2 出现「回答已简化」时正文含完整表格",
            (not simplified) or (dom["tables"] >= 1 and dom["rows"] >= 1),
            f"simplified={simplified} tables={dom['tables']} rows={dom['rows']} len={len(body)}")
        chk("M3 375px 下不撑破视口",
            dom["docW"] <= 375 + 1,
            f"scrollWidth={dom['docW']} body={dom['bodyW']}")
        chk("M4 没有「本轮只列出了表头」这种空表提示",
            dom["emptyNote"] == 0, f"emptyNote={dom['emptyNote']}")

        print("---- 正文尾部 ----")
        print(body[-400:])
        print("---- /正文 ----")

        pg.close(); ctx.close(); b.close()

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n== {passed}/{len(results)} PASS ==")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
