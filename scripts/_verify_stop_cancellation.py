#!/usr/bin/env python3
"""docs/126 §1：点击「停止生成」后的真机验收（DOM 量具，不靠日志自证）。

判据全部从**用户可见的 DOM** 取，不拿「日志打了」当「生效了」（铁律 7/12）：
  S1 停止→最后一帧正文/思考变化 ≤ 300ms（MutationObserver 记录真实变化时刻）
  S2 停止后 2s 内正文与思考文本新增字符数 = 0
  S3 思考计时器冻结（停止时与 2s 后读数差为 0）
  S4 本地停止态生效（generating 类移除 / 停止按钮消失）

产物：docs/screenshots/stop-cancellation-2026-12-09/{report.json,*.png}
用法：agent/.venv/Scripts/python.exe scripts/_verify_stop_cancellation.py
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:5181"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
OUT = ROOT / "docs" / "screenshots" / "stop-cancellation-2026-12-09"
OUT.mkdir(parents=True, exist_ok=True)

QUESTION = "按市州列出四川省国家级非遗项目的数量分布，并说明各门类情况"
SLOW_MS = 1400        # 等正文/思考开始出现的最长等待
AFTER_MS = 2000       # 停止后的观察窗口
LIMIT_MS = 300        # docs/126 §6 门禁


def shot(page, name: str, caption: str) -> None:
    try:
        page.screenshot(path=str(OUT / name), full_page=False)
    except Exception as exc:  # 截图失败不破坏判据，但要在报告里留下
        print(f"  [warn] 截图失败 {name}: {exc}")


def observe(page) -> None:
    """注入 DOM 变化探针：只记正文/思考块的内容变化，忽略计时器与滚动。"""
    page.evaluate("""() => {
      window.__stopTicks = [];
      if (window.__stopObs) window.__stopObs.disconnect();
      const owner = n => n && n.nodeType === 3 ? n.parentElement : n;
      window.__stopObs = new MutationObserver(function(muts){
        for (const m of muts) {
          const el = owner(m.target);
          if (!el || !el.closest) continue;
          const ans = el.closest('.ans-body');
          const thk = el.closest('[data-think-live]');
          if (ans || thk) window.__stopTicks.push({t: performance.now(), k: ans ? 'ans' : 'think'});
        }
      });
      window.__stopObs.observe(document.body,
        {subtree: true, childList: true, characterData: true});
    }""")


def snapshot(page) -> dict:
    return page.evaluate("""() => {
      const bs = [...document.querySelectorAll('.bub.ai, .bubble.ans')];
      const last = bs.length ? bs[bs.length - 1] : null;
      const ansEl = last && last.querySelector('.ans-body');
      const thkEl = last && last.querySelector('[data-think-live]');
      const timeEl = last && last.querySelector('.think-time');
      return {
        answerLen: ansEl ? (ansEl.innerText || '').length : 0,
        thinkLen: thkEl ? (thkEl.textContent || '').length : 0,
        thinkTime: timeEl ? (timeEl.textContent || '') : '',
        generating: last ? last.classList.contains('generating') : false,
        stopVisible: !!(last && last.querySelector('.bub-stop')),
        answerHead: ansEl ? (ansEl.innerText || '').slice(0, 80) : '',
      };
    }""")


def main() -> int:
    report: dict = {"question": QUESTION, "checks": []}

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
            print("✗ 登录失败（scfy/000000）")
            shot(page, "00-login-failed.png", "登录失败")
            browser.close()
            return 2
        page.evaluate("oaSetMode('oa')")
        page.wait_for_timeout(1200)
        # 必须开思考：用户投诉的原话就是「停止后 AI 还在后台思考」。
        # 快速模式没有思考块，测了也等于没测（2026-12-09 首轮空跑的教训）。
        page.evaluate("() => { const t = document.getElementById('oaThinkChipText');"
                      " if (t && t.innerText.indexOf('开') < 0) toggleThinkMode(); }")
        page.wait_for_timeout(800)
        think_on = page.evaluate(
            "() => { const t = document.getElementById('oaThinkChipText');"
            " return !!(t && t.innerText.indexOf('开') >= 0); }")
        report["think_mode_on"] = think_on
        # 抽屉项在移动端视口外，locator.click() 会一直重试滚动；直接 DOM click
        # （与 _shot_dialog_fix_audit.py 的 fresh_chat 同口径）。
        page.evaluate("() => { const b = document.getElementById('odNewChat'); if (b) b.click(); }")
        page.wait_for_timeout(1200)
        # 新会话会把对话级开关复位，再确认一次
        page.evaluate("() => { const t = document.getElementById('oaThinkChipText');"
                      " if (t && t.innerText.indexOf('开') < 0) toggleThinkMode(); }")
        page.wait_for_timeout(800)
        observe(page)

        page.evaluate("""(q) => {
            const t = document.getElementById('oaInput');
            t.value = q;
            t.dispatchEvent(new Event('input', { bubbles: true }));
            oaSend();
        }""", QUESTION)

        # 等到「确实有实质产出」再点停止。只看 generating 标记会空跑：
        # 首轮实测停止前 answerLen=0/thinkLen=0，S1/S2 全绿却什么都没证明（铁律 7）。
        started = False
        for _ in range(60):          # 最长 30s，覆盖工具轮 + 思考首字
            page.wait_for_timeout(500)
            st = snapshot(page)
            if st["thinkLen"] >= 20 or st["answerLen"] >= 30:
                started = True
                break
        report["started"] = started
        if not started:
            print("✗ 30s 内没有实质正文/思考产出 ⇒ 量具失灵，本轮不判绿")
            shot(page, "01-not-started.png", "无实质产出")
            browser.close()
            return 2
        pre_ticks = page.evaluate("() => (window.__stopTicks || []).length")
        report["pre_ticks"] = pre_ticks

        shot(page, "01-before-stop.png", "停止前")
        before = snapshot(page)
        observe(page)   # 从这一刻起重新记录，排除点击前的正常流帧

        stop = page.locator(".bub-stop").last
        if stop.count() == 0 or not stop.is_visible():
            print("✗ 停止按钮不可见")
            browser.close()
            return 2
        stop.click()
        at = page.evaluate("() => performance.now()")   # 点击完成的时刻
        immediately = snapshot(page)

        page.wait_for_timeout(AFTER_MS)
        after = snapshot(page)
        ticks = page.evaluate("""(at) => (window.__stopTicks || [])
            .filter(x => x.t >= at)
            .map(x => Math.round(x.t - at))""", at)
        shot(page, "02-after-stop.png", "停止后 2 秒")

        last_change = max(ticks) if ticks else 0
        answer_growth = after["answerLen"] - immediately["answerLen"]
        think_growth = after["thinkLen"] - immediately["thinkLen"]
        time_frozen = after["thinkTime"] == immediately["thinkTime"]
        local_stopped = (not after["generating"]) and (not after["stopVisible"])

        report["measured"] = {
            "last_change_ms": last_change,
            "answer_growth": answer_growth,
            "think_growth": think_growth,
            "think_time_before": immediately["thinkTime"],
            "think_time_after": after["thinkTime"],
            "local_stopped": local_stopped,
            "ticks": ticks[:30],
            "before": before,
            "immediately": immediately,
            "after": after,
        }
        checks = [
            ("S0 停止前确实有内容流（探针记录到变化）", pre_ticks > 0,
             f"pre_ticks={pre_ticks}"),
            ("S1 停止→最后一帧内容变化 ≤300ms", last_change <= LIMIT_MS,
             f"{last_change}ms"),
            ("S2 停止后 2s 正文新增 = 0", answer_growth == 0, f"+{answer_growth} 字"),
            ("S2 停止后 2s 思考新增 = 0", think_growth == 0, f"+{think_growth} 字"),
            # 空串→空串不算通过：开思考后仍读不到计时器就是量具失灵。
            ("S3 思考计时器冻结且读数非空", time_frozen and bool(immediately["thinkTime"]),
             f"{immediately['thinkTime']!r} → {after['thinkTime']!r}"),
            ("S4 本地停止态生效", local_stopped,
             f"generating={after['generating']} stop={after['stopVisible']}"),
        ]
        report["checks"] = [{"name": n, "ok": ok, "detail": d} for n, ok, d in checks]
        browser.close()

    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
    bad = [c for c in report["checks"] if not c["ok"]]
    for c in report["checks"]:
        print(("PASS  " if c["ok"] else "FAIL  ") + c["name"] + "  -- " + c["detail"])
    print(f"\n{len(report['checks']) - len(bad)}/{len(report['checks'])} PASS")
    print(f"报告：{OUT / 'report.json'}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
