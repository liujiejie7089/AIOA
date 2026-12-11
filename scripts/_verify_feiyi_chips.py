# -*- coding: utf-8 -*-
"""非遗四个快问按钮 × 思考关/开：真实浏览器点击 + 逐一截图（2026-12-11 用户要求）。

按钮来源：`user-client/index.html` 的 `#oaFeiyiChips`（「非遗快捷提问」，非遗租户才显示），
四个按钮的 `data-feiyi` 就是问法。2026-12-10 起快捷问**跟随用户的「思考」开关**
（上一版写死 forceFast，思考开了也永远看不到思考过程），所以关/开两种都要真点一遍。

**为什么每个问题用全新浏览器上下文**：同一页面连问四句会把前几轮的上下文带进下一轮，
模型可能引用上一句的答案 —— 那测的就不是「这个按钮问出来是什么」了。
新上下文 = 新 localStorage 会话注入 + 无历史会话。

**完成判据**：生成中 `.bub-stop`（停止生成按钮）挂在回答气泡上，`finally` 里摘掉
（index.html:15947 / 16192）。所以「出现 → 消失」就是一轮的完整生命周期。

用法：agent/.venv/Scripts/python.exe scripts/_verify_feiyi_chips.py [思考关|思考开|全部]
前置：Java :8080 / agent :8000 / hub :8099 / H5 :5181；账号 scfy/000000（非遗租户）。
"""
from __future__ import annotations

import json
import os
import re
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
OUT = os.path.join(ROOT, "docs", "screenshots", "feiyi-chips-2026-12-11")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
USER = ("scfy", "000000")

# 四个按钮：序号 → (按钮文案, 截图文件名前缀)
CHIPS = [
    ("非遗概览", "01-gaikuo"),
    ("传承人排行", "02-chuanchengren"),
    ("工坊分布", "03-gongfang"),
    ("生态保护区", "04-shengtai"),
]
MODES = [("思考关", False), ("思考开", True)]

_TOOL_NAME_RE = re.compile(r"(?<![A-Za-z])(?:scfy|web_search|web_fetch|mcp__[a-z_]+|"
                           r"heritage_[a-z_]+)(?![A-Za-z])")

results: list[tuple[str, bool, str]] = []
notes: list[str] = []


def chk(name: str, ok: bool, det: str = "") -> None:
    results.append((name, bool(ok), det))
    print(("  PASS " if ok else "  FAIL ") + name + ((" | " + det) if det else ""))


def login() -> str:
    c = httpx.Client(trust_env=False, timeout=60)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    if r.get("code") != 0:
        raise SystemExit("登录失败 " + json.dumps(r, ensure_ascii=False)[:300])
    # ★ 双重 json.dumps：只做一层注入的是**对象**，会被隐式转成 "[object Object]"，
    #   init() 里 JSON.parse 失败 ⇒ 静默退回登录页（坑，见 _verify_sorting_mark.py）。
    return json.dumps(json.dumps({"token": r["data"]["accessToken"],
                                  "user": r["data"]["user"]}, ensure_ascii=False))


