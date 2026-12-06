# -*- coding: utf-8 -*-
"""Markdown 容错渲染的截图验收（2026-12-06）。

用截图里那一整段畸形 markdown 作为样本，真实浏览器渲染后截图。
判据：无裸 pipe / 无裸 ** / 无裸 ## / 两张表都渲染 / 内容不丢。
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path("D:/aios")
SRC = ROOT / "user-client" / "index.html"
OUT = ROOT / "docs" / "screenshots" / "markdown-tolerance-2026-12-06"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

SAMPLE = """**本轮已取得成都市、绵阳市的工坊数据。甘孜州、阿坝州、凉山州三州工坊数为 0，其余 16 个市州本轮未取得数据。**

一、工坊数量与类别分布（已取得部分）

|---:|---:|---|---:|

| 成都市 | 58 | 40 | 41 | 2 | 非遗工坊统计（工坊数+门类图谱） |
| 绵阳市 | 47 | 38 | 3 | 1 | 非遗工坊统计（工坊数+门类图谱） |

已取得数据的两个市州，工坊类别高度集中在传统技艺。## 二、成都市工坊的结构明细

| 关联项目 | 国家级（5）| 工艺经营类别汇总 |
| 关联项目 | 省级（15）| 同上 |
| 关联项目 | 市（州）级（17）| 同上 |

结论：**94 人**是全市口径，区县加总 68 人。
"""

# 4 列宽表：手机端必须转卡片式，不出现横向滚动（2026-12-06 用户确认「一并优化手机端宽表」）。
WIDE_SAMPLE = """## 数据汇总

