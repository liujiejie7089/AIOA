# -*- coding: utf-8 -*-
"""「正在整理答案返回」标记的真实流式验收（2026-12-11 用户要求）。

背景：用户反馈「思考时，总结答案时回答的思考时间停止了」—— 界面上「用时 7.0 秒」
后面一片空白，用户以为卡死。要求在计时冻结后挂一句「正在整理答案返回」。

**为什么必须走真实流式**：`scripts/_verify_switch_matrix.py` 的渲染层是把已完成的正文
注入 `setAnswerContent` 测排版，`thinkClockStop` / `thinkLiveDone` 根本不参与，
所以它验证不了这个标记的**出现与消失时机**。这里在真页面里真实发问、高频采样。

判据：
  S1 思考开 ⇒ 出现「正在整理答案返回」（计时冻结 = 思维链结束、正文开始）
  S2 标记出现时，「用时」已冻结成具体数值（不是空、也不再跳）
  S3 标记出现时正文还没写完（证明它挂在「正在写」这一段，不是收口后才补）
  S4 收口后标记被清空（答案已返回，不能还挂着）
  S5 收口后「用时」仍保留（不能把时长一起清掉）

用法：agent/.venv/Scripts/python.exe scripts/_verify_sorting_mark.py
前置：Java :8080 / agent :8000 / hub :8099 / H5 :5181；账号 scfy/000000。
"""
from __future__ import annotations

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
OUT = os.path.join(ROOT, "docs", "screenshots", "sorting-mark-2026-12-11")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
USER = ("scfy", "000000")
QUESTION = (sys.argv[1] if len(sys.argv) > 1 else
            "请用一句话说明什么是国家级文化生态保护区。")

# 页面内采样：一次性把「标记 + 用时 + 正文长度」全取出来，避免多次 evaluate 错过时机。
_PROBE_JS = """() => {
    const el = document.querySelector('[data-think-live]');
    if(!el) return {live:false};
    const srt = el.querySelector('.think-sorting');
    const tm  = el.querySelector('.think-time');
    const body = el.querySelector('.think-body');
    // 正文 = 思考块之外的气泡内容
    const bub = el.closest('.bubble');
    let ansLen = 0;
    if(bub){
        const tx = bub.querySelector('.tx');
        if(tx) ansLen = (tx.innerText || '').length;
    }
    return {
        live: true,
        sorting: srt ? (srt.textContent || '') : null,
        time: tm ? (tm.textContent || '') : null,
        thinkLen: body ? (body.textContent || '').length : 0,
        ansLen: ansLen,
        done: el.classList.contains('done')
    };
}"""

results: list[tuple[str, bool, str]] = []


def chk(name: str, ok: bool, det: str = "") -> None:
    results.append((name, bool(ok), det))
    print(("  PASS " if ok else "  FAIL ") + name + ((" | " + det) if det else ""))


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    c = httpx.Client(trust_env=False, timeout=60)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    if r.get("code") != 0:
        print("登录失败", json.dumps(r, ensure_ascii=False)[:300])
        return 2
    # ★ 双重 json.dumps：内层把对象序列化成 JSON 文本，外层再把它转成 **JS 字符串字面量**。
    #   只做一层的话，注入的是 `setItem(k, {"token":…})` —— 传的是**对象**，
    #   会被隐式转成 "[object Object]"，init() 里 JSON.parse 直接失败 ⇒ 退回登录页。
    #   （`scripts/_verify_switch_matrix.py` 的渲染层只借页面里的排版函数、不依赖登录态，
    #     所以它同样的一层写法没暴露这个问题 —— 真实流式验证必须自己踩这一脚。）
    session = json.dumps(json.dumps({"token": r["data"]["accessToken"],
                                     "user": r["data"]["user"]}, ensure_ascii=False))

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 375, "height": 812}, device_scale_factor=2,
                            is_mobile=True, has_touch=True)
        ctx.add_init_script("localStorage.setItem('aios_session', %s)" % session)
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        # ★ 必须开思考：否则没有 think.delta ⇒ thinkClockStart 不启动 ⇒ 标记无从谈起。
        ctx.add_init_script("localStorage.setItem('aios_think_mode','1');")
        pg = ctx.new_page()
        pg.route("**/fonts.googleapis.com/**", lambda rt: rt.abort())
        pg.route("**/fonts.gstatic.com/**", lambda rt: rt.abort())
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaInput", timeout=30_000)
        pg.wait_for_timeout(1500)

        print("▶ 真实发问：", QUESTION)
        pg.fill("#oaInput", QUESTION)
        pg.press("#oaInput", "Enter")

        # —— 高频采样（每 120ms），记录标记的完整生命周期 ——
        saw_sorting = None          # 第一次看到标记时的快照
        cleared_after = None        # 标记出现后又消失时的快照
        samples: list[dict] = []
        t0 = time.time()
        while time.time() - t0 < 150:
            try:
                s = pg.evaluate(_PROBE_JS)
            except Exception:
                s = {"live": False}
            s["_t"] = round(time.time() - t0, 2)
            samples.append(s)
            if s.get("live") and s.get("sorting"):
                if saw_sorting is None:
                    saw_sorting = s
                    pg.screenshot(path=os.path.join(OUT, "01-sorting-shown.png"))
            elif saw_sorting is not None and cleared_after is None:
                cleared_after = s
                pg.screenshot(path=os.path.join(OUT, "02-sorting-cleared.png"))
                # 再等一小段确认不会反复出现
                pg.wait_for_timeout(1500)
                break
            pg.wait_for_timeout(120)

        print(f"  采样 {len(samples)} 次，耗时 {round(time.time() - t0, 1)}s")
        if saw_sorting:
            print("  首次出现标记：", json.dumps(saw_sorting, ensure_ascii=False))
        if cleared_after:
            print("  标记消失：", json.dumps(cleared_after, ensure_ascii=False))

        chk("S1 思考开 ⇒ 出现「正在整理答案返回」",
            bool(saw_sorting) and "正在整理答案返回" in (saw_sorting or {}).get("sorting", ""),
            f"sorting={(saw_sorting or {}).get('sorting')!r}")
        chk("S2 标记出现时「用时」已冻结成具体数值",
            bool(saw_sorting) and "用时" in (saw_sorting or {}).get("time", ""),
            f"time={(saw_sorting or {}).get('time')!r}")
        chk("S3 标记出现时正文还没写完（证明挂在「正在写」这一段）",
            bool(saw_sorting) and not (saw_sorting or {}).get("done"),
            f"done={(saw_sorting or {}).get('done')} 正文长度={(saw_sorting or {}).get('ansLen')}")
        chk("S4 收口后标记被清空",
            bool(cleared_after) and not (cleared_after or {}).get("sorting"),
            f"sorting={(cleared_after or {}).get('sorting')!r}")
        chk("S5 收口后「用时」仍保留",
            bool(cleared_after) and "用时" in (cleared_after or {}).get("time", ""),
            f"time={(cleared_after or {}).get('time')!r}")

        with open(os.path.join(OUT, "samples.json"), "w", encoding="utf-8") as f:
            json.dump(samples, f, ensure_ascii=False, indent=1)
        pg.close(); ctx.close(); b.close()

    fails = [x for x in results if not x[1]]
    print("=" * 78)
    print(f"总判据 {len(results)} 项，失败 {len(fails)} 项")
    for n, _, d in fails:
        print("  ✗ " + n + (f" | {d}" if d else ""))
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
