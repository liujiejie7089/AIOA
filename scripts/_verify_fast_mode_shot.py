# -*- coding: utf-8 -*-
"""快速模式截断质量截图验收（2026-12-09）。

对应修复：303091f「快速模式截断留下残表 + 结论先行」。

背景：快速模式有 8 秒墙钟 + max_tokens=768。到点强制收口时，早期版本会把
模型正在写的大表格从中间切断，页面上只剩「标题 + 空表格 + （回答已简化）」，
用户会误以为「该类没有项目」。修复后：只裁剪残缺表格，完整结论句必须留下，
且第一句就要给核心答案。

判据：
  F1 快速模式生效（chip 显示「思考 关」）
  F2 正文首句有实质内容（不是只一个大标题就收口）
  F3 结尾不是空表（表头 + 分隔线但无数据行）
  F4 若出现「（回答已简化）」，其前面的正文必须有实质内容（≥15 字或含数字）
  F5 产出截图

用法：agent/.venv/Scripts/python.exe scripts/_verify_fast_mode_shot.py
前置：Java :8080 / agent :8000 / H5 :5181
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
OUT = os.path.join(ROOT, "docs", "screenshots", "fast-mode-2026-12-09")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
USER = ("zhangsan", "User@123")

# 需要长输出的问法：8 秒内必然写不完，用于稳定触发截断分支。
# 刻意不碰非遗/连接器：那个分支会走「连接器不可用」兜底，测不到截断。
QUESTION = "请列出中国所有省会城市及其所属省份，用表格呈现，一个都不要遗漏"

results: list[tuple[str, bool, str]] = []


def chk(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + detail[:200]) if detail else ""))


def strip_md(text: str) -> str:
    return re.sub(r"[#*`>\-]", "", text or "").strip()


def tail_is_empty_table(text: str) -> bool:
    """结尾是不是「表头 + 分隔线，但一行数据都没有」的残表。"""
    lines = [ln.strip() for ln in (text or "").strip().splitlines() if ln.strip()]
    if not lines:
        return False
    sep = re.compile(r"^\|?[\s:|-]+\|[\s:|-]*$")
    # 从尾部往前找分隔线
    for i in range(len(lines) - 1, -1, -1):
        if sep.match(lines[i]) and "-" in lines[i]:
            # 分隔线之后必须没有任何一行
            return i == len(lines) - 1
    return False


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    c = httpx.Client(trust_env=False, timeout=60)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    if r.get("code") != 0:
        print("登录失败", r)
        return 2
    tok, user = r["data"]["accessToken"], r["data"]["user"]
    session = json.dumps({"token": tok, "user": user}, ensure_ascii=False)

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 480, "height": 960}, device_scale_factor=2)
        ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(session))
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        # 强制快速模式：思考关
        ctx.add_init_script("localStorage.setItem('aios_think_mode','0');")
        pg = ctx.new_page()
        pg.route("**/fonts.googleapis.com/**", lambda rt: rt.abort())
        pg.route("**/fonts.gstatic.com/**", lambda rt: rt.abort())
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaThinkChip", timeout=30_000)
        pg.wait_for_timeout(1200)

        chip = pg.locator("#oaThinkChipText").inner_text().strip()
        chk("F1 快速模式生效（思考 关）", chip == "思考 关", f"chip={chip}")

        pg.fill("#oaInput", QUESTION)
        pg.locator("#oaSendBtn").click()
        pg.wait_for_timeout(2000)

        # 等本轮收口：最后一个 ai 气泡带上 .ans
        done = False
        for _ in range(90):
            done = pg.evaluate("""() => {
                const list = document.querySelectorAll('#oaDockList .bub.ai');
                if(!list.length) return false;
                return list[list.length-1].classList.contains('ans');
            }""")
            if done:
                break
            pg.wait_for_timeout(1000)

        # ★ 必须等文本稳定再读：`.ans` 类在流式收尾前就可能挂上，
        #   实测同一轮里脚本读到的正文比最终截图短一截（末尾还停在「，」），
        #   断言就会对着中间态判红/判绿，属于假信号。
        body = ""
        prev = None
        for _ in range(20):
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
        print("---- 正文 ----")
        print(body[:900])
        print("---- /正文 ----")

        pg.screenshot(path=os.path.join(OUT, "01-fast-truncate.png"))
        # 额外截一张只含最后一个气泡的图，便于放大看结尾
        try:
            pg.locator("#oaDockList .bub.ai").last.screenshot(
                path=os.path.join(OUT, "02-last-bubble.png"))
        except Exception:
            pass

        first_line = next((ln for ln in body.splitlines() if strip_md(ln)), "")
        simplified = "回答已简化" in body
        pre = body.split("（回答已简化）")[0] if simplified else body

        chk("F2 首句有实质内容（不是只有大标题）",
            len(strip_md(first_line)) >= 8 and not strip_md(first_line).startswith("|"),
            f"first={first_line[:60]!r}")
        chk("F3 结尾不是空表（表头+分隔线但无数据）",
            not tail_is_empty_table(body),
            f"tail={body.strip()[-120:]!r}")
        chk("F4 简化标记前的正文有实质内容",
            (not simplified) or (len(strip_md(pre)) >= 15 or bool(re.search(r"\d", pre))),
            f"simplified={simplified} preLen={len(strip_md(pre))}")
        chk("F5 截图已产出",
            os.path.exists(os.path.join(OUT, "01-fast-truncate.png")),
            OUT)

        pg.close(); ctx.close(); b.close()

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n== {passed}/{len(results)} PASS ==")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
