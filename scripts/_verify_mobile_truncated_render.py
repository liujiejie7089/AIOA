# -*- coding: utf-8 -*-
"""确定性渲染验证：把「被截断的答案」原文注入手机视口，确认渲染成表格而非纯文本。

对应用户截图：关闭思考 → 「（回答已简化）」+ 生成不完整。
这里不依赖模型是否恰好触发截断，直接把截断形态的原文喂给前端排版函数。

用法：agent/.venv/Scripts/python.exe scripts/_verify_mobile_truncated_render.py
"""
from __future__ import annotations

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
OUT = os.path.join(ROOT, "docs", "screenshots", "mobile-fast-2026-12-10")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
USER = ("scfy", "000000")

# 2026-12-10 真机截断形态：结论句 + 表格（末行被 max_tokens 切断）+ 截断标注。
TRUNCATED = """四川国家级非遗代表性项目共 1411 条记录（含同一项目在不同地区、不同批次的重复登记），下表为第 1 页 100 条，覆盖范围：第 1–100 条

| 项目名称 | 类别 | 申报地区 |
|---|---|---|
| 蜀锦织造技艺 | 传统技艺 | 成都市 |
| 成都漆艺 | 传统技艺 | 成都市 |
| 藏族编织、挑花刺绣工艺 | 传统技艺 | 阿坝州 |
| 彝族漆器髹饰技艺 | 传统技艺 | 凉山州 |
| 抬阁（大坝高装） | 传统体育、游艺与杂技 | 宜宾市 |
| 羌年 | 民俗 | 阿坝州 |
| 四川扬琴 | 曲艺 | 成都市 |
| 川江号子 | 传统音乐 | 四川省 |

（回答已简化）"""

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
    session = json.dumps({"token": r["data"]["accessToken"], "user": r["data"]["user"]},
                         ensure_ascii=False)

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 375, "height": 812}, device_scale_factor=2,
                            is_mobile=True, has_touch=True)
        ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(session))
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        ctx.add_init_script("localStorage.setItem('aios_think_mode','0');")
        pg = ctx.new_page()
        pg.route("**/fonts.googleapis.com/**", lambda rt: rt.abort())
        pg.route("**/fonts.gstatic.com/**", lambda rt: rt.abort())
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaInput", timeout=30_000)
        pg.wait_for_timeout(1500)

        # oaPushBub 在 OA 那段 <script> 的 IIFE 里（不是 window 全局），且手工注入不会
        # 自动展开聊天面板（oaSetChatting 也在 IIFE 里）⇒ 这里按同一套 class 结构
        # 造一个**可见**的独立容器，再调全局的 setAnswerContent 排版。
        pg.evaluate("""(text) => {
            const old = document.getElementById('probe');
            if(old) old.remove();
            const wrap = document.createElement('div');
            wrap.id = 'probe';
            wrap.className = 'bubble ans';
            wrap.style.cssText = 'position:fixed;left:0;top:0;right:0;z-index:99999;'
                                + 'background:#fff;padding:12px;max-height:100vh;overflow:auto';
            wrap.innerHTML = '<span class="tx"></span>';
            document.body.appendChild(wrap);
            setAnswerContent(wrap.querySelector('.tx'), text, true);
        }""", TRUNCATED)
        pg.wait_for_timeout(800)

        dom = pg.evaluate("""() => {
            const last = document.getElementById('probe');
            const tb = last.querySelector('table.ans-table');
            return {
                tables: last.querySelectorAll('table.ans-table').length,
                rows: tb ? tb.querySelectorAll('tbody tr').length : 0,
                emptyNote: last.querySelectorAll('.ans-empty-table').length,
                text: last.innerText || '',
                docW: document.documentElement.scrollWidth,
                rawPipes: (last.innerText || '').split('|').length - 1
            };
        }""")
        print("DOM：", json.dumps({k: v for k, v in dom.items() if k != "text"}, ensure_ascii=False))

        chk("R1 截断答案渲染成真表格（不是纯文本竖线）",
            dom["tables"] == 1 and dom["rows"] == 8,
            f"tables={dom['tables']} rows={dom['rows']} rawPipes={dom['rawPipes']}")
        chk("R2 没有退化成「本轮只列出了表头」",
            dom["emptyNote"] == 0, f"emptyNote={dom['emptyNote']}")
        chk("R3 截断标注保留", "回答已简化" in dom["text"])
        chk("R4 375px 不撑破视口", dom["docW"] <= 376, f"scrollWidth={dom['docW']}")

        pg.screenshot(path=os.path.join(OUT, "03-mobile-truncated-render.png"), full_page=False)
        pg.close(); ctx.close(); b.close()

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n== {passed}/{len(results)} PASS ==")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
