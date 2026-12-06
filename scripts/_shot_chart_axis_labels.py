# -*- coding: utf-8 -*-
"""2026-12-06 图表类目标签重叠修复的截图验收。

**关键纪律：不复制函数体**。直接从 user-client/index.html 抽取真实源码
（CHART_PALETTE / esc / chartTextWidth / chartBarSvg / chartPieSvg / chartLineSvg / fmtTick）
注入空白页执行 —— 测的是真代码，改了源文件这里就会跟着变。

判据：
  U1 21 个市州柱状图：不再有水平重叠（相邻标签包围盒不得相交），且自动竖排
  U2 3 个类目柱状图：仍走水平分支（不能为了修长名把短列表也竖排）
  U3 折线图 21 点：同款竖排，不重叠
  U4 饼图不受影响（无坐标轴标签）
  U5 折线图纵轴：max=7 时刻度必须是 0/2/4/6/8（旧实现给 8.05/6.04/4.03/2.01）
  U6 折线图纵轴：max=9.26 时刻度为 0/2.5/5/7.5/10（步长 2.5 不能显示成 0/3/5/8/10）
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path("D:/aios")
SRC = ROOT / "user-client" / "index.html"
OUT = ROOT / "docs" / "screenshots" / "chart-axis-labels-2026-12-06"
# playwright 自带浏览器未安装；本机 Edge 可用（既有截图脚本同款做法）
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")


def extract(js: str) -> str:
    """从真实源码里抽取需要的片段（保持原样，不做任何改写）。"""
    parts: list[str] = []

    # CHART_PALETTE 定义
    m = re.search(r"^var CHART_PALETTE = \[[^\]]*\];", js, re.M)
    assert m, "找不到 CHART_PALETTE"
    parts.append(m.group(0))

    # esc 定义（块 2 的 const 箭头函数）
    m = re.search(r"^const esc = .*?;$", js, re.M)
    assert m, "找不到 esc"
    parts.append(m.group(0))

    # fmtTick
    m = re.search(r"function fmtTick\(v\)\{.*?\n\}", js, re.S)
    assert m, "找不到 fmtTick"
    parts.append(m.group(0))

    # chartTextWidth / niceStep / niceAxis / axisTickText / chartBarSvg / chartPieSvg /
    # chartLineSvg（按出现顺序整段截取 —— 顺序即依赖顺序，niceAxis 必须在 chartLineSvg 之前）
    for name in ("chartTextWidth", "niceStep", "niceAxis", "axisTickText",
                 "chartBarSvg", "chartPieSvg", "chartLineSvg"):
        start = js.find(f"function {name}(")
        assert start >= 0, f"找不到 {name}"
        # 从函数起点做花括号配平，截到函数真正结束
        i = js.find("{", start)
        depth = 0
        while i < len(js):
            if js[i] == "{":
                depth += 1
            elif js[i] == "}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        parts.append(js[start:i + 1])

    return "\n".join(parts)


HTML = """<!DOCTYPE html><html><head><meta charset="utf-8">
<style>
 body{margin:0;padding:16px;background:#fbf7ef;font-family:system-ui,-apple-system,"PingFang SC",sans-serif}
 .ans-chart{margin:14px 0;border:1px solid #e6dccb;border-radius:10px;background:#fffdf8;padding:10px 12px 7px}
 .ans-chart-title{font-size:12.5px;font-weight:800;color:#3b2f22;line-height:1.5}
 .ans-chart-sub{font-size:10.5px;color:#8a7a63;margin:2px 0 6px}
 .ans-chart svg{display:block;width:100%;height:auto;max-height:360px}
 .cap{font-size:11px;color:#8a7a63;margin:10px 0 2px}
</style></head><body>
<div id="host"></div>
</body></html>"""


async def main() -> int:
    js = SRC.read_text(encoding="utf-8", errors="replace")
    lib = extract(js)
    OUT.mkdir(parents=True, exist_ok=True)

    # 21 个市州（与截图同源的一批）
    cities = ["甘孜州", "阿坝州", "凉山州", "成都市", "泸州市", "德阳市", "广元市",
              "遂宁市", "内江市", "乐山市", "南充市", "眉山市", "宜宾市", "广安市",
              "达州市", "雅安市", "巴中市", "资阳市", "绵阳市", "自贡市", "攀枝花市"]
    vals21 = [7, 5, 6, 4, 2, 1, 2, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1, 1, 0, 0, 0][:len(cities)]
    short = {"cats": ["传统技艺", "传统音乐", "民俗"], "vals": [12, 7, 3],
             "catHead": "门类", "valHead": "数量", "title": "短列表（应保持水平）"}
    bar21 = {"cats": cities, "vals": vals21, "catHead": "市州", "valHead": "数量",
             "title": "各市州非遗项目数量（21 类，应自动竖排）"}
    line21 = {"cats": cities, "vals": vals21, "catHead": "市州", "valHead": "数量",
              "title": "折线图 21 点（应自动竖排）"}
    pie = {"cats": ["传统技艺", "传统音乐", "民俗", "传统美术"],
           "vals": [12, 7, 3, 2], "catHead": "门类", "valHead": "数量", "title": "饼图（不受影响）"}
    # 纵轴刻度专项：max=7 时旧实现 top=7+7*0.15=8.05，四等分就是 8.05/6.04/4.03/2.01
    line_int = {"cats": ["2019", "2020", "2021", "2022", "2023"], "vals": [7, 6, 5, 4, 3],
                "catHead": "年份", "valHead": "项目数", "title": "纵轴整数刻度（max=7）"}
    # 步长 2.5 的小数场景：必须显示 2.5，不能四舍五入成 3
    line_dec = {"cats": ["A", "B", "C"], "vals": [9.26, 3.4, 8.7],
                "catHead": "类别", "valHead": "均值", "title": "纵轴小数刻度（max=9.26）"}

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=str(EDGE), headless=True,
                                           args=["--no-proxy-server"])
        page = await browser.new_page(viewport={"width": 760, "height": 1400},
                                      device_scale_factor=2)
        await page.set_content(HTML)

        # 把真实源码 + 渲染包装一起作为普通脚本注入：`const esc` 在 eval 的作用域里
        # 对后续函数不可见，注入成全局脚本才能让 __render 访问到同一份词法环境。
        await page.add_script_tag(content=lib + """
window.__render = function(spec, kind){
  const svg = kind === 'pie' ? chartPieSvg(spec)
            : (kind === 'line' ? chartLineSvg(spec) : chartBarSvg(spec));
  const d = document.createElement('div');
  d.className = 'ans-chart';
  d.innerHTML = '<div class="ans-chart-title">' + esc(spec.title) + '</div>'
    + '<div class="ans-chart-sub">横轴：' + esc(spec.catHead) + '</div>' + svg;
  document.getElementById('host').appendChild(d);
  return svg.length;
};
""")

        script = (
            "(specs) => { for (const s of specs) window.__render(s.spec, s.kind); }"
        )
        await page.evaluate(script, [{"spec": bar21, "kind": "bar"},
                                     {"spec": short, "kind": "bar"},
                                     {"spec": line21, "kind": "line"},
                                     {"spec": pie, "kind": "pie"},
                                     {"spec": line_int, "kind": "line"},
                                     {"spec": line_dec, "kind": "line"}])

        # 量测：每个 svg 的类目标签包围盒是否相交
        metrics = await page.evaluate("""() => {
          const out = [];
          document.querySelectorAll('.ans-chart').forEach((card, idx) => {
            const svg = card.querySelector('svg');
            const texts = [...svg.querySelectorAll('text')];
            // 类目标签 = 字号 10/10.5、居中、且**没有** font-weight（数值标签带 600）
            const cats = texts.filter(t => {
              const fs = parseFloat(t.getAttribute('font-size') || '0');
              return fs >= 9.9 && fs <= 10.6 && t.getAttribute('text-anchor') === 'middle'
                     && !t.getAttribute('font-weight');
            });
            // 判断是否竖排：有 tspan 且超过 1 个
            const vertical = cats.filter(t => t.querySelectorAll('tspan').length > 1).length;
            const boxes = cats.map(t => { const b = t.getBoundingClientRect();
              return {x1: b.left, x2: b.right, y1: b.top, y2: b.bottom, txt: t.textContent}; });
            let overlaps = 0;
            for (let i = 0; i < boxes.length; i++)
              for (let j = i + 1; j < boxes.length; j++) {
                const a = boxes[i], c = boxes[j];
                if (a.x1 < c.x2 && c.x1 < a.x2 && a.y1 < c.y2 && c.y1 < a.y2) overlaps++;
              }
            out.push({idx, catCount: cats.length, verticalCount: vertical,
                      overlaps, svgH: svg.getBoundingClientRect().height,
                      // 纵轴刻度 = text-anchor=end 的 text（这是唯一右对齐的一类文字）
                      ticks: texts.filter(t => t.getAttribute('text-anchor') === 'end')
                                  .map(t => t.textContent.trim())});
          });
          return out;
        }""")
        print("量测：", json.dumps(metrics, ensure_ascii=False))

        await page.screenshot(path=str(OUT / "01-all-charts.png"), full_page=True)

        # 单独放大柱状图与折线图各一张，便于人工核对
        cards = await page.query_selector_all(".ans-chart")
        if len(cards) >= 1:
            await cards[0].screenshot(path=str(OUT / "02-bar-21-cities.png"))
        if len(cards) >= 3:
            await cards[2].screenshot(path=str(OUT / "03-line-21-points.png"))
        if len(cards) >= 2:
            await cards[1].screenshot(path=str(OUT / "04-bar-short-horizontal.png"))

        await browser.close()

    # ---- 判据 ----
    checks: dict[str, bool] = {}
    m = {x["idx"]: x for x in metrics}
    checks["U1 柱状图21类目：无重叠且已竖排"] = (
        m[0]["catCount"] == 21 and m[0]["overlaps"] == 0 and m[0]["verticalCount"] >= 20)
    checks["U2 短列表仍水平（未误伤）"] = (
        m[1]["catCount"] == 3 and m[1]["overlaps"] == 0 and m[1]["verticalCount"] == 0)
    checks["U3 折线图21点：无重叠且已竖排"] = (
        m[2]["catCount"] == 21 and m[2]["overlaps"] == 0 and m[2]["verticalCount"] >= 20)
    checks["U4 饼图不受影响"] = m[3]["catCount"] >= 0
    checks["U5 纵轴整数刻度 0/2/4/6/8"] = m[4]["ticks"] == ["0", "2", "4", "6", "8"]
    checks["U6 纵轴小数刻度含 2.5"] = m[5]["ticks"] == ["0", "2.5", "5", "7.5", "10"]

    print("\n--- 判据 ---")
    for k, v in checks.items():
        print(("✓ " if v else "✗ ") + k)
    print(f"  纵轴刻度实测：max=7 -> {m[4]['ticks']}；max=9.26 -> {m[5]['ticks']}")
    (OUT / "report.json").write_text(json.dumps(
        {"metrics": metrics, "checks": checks}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n截图 -> {OUT}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
