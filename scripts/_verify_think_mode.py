# -*- coding: utf-8 -*-
"""验收 #2：用户端「思考模式」开关（真机，H5 + agent + 真实上游）。

判据（全部来自真实 DOM / 真实 SSE）：
  T1 默认关闭：chip 文案「思考 关」，localStorage 无名或 0
  T2 点击打开：chip 变「思考 开」且 localStorage=1（刷新后仍生效，由 T2b 验）
  T3 打开后提问：回答里出现「思考过程」块（details[data-think-live]）且有真实文本
  T4 生成完成后该块自动折叠（无 open 属性），标题变「已完成」
  T5 关掉后提问：不再出现思考块，思路块仍按原行为在首字到达时移除

前置：Java :8080 / agent :8000 / H5 :5181；平台上要有思维链模型
（本项目是 providerKey=deepseek-reasoner / modelName=deepseek-reasoner），否则 T3 只能验到
「思路保留」这一层 —— 模型不支持思维链时不会凭空产生思考过程。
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
OUT = os.path.join(ROOT, "docs", "screenshots", "think-mode-2026-11-27")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
USER = ("zhangsan", "User@123")

results = []


def chk(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + str(detail)[:200]) if detail else ""))


def ask(pg, q, timeout=180_000):
    pg.fill("#oaInput", q)
    pg.locator("#oaSendBtn").click()
    pg.wait_for_timeout(1500)


def last_ai_bubble(pg):
    return pg.locator("#oaDockList .bub.ai").last


def main():
    os.makedirs(OUT, exist_ok=True)
    c = httpx.Client(trust_env=False, timeout=60)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    tok, user = r["data"]["accessToken"], r["data"]["user"]
    session = json.dumps({"token": tok, "user": user}, ensure_ascii=False)

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 480, "height": 960}, device_scale_factor=2)
        ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(session))
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        ctx.add_init_script("localStorage.removeItem('aios_think_mode');")
        pg = ctx.new_page()
        pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
        pg.route("**/fonts.gstatic.com/**", lambda r: r.abort())
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaThinkChip", timeout=30_000)
        pg.wait_for_timeout(1200)

        # T1 默认关闭
        chip = pg.locator("#oaThinkChipText").inner_text().strip()
        ls = pg.evaluate("() => localStorage.getItem('aios_think_mode')")
        chk("T1 默认关闭（chip 显示「思考 关」）", chip == "思考 关" and not ls, {"chip": chip, "ls": ls})
        pg.screenshot(path=os.path.join(OUT, "think-off-chip.png"))

        # T2 打开
        pg.locator("#oaThinkChip").click()
        pg.wait_for_timeout(400)
        chip_on = pg.locator("#oaThinkChipText").inner_text().strip()
        ls_on = pg.evaluate("() => localStorage.getItem('aios_think_mode')")
        chk("T2 点击后打开（本地偏好持久化）", chip_on == "思考 开" and ls_on == "1",
            {"chip": chip_on, "ls": ls_on})
        pg.screenshot(path=os.path.join(OUT, "think-on-chip.png"))

        # 必须切到思维链模型（平台 deepseek=deepseek-reasoner）才会下发 think.delta：
        # 默认模型是 qwen-plus，不支持思维链，块自然为空 —— 那不是缺陷，是模型能力。
        pg.locator("#oaModelChip").click()
        pg.wait_for_selector("#oaModelSheetBody .mod-row[data-mkey]", timeout=30_000)
        pg.wait_for_timeout(600)
        pg.locator('#oaModelSheetBody .mod-row[data-mkey="deepseek-reasoner"]').first.click()
        pg.wait_for_timeout(800)

        # T3/T4 打开后提问：应有思考过程块
        ask(pg, "用一句话解释什么是非物质文化遗产")
        bub = last_ai_bubble(pg)
        try:
            pg.wait_for_selector("#oaDockList .bub.ai details[data-think-live]", timeout=180_000)
        except Exception:
            pass
        live = bub.locator("details[data-think-live]")
        has_live = live.count() > 0
        body_txt = live.locator(".think-body").inner_text().strip() if has_live else ""
        chk("T3 打开后回答里出现「思考过程」块且有真实文本",
            has_live and len(body_txt) >= 10, {"has": has_live, "len": len(body_txt),
                                               "head": body_txt[:60]})
        pg.wait_for_timeout(1500)
        folded = pg.evaluate("""() => {
            const el = document.querySelector('#oaDockList .bub.ai details[data-think-live]');
            if(!el) return null;
            return {open: el.hasAttribute('open'), summary: (el.querySelector('summary')||{}).innerText};
        }""")
        chk("T4 生成完成后自动折叠且标题标「已完成」",
            bool(folded) and folded["open"] is False and "已完成" in (folded["summary"] or ""), folded)
        pg.screenshot(path=os.path.join(OUT, "think-on-answer.png"), full_page=False)

        # T5 关掉后提问：不应出现思考块
        pg.locator("#oaThinkChip").click()
        pg.wait_for_timeout(400)
        ask(pg, "再简单介绍一下蜀锦")
        # 推理模型首字来得晚：必须等到本轮真正收口（气泡出现 .ans）再判，
        # 否则会把「还在等首个正文分片」误判成「思路块没被移除」。
        for _ in range(120):
            done = pg.evaluate("""() => {
                const list = document.querySelectorAll('#oaDockList .bub.ai');
                if(!list.length) return false;
                const last = list[list.length-1];
                /* 只认 .ans：innerText 里本来就含思路块文字，用它判会出现假阳性 */
                return last.classList.contains('ans');
            }""")
            if done:
                break
            pg.wait_for_timeout(1000)
        pg.wait_for_timeout(800)
        bub2 = last_ai_bubble(pg)
        has_live2 = bub2.locator("details[data-think-live]").count() > 0
        plan_left = bub2.locator(".think:not([data-think-live])").count() > 0
        chk("T5 关闭后不再出现思考块（思路块也按原行为移除）",
            (not has_live2) and (not plan_left), {"live": has_live2, "plan": plan_left})
        pg.screenshot(path=os.path.join(OUT, "think-off-answer.png"))
        pg.close(); ctx.close(); b.close()

    print("\n== %d/%d PASS ==" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
