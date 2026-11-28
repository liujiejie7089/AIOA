# -*- coding: utf-8 -*-
"""历史记录「只有提问、没有回答」提示验收（2026-11-27）。

用户现场：「历史记录的消息显示不出来」。根因是客户端中途断开后 run 永远停在
RUNNING（已收口 85 条），AI 回答不落库，历史里只剩用户那一句。

判据（真实 DOM，不读接口编造）：
  H1 展开「1 条消息」的会话 ⇒ 出现「只有提问、没有生成回答」说明
  H2 展开「2 条消息」的会话 ⇒ 不出现该说明（不能误伤正常会话）
  H3 说明里给出可执行下一步（继续此会话重新提问）
产物：docs/screenshots/history-no-answer-2026-11-27/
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
OUT = os.path.join(ROOT, "docs", "screenshots", "history-no-answer-2026-11-27")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
TIP = "只有提问、没有生成回答"

results = []


def chk(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + str(detail)[:180]) if detail else ""))


def main():
    os.makedirs(OUT, exist_ok=True)
    s = httpx.Client(timeout=20, trust_env=False)
    login = s.post(API + "/auth/login", json={"username": "zhangsan", "password": "User@123"}).json()
    tok = login["data"]["accessToken"]
    me = login["data"].get("user", login["data"])
    session = json.dumps({"token": tok, "user": me}, ensure_ascii=False)

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 480, "height": 960})
        ctx.add_init_script(f"localStorage.setItem('aios_session', {json.dumps(session)})")
        ctx.add_init_script("localStorage.setItem('aios_mode','classic');")
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append("pageerror: " + str(e)))
        pg.on("console", lambda m: errs.append(f"{m.type}: {m.text}") if m.type == "error" else None)
        pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
        pg.route("**/fonts.gstatic.com/**", lambda r: r.abort())
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_timeout(2500)
        pg.locator('.tab[data-page="page-chat"]').click()
        pg.wait_for_timeout(600)
        pg.locator("#historyBtn").click()
        pg.wait_for_timeout(1800)

        items = pg.locator(".hist-item")
        n = items.count()
        chk("H0 会话记录已加载", n > 0, "项数=" + str(n) + " | errs=" + str(errs[-3:]))
        if n == 0:
            body = pg.locator("#histBody").inner_text() if pg.locator("#histBody").count() else "<no modal>"
            print("histBody =", body[:200])
            pg.screenshot(path=os.path.join(OUT, "classic-empty.png"),
                          full_page=True, timeout=15_000)
            pg.close(); ctx.close(); b.close()
            print("\n== %d/%d PASS ==" % (sum(results), len(results)))
            return 1

        # 找「1 条消息」（只有提问）与「2 条消息」（正常）各一条
        one_idx = two_idx = -1
        for i in range(n):
            meta = items.nth(i).locator(".hist-meta").inner_text()
            if one_idx < 0 and "1 条消息" in meta:
                one_idx = i
            elif two_idx < 0 and "2 条消息" in meta:
                two_idx = i
            if one_idx >= 0 and two_idx >= 0:
                break

        if one_idx >= 0:
            it = items.nth(one_idx)
            it.click()
            pg.wait_for_timeout(1200)
            txt = it.locator("[data-detail]").inner_text()
            chk("H1 只有提问的会话给出「未生成回答」说明", TIP in txt, txt[:120])
            chk("H3 说明里给出下一步（继续此会话重新提问）",
                ("重新提问" in txt) or ("继续此会话" in txt), txt[:160])
            pg.screenshot(path=os.path.join(OUT, "classic-no-answer.png"),
                          full_page=True, timeout=15_000)
        else:
            chk("H1 只有提问的会话给出「未生成回答」说明", False, "样本里没有「1 条消息」的会话")
            chk("H3 说明里给出下一步（继续此会话重新提问）", False, "样本缺失")

        if two_idx >= 0:
            it2 = items.nth(two_idx)
            it2.click()
            pg.wait_for_timeout(1200)
            txt2 = it2.locator("[data-detail]").inner_text()
            chk("H2 正常会话不出现该说明（不误伤）", TIP not in txt2, txt2[:120])
        else:
            chk("H2 正常会话不出现该说明（不误伤）", False, "样本里没有「2 条消息」的会话")

        pg.close(); ctx.close(); b.close()

    print("\n== %d/%d PASS ==" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