def run_one(b, session: str, idx: int, chip_label: str, prefix: str,
            think_on: bool) -> None:
    tag = f"[{chip_label}·{'思考开' if think_on else '思考关'}]"
    print("=" * 78)
    print("▶", tag)

    ctx = b.new_context(viewport={"width": 430, "height": 932}, device_scale_factor=2,
                        is_mobile=True, has_touch=True)
    ctx.add_init_script("localStorage.setItem('aios_session', %s)" % session)
    ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
    pg = ctx.new_page()
    pg.route("**/fonts.googleapis.com/**", lambda rt: rt.abort())
    pg.route("**/fonts.gstatic.com/**", lambda rt: rt.abort())

    try:
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaInput", timeout=30_000)
        pg.wait_for_timeout(2000)

        chips = pg.locator("#oaFeiyiChips .feiyi-chip")
        n = chips.count()
        chk(tag + " P1 四个快问按钮可见", n == 4, f"实际 {n} 个")
        if n != 4:
            pg.screenshot(path=os.path.join(OUT, f"{prefix}-{'think-on' if think_on else 'think-off'}"
                                                   f"-00-nochips.png"))
            return

        # —— 真实点击「思考」开关 ——
        before = (pg.locator("#oaThinkChipText").inner_text() or "").strip()
        if think_on:
            pg.locator("#oaThinkChip").click()
            pg.wait_for_timeout(600)
        after = (pg.locator("#oaThinkChipText").inner_text() or "").strip()
        expect = "开" if think_on else "关"
        chk(tag + f" P2 思考开关处于「{expect}」", expect in after,
            f"点击前={before!r} 点击后={after!r}")

        # —— 真实点击快问按钮 ——
        t0 = time.time()
        chips.nth(idx).click()
        try:
            pg.wait_for_selector(".bub-stop", state="attached", timeout=20_000)
        except Exception:
            notes.append(f"{tag} 未观察到 .bub-stop（可能秒回或直接失败）")
        try:
            pg.wait_for_selector(".bub-stop", state="detached", timeout=300_000)
        except Exception:
            notes.append(f"{tag} 等待生成结束超时（300s）")
        elapsed = round(time.time() - t0, 1)
        pg.wait_for_timeout(1500)

        # —— 取答案正文 ——
        answer = ""
        try:
            answer = pg.locator(".bub.ai .tx").last.inner_text() or ""
        except Exception:
            pass
        # ★ 表格行数必须数 DOM：H5 把表格渲染成 <table>，`inner_text()` 出来是
        #   **制表符分隔**的文本，没有 markdown 管道符 —— 用 markdown 正则去数会恒为 0
        #   （首版就是这么误报「一张表都没有」的，答案其实是对的）。
        dom_rows = pg.evaluate(
            "() => { const b = document.querySelectorAll('.bub.ai');"
            " const el = b[b.length - 1]; if(!el) return 0;"
            " const trs = el.querySelectorAll('table tr');"
            " return trs.length > 0 ? trs.length - 1 : 0; }")
        rows = int(dom_rows or 0)
        leak = _TOOL_NAME_RE.search(answer)
        print(f"  耗时 {elapsed}s 正文 {len(answer)} 字 表格数据行 {rows}")

        chk(tag + " A1 有回答正文", len(answer.strip()) > 0, f"{len(answer)} 字")
        chk(tag + " A2 给出数据表（≥1 数据行）", rows >= 1, f"数据行={rows}")
        chk(tag + " A3 未时限截断",
            "回答已简化" not in answer and "时限中断" not in answer
            and "没有产出可用内容" not in answer)
        chk(tag + " A4 无接口口径泄漏", not leak, leak.group(0) if leak else "")

        # —— 思考开：展开思考块并取思维链正文 ——
        # 思考块是 <details class="think think-live">，默认折叠，且 .think-body 限高 200px
        # 内部滚动 —— 不展开 / 不解除限高的话，截图里看不到思维链，等于「思考开」白测。
        think_text = ""
        if think_on:
            try:
                summ = pg.locator(".bub.ai details.think-live > summary").last
                if summ.count():
                    summ.click()
                    pg.wait_for_timeout(400)
                pg.add_style_tag(content=".think-live .think-body{max-height:none !important;"
                                        "overflow:visible !important}")
                pg.wait_for_timeout(300)
                think_text = pg.locator(".bub.ai .think-live .think-body").last.inner_text() or ""
            except Exception as exc:
                notes.append(f"{tag} 展开思考块失败：{str(exc)[:80]}")
            print(f"  思维链 {len(think_text)} 字")
            chk(tag + " A5 思考开 ⇒ 思考过程块有思维链内容",
                len(think_text.strip()) > 0, f"{len(think_text)} 字")

        # —— 截图：整屏 + 完整回答 ——
        # ★ 回答气泡常比视口高，直接对元素截图会得到「上半大片空白 + 顶栏重叠」的失真图。
        #   先按气泡实际高度把视口撑高，再整页截图，才能拿到完整、可读的答案图。
        suffix = "think-on" if think_on else "think-off"
        pg.screenshot(path=os.path.join(OUT, f"{prefix}-{suffix}-screen.png"))
        try:
            h = pg.evaluate(
                "() => { const b = document.querySelectorAll('.bub.ai');"
                " const el = b[b.length - 1];"
                " return el ? Math.ceil(el.getBoundingClientRect().height) : 0; }")
            pg.set_viewport_size({"width": 430,
                                  "height": int(min(max((h or 0) + 500, 932), 6000))})
            pg.wait_for_timeout(700)
            pg.screenshot(path=os.path.join(OUT, f"{prefix}-{suffix}-answer.png"),
                          full_page=True)
        except Exception as exc:
            notes.append(f"{tag} 完整回答截图失败：{str(exc)[:80]}")

        with open(os.path.join(OUT, f"{prefix}-{suffix}.md"), "w", encoding="utf-8") as f:
            f.write(f"# {tag}\n\n按钮：{chip_label}\n\n耗时 {elapsed}s\n\n---\n\n{answer}\n")
            if think_text:
                f.write(f"\n\n---\n\n## 思考过程\n\n{think_text}\n")
    finally:
        pg.close()
        ctx.close()


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    which = sys.argv[1] if len(sys.argv) > 1 else "全部"
    modes = [m for m in MODES
             if which == "全部" or which == ("思考开" if m[1] else "思考关")]
    session = login()

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        try:
            for mode_name, think_on in modes:
                for idx, (label, prefix) in enumerate(CHIPS):
                    run_one(b, session, idx, label, prefix, think_on)
        finally:
            b.close()

    fails = [x for x in results if not x[1]]
    print("=" * 78)
    print(f"总判据 {len(results)} 项，失败 {len(fails)} 项")
    for n, _, d in fails:
        print("  ✗ " + n + (f" | {d}" if d else ""))
    if notes:
        print(f"备注 {len(notes)} 条：")
        for x in notes:
            print("  · " + x)
    print("截图目录：", OUT)
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
