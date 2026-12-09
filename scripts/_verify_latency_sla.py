#!/usr/bin/env python3
"""docs/126 §2：快速模式非遗问句耗时 SLA 真机验收。

口径（docs/126 §2.3）：
  · 只测「快速模式 + 非遗标准问句集」；深度思考另设 P95 ≤25s，不混入本表；
  · 端到端 P95 ≤15s、首字 TTFB P95 ≤3s、缓存命中 ≤0.5s、工具轮 ≤1；
  · 时间从 DOM 变化取（用户真实观感），不从服务端日志自证。

用法：agent/.venv/Scripts/python.exe scripts/_verify_latency_sla.py
产物：docs/screenshots/latency-sla-2026-12-09/report.json
"""
from __future__ import annotations

import json
import statistics
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:5181"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
OUT = ROOT / "docs" / "screenshots" / "latency-sla-2026-12-09"
OUT.mkdir(parents=True, exist_ok=True)

QUESTIONS = [
    "四川省国家级非遗代表性项目一共有多少个？",
    "成都市有哪些国家级非遗项目",
    "四川非遗代表性传承人有多少位",
    "四川省非遗项目分几大类",
    "甘孜州有哪些非遗项目",
    "蜀锦是哪个级别的非遗项目",
]
ROUNDS = 2          # 第二轮用于验证答案缓存
TIMEOUT_S = 28


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * q
    lo, hi = int(pos), min(int(pos) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def state(page) -> dict:
    return page.evaluate("""() => {
      const bs = [...document.querySelectorAll('.bub.ai, .bubble.ans')];
      const last = bs.length ? bs[bs.length - 1] : null;
      const body = last && last.querySelector('.ans-body');
      const txt = body ? (body.innerText || '') : '';
      return {
        busy: !!(last && (last.classList.contains('generating') ||
                          last.querySelector('.bub-stop'))),
        len: txt.length,
        head: txt.slice(0, 120),
      };
    }""")


def main() -> int:
    samples: list[dict] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(EDGE), headless=True,
                                    args=["--no-proxy-server"])
        ctx = browser.new_context(viewport={"width": 430, "height": 932},
                                  device_scale_factor=2, is_mobile=True, has_touch=True)
        page = ctx.new_page()
        page.goto(BASE + "/", wait_until="domcontentloaded")
        page.wait_for_timeout(1200)
        page.fill("#lgUser", "scfy")
        page.fill("#lgPass", "000000")
        page.click("#lgBtn")
        page.wait_for_timeout(3500)
        if not page.evaluate("() => document.body.classList.contains('auth')"):
            print("✗ 登录失败")
            browser.close()
            return 2
        page.evaluate("oaSetMode('oa')")
        page.wait_for_timeout(1200)
        # 快速模式：本表只测 thinking=false，必须显式关掉（对话级开关按会话存）。
        page.evaluate("() => { const t = document.getElementById('oaThinkChipText');"
                      " if (t && t.innerText.indexOf('关') < 0) toggleThinkMode(); }")
        page.wait_for_timeout(600)

        for qi, q in enumerate(QUESTIONS, 1):
            for rnd in range(1, ROUNDS + 1):
                # 新会话前必须等上一轮真正收口。否则「自动换人重发」路径里的
                # API.cancel 会留下 busy 残留，下一轮根本没发到 agent，
                # 却被测成 30s「慢回答」（2026-12-09 首轮量具失控）。
                for _ in range(30):
                    if not state(page)["busy"]:
                        break
                    page.wait_for_timeout(400)
                page.evaluate("() => { const b = document.getElementById('odNewChat'); if (b) b.click(); }")
                page.wait_for_timeout(1200)
                page.evaluate("""() => { const t = document.getElementById('oaThinkChipText');
                    if (t && t.innerText.indexOf('关') < 0) toggleThinkMode(); }""")
                page.wait_for_timeout(600)
                t0 = page.evaluate("() => performance.now()")
                page.evaluate("""(q) => {
                    const t = document.getElementById('oaInput');
                    t.value = q;
                    t.dispatchEvent(new Event('input', { bubbles: true }));
                    oaSend();
                }""", q)
                first = 0.0
                end = 0.0
                head = ""
                for _ in range(TIMEOUT_S * 5):
                    page.wait_for_timeout(200)
                    st = state(page)
                    if not first and st["len"] > 0:
                        first = page.evaluate("() => performance.now()")
                        head = st["head"]
                    if not st["busy"] and st["len"] > 0:
                        end = page.evaluate("() => performance.now()")
                        break
                total = (end or page.evaluate("() => performance.now()")) - t0
                ttfb = (first or end or page.evaluate("() => performance.now()")) - t0
                # 停止/取消文案说明这轮没跑完，不能当「慢回答」计入 P95。
                cancelled = "已停止生成" in head or "已取消" in head
                item = {
                    "q": q, "round": rnd,
                    "total_s": round(total / 1000, 2),
                    "ttfb_s": round(ttfb / 1000, 2),
                    "answerHead": head,
                    "completed": bool(end) and not cancelled,
                    "cancelled": cancelled,
                }
                samples.append(item)
                print(f"  [{qi}/{len(QUESTIONS)} r{rnd}] {item['total_s']:>6.2f}s "
                      f"(首字 {item['ttfb_s']:.2f}s) {q}", flush=True)
        browser.close()

    totals = [s["total_s"] for s in samples if s["completed"]]
    ttfbs = [s["ttfb_s"] for s in samples if s["completed"]]
    first_round = [s["total_s"] for s in samples if s["round"] == 1 and s["completed"]]
    second_round = [s["total_s"] for s in samples if s["round"] == 2 and s["completed"]]
    cached = [s for s in second_round if s <= 0.5]

    report = {
        "criteria": {"total_p95_s": 15, "ttfb_p95_s": 3, "cache_hit_s": 0.5},
        "samples": samples,
        "summary": {
            "n": len(totals),
            "total_p50_s": round(pct(totals, 0.5), 2),
            "total_p95_s": round(pct(totals, 0.95), 2),
            "ttfb_p95_s": round(pct(ttfbs, 0.95), 2),
            "first_round_avg_s": round(statistics.mean(first_round), 2) if first_round else 0,
            "second_round_avg_s": round(statistics.mean(second_round), 2) if second_round else 0,
            "cache_hits": len(cached),
            "completed": len(totals),
            "planned": len(samples),
        },
    }
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
    s = report["summary"]
    checks = [
        ("L1 全部样本完成", s["completed"] == s["planned"],
         f"{s['completed']}/{s['planned']}"),
        ("L2 端到端 P95 ≤15s", s["total_p95_s"] <= 15, f"{s['total_p95_s']}s"),
        ("L3 首字 TTFB P95 ≤3s", s["ttfb_p95_s"] <= 3, f"{s['ttfb_p95_s']}s"),
        ("L4 至少 1 次缓存命中 ≤0.5s", s["cache_hits"] >= 1,
         f"{s['cache_hits']} 次；二轮均值 {s['second_round_avg_s']}s"),
    ]
    for name, ok, detail in checks:
        print(("PASS  " if ok else "FAIL  ") + name + "  -- " + detail)
    print(f"\nP50={s['total_p50_s']}s P95={s['total_p95_s']}s "
          f"TTFB-P95={s['ttfb_p95_s']}s")
    print(f"报告：{OUT / 'report.json'}")
    return 1 if any(not ok for _, ok, _ in checks) else 0


if __name__ == "__main__":
    raise SystemExit(main())