| **维度层级** | [数量](https://example.com/a) | 数据来源 | 备注 |
| --- | ---: | --- | --- |
| 国家级 | 2 | 官方名录 | ✅ 已正式发布 |
| 省级 | 63 | 省文旅厅 | 纳统口径 |
| 市（州）级 | 29 | 市文旅局 | ⚠️ 部分为公示稿，尚未正式落地，最终以发文为准 |

【补充说明 / 口径提示】

📌 市场预测数据非官方统计，仅行业参考，存在不确定性。
"""


def build_page(sample: str) -> str:
    src = SRC.read_text(encoding="utf-8")
    style = re.search(r"<style>(.*?)</style>", src, re.S).group(1)

    def grab(tag: str) -> str:
        i = src.index(tag)
        o = src.index("{", i)
        depth, rest = 0, ""
        for j in range(o, len(src)):
            ch = src[j]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    rest += "}"
                    break
            rest += ch
        return src[i:o] + rest

    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{style}</style></head>
<body style="margin:0;background:#f5f6f8">
<div style="padding:12px"><div class="msg"><div class="bubble ans" id="bubble"><div class="tx" id="tx"></div></div></div></div>
<script>
{re.search(r"const esc = s =>.*", src).group(0)}
{re.search(r"var ANS_IMG_LINE_RE =.*", src).group(0)}
{re.search(r"var ANS_IMG_RE =.*", src).group(0)}
function ansImgTag(alt,src){{return '<img class="ans-img" alt="'+alt+'" src="'+src+'">';}}
function strip_dsml(s){{return s;}}
{src[src.index('var CHART_PALETTE ='):src.index('/* 逐行判定层级')]}
{grab("function ansPlainText(s){")}
{grab("function ansInline(s){")}
{grab("function normalizeAnswerMarkdown(raw){")}
{grab("function formatAnswer(raw){")}
document.getElementById('tx').innerHTML = formatAnswer({sample!r});
</script></body></html>"""


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = OUT / "_probe.html"
    tmp.write_text(build_page(SAMPLE), encoding="utf-8")
    tmpWide = OUT / "_probe_wide.html"
    tmpWide.write_text(build_page(WIDE_SAMPLE), encoding="utf-8")

    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=str(EDGE))
        ctx = await browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2)
        pg = await ctx.new_page()
        await pg.goto(tmp.as_uri())
        info = await pg.evaluate("""() => {
          const tx = document.getElementById('tx');
          return {
            tables: tx.querySelectorAll('table').length,
            rows: [...tx.querySelectorAll('tbody')].map(t => t.querySelectorAll('tr').length),
            barePipe: tx.innerHTML.includes('<div>| '),
            bareStars: tx.innerHTML.includes('**'),
            bold: tx.querySelectorAll('b').length,
            heads: tx.querySelectorAll('.ans-h').length,
            text: tx.textContent
          };
        }""")
        await pg.screenshot(path=str(OUT / "01-mobile.png"), full_page=True)

        # 宽表页：390 / 320 两种窄屏都必须无横滑
        wide = []
        for width, shot in ((390, "02-wide-mobile.png"), (320, "03-wide-320.png")):
            await pg.set_viewport_size({"width": width, "height": 844})
            await pg.goto(tmpWide.as_uri())
            d = await pg.evaluate("""() => {
              const tx = document.getElementById('tx');
              const wrap = tx.querySelector('.ans-table-wrap');
              const table = tx.querySelector('.ans-table');
              const td = tx.querySelector('.ans-table tbody td');
              return {
                docScroll: document.documentElement.scrollWidth,
                viewport: window.innerWidth,
                wrapScroll: wrap ? wrap.scrollWidth : -1,
                wrapClient: wrap ? wrap.clientWidth : -1,
                wideClass: !!table && table.classList.contains('ans-table-wide'),
                cardDisplay: td ? getComputedStyle(td.parentElement).display : '',
                labelContent: td ? getComputedStyle(td, '::before').content : '',
                dataLabel: td ? td.getAttribute('data-label') : '',
                rowCount: tx.querySelectorAll('.ans-table tbody tr').length,
                chartSub: (tx.querySelector('.ans-chart-sub') || {}).textContent || '',
                bareHash: [...tx.children].some(el => el.textContent.trim() === '#')
              };
            }""")
            d["width"] = width
            await pg.screenshot(path=str(OUT / shot), full_page=True)
            if width == 390:
                # 展开图表下方的原始表格，验收卡片式布局本身（默认折叠时看不到）
                await pg.locator("details").first.evaluate("(el) => el.open = true")
                await pg.screenshot(path=str(OUT / "04-wide-expanded.png"), full_page=True)
            wide.append(d)
        await browser.close()

    checks = [
        ("两张表都渲染", info["tables"] == 2, str(info["tables"])),
        ("无表头表格数据行齐全", info["rows"][0] == 2 if info["rows"] else False, str(info["rows"])),
        ("无分隔行表格也渲染", bool(info["rows"]) and info["rows"][-1] >= 2, str(info["rows"])),
        ("无裸 pipe", not info["barePipe"], ""),
        ("无裸星号", not info["bareStars"], ""),
        ("加粗已渲染", info["bold"] >= 2, str(info["bold"])),
        ("两个标题已渲染", info["heads"] == 2, str(info["heads"])),
        ("内容未丢（成都/绵阳/58/94）",
         all(k in info["text"] for k in ["成都市", "绵阳市", "58", "94 人"]), ""),
        ("宽表识别为 ans-table-wide", wide[0]["wideClass"], str(wide[0]["wideClass"])),
        ("宽表转卡片式（tr display:block）", wide[0]["cardDisplay"] == "block", wide[0]["cardDisplay"]),
        ("列名由 data-label 显示",
         wide[0]["dataLabel"] == "维度层级" and "维度层级" in wide[0]["labelContent"],
         f'{wide[0]["dataLabel"]} / {wide[0]["labelContent"]}'),
        ("宽表 3 行数据齐全", wide[0]["rowCount"] == 3, str(wide[0]["rowCount"])),
        ("行首 ## 未产生裸 #", not wide[0]["bareHash"], str(wide[0]["bareHash"])),
        ("图表副标题无 markdown 源码",
         "](" not in wide[0]["chartSub"] and "数量" in wide[0]["chartSub"], wide[0]["chartSub"]),
        ("390px 无横向滚动",
         wide[0]["docScroll"] <= wide[0]["viewport"] + 1
         and wide[0]["wrapScroll"] <= wide[0]["wrapClient"] + 1,
         f'doc={wide[0]["docScroll"]}/{wide[0]["viewport"]} '
         f'wrap={wide[0]["wrapScroll"]}/{wide[0]["wrapClient"]}'),
        ("320px 无横向滚动",
         wide[1]["docScroll"] <= wide[1]["viewport"] + 1
         and wide[1]["wrapScroll"] <= wide[1]["wrapClient"] + 1,
         f'doc={wide[1]["docScroll"]}/{wide[1]["viewport"]} '
         f'wrap={wide[1]["wrapScroll"]}/{wide[1]["wrapClient"]}'),
    ]
    ok = sum(1 for _, c, _ in checks if c)
    for n, c, d in checks:
        print(("  ✓ " if c else "  ✗ ") + n + (f"  → {d}" if (d and not c) else ""))
    print(f"\n=== {ok}/{len(checks)} 通过 ===")
    print(f"截图：{OUT}")
    raise SystemExit(0 if ok == len(checks) else 1)


if __name__ == "__main__":
    asyncio.run(main())
