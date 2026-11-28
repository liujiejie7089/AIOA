# -*- coding: utf-8 -*-
"""验收用户 2026-11-28 三个前端问题：

  T1 思考过程随内容自动滚动（不再停在首屏）；
  T2 思考块里 DSML 标记被清掉（agent 侧单测另覆盖，这里验前端不再显示原始标记）；
  T3 澄清选择框用户选完后卡片消失（不再残留「已选择：…」大卡片）。

判据取自**渲染后的 DOM 与函数真实行为**（铁律 7/12：界面展示了 X 就回 DOM 再核），
在 H5 页面用真实函数构造场景，不 mock 后端。

用法：agent/.venv/Scripts/python.exe scripts/_verify_think_scroll_and_clar.py
"""
import sys
from pathlib import Path
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from playwright.sync_api import sync_playwright

H5 = "http://127.0.0.1:5181/"
OUT = Path("docs/screenshots/think-scroll-clar-2026-11-28")
OUT.mkdir(parents=True, exist_ok=True)
PASS, FAIL = [], []


def chk(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def main():
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 430, "height": 900}, locale="zh-CN")
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(H5, wait_until="networkidle")
        pg.wait_for_timeout(1200)

        # ---------------- T1 思考滚动 ----------------
        print("\n=== T1 思考过程随内容自动滚动 ===")
        r1 = pg.evaluate("""() => {
          const host = document.createElement('div');
          host.id = 'probeThinkHost';
          document.body.appendChild(host);
          // 一次性灌入足够超过 200px 限高的内容；逐片追加模拟流式
          for (let i = 0; i < 40; i++) thinkLiveAppend(host, '第' + (i+1) + '段思考内容：正在分析资料的口径与来源。\\n');
          const body = host.querySelector('.think-body');
          return {
            exists: !!body,
            scrollHeight: body.scrollHeight,
            clientHeight: body.clientHeight,
            scrollTop: body.scrollTop,
            tail: body.textContent.slice(-40)
          };
        }""")
        print("  ", r1)
        chk("T1a 思考块已渲染且内容超出限高（否则滚动无从检验）",
            r1["exists"] and r1["scrollHeight"] > r1["clientHeight"] + 20,
            f"sh={r1['scrollHeight']} ch={r1['clientHeight']}")
        chk("T1b 自动滚到底部（scrollTop ≈ scrollHeight - clientHeight）",
            r1["scrollTop"] >= r1["scrollHeight"] - r1["clientHeight"] - 5,
            f"top={r1['scrollTop']} max≈{r1['scrollHeight']-r1['clientHeight']}")
        chk("T1c 末尾内容已出现在视野（不是停在首屏）", "第40段" in r1["tail"], r1["tail"])

        # 反向：用户上翻后不应被强制拉回
        r2 = pg.evaluate("""() => {
          const body = document.querySelector('#probeThinkHost .think-body');
          body.scrollTop = 0;
          thinkLiveAppend(document.getElementById('probeThinkHost'), '用户上翻后的新增内容\\n');
          return { scrollTop: body.scrollTop };
        }""")
        chk("T1d 用户主动上翻后不再强制拉回（尊重人工滚动）",
            r2["scrollTop"] <= 5, f"top={r2['scrollTop']}")
        pg.screenshot(path=str(OUT / "01-think-scroll.png"))

        # ---------------- T2 前端不再显示 DSML 标记 ----------------
        print("\n=== T2 思考块不显示 DSML 标记 ===")
        r3 = pg.evaluate("""() => {
          const host = document.createElement('div');
          host.id = 'probeDsmlHost';
          document.body.appendChild(host);
          // agent 侧 DsmlThinkSieve 净化后的 think.delta：标记已删、可读参数值保留。
          // 前端只做 textContent 追加，不得自行造出标记。
          const pieces = [
            '\\n',
            '\\n',
            '2026年 四川省 非遗\\n',
            '\\n',
            '\\n',
            '真正要展示的推理文字。'
          ];
          pieces.forEach(p => thinkLiveAppend(host, p));
          return host.querySelector('.think-body').textContent;
        }""")
        chk("T2a 渲染文本不含 DSML 标记（前端不产生新乱码）",
            "DSML" not in r3 and "invoke" not in r3 and "parameter" not in r3, r3[:80])
        chk("T2b 正常推理文字仍在", "真正要展示的推理文字" in r3, r3[-40:])

        # ---------------- T3 澄清卡选完消失 ----------------
        print("\n=== T3 澄清卡选完即消失 ===")
        r4 = pg.evaluate("""async () => {
          const host = document.createElement('div');
          host.id = 'probeClarHost';
          document.body.appendChild(host);
          const p = {
            text: '请选择统计口径',
            suggested_options: [
              {value:'total', label:'总数'},
              {value:'batch', label:'按批次'}
            ]
          };
          const promise = mountClarCard(host, p);
          const cardBefore = !!host.querySelector('.clar-card');
          const opts = host.querySelectorAll('.clar-opt');
          if (opts.length < 2) return {cardBefore, opts: opts.length, error:'no options'};
          opts[0].click();                       // 选中第一项
          const okBtn = host.querySelector('.clar-ok');
          if (!okBtn || okBtn.disabled) return {cardBefore, opts: opts.length, error:'ok disabled'};
          okBtn.click();                         // 确认
          const pick = await promise;
          return {
            cardBefore,
            opts: opts.length,
            cardAfter: !!host.querySelector('.clar-card'),
            notes: [...host.querySelectorAll('.sys-note')].map(n => n.textContent),
            pick: pick && {value: pick.value, label: pick.label}
          };
        }""")
        print("  ", r4)
        chk("T3a 澄清卡挂载成功且有选项", r4.get("cardBefore") and r4.get("opts", 0) >= 2, str(r4))
        chk("T3b 用户选择确认后卡片从 DOM 消失", r4.get("cardAfter") is False, f"cardAfter={r4.get('cardAfter')}")
        chk("T3c 留下轻量「已选择」提示（用户知道选了什么）",
            any("已选择" in n for n in r4.get("notes", [])), f"notes={r4.get('notes')}")
        chk("T3d 回填载荷正确", r4.get("pick", {}).get("value") == "total", str(r4.get("pick")))
        pg.screenshot(path=str(OUT / "02-clar-collapsed.png"))

        chk("无 JS 异常", not errs, "；".join(errs[:3]))
        b.close()

    print(f"\n===== {len(PASS)} passed, {len(FAIL)} failed =====")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
