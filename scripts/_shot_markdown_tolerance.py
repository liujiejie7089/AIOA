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


def build_page() -> str:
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
{grab("function ansInline(s){")}
{grab("function normalizeAnswerMarkdown(raw){")}
{grab("function formatAnswer(raw){")}
document.getElementById('tx').innerHTML = formatAnswer({SAMPLE!r});
</script></body></html>"""


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = OUT / "_probe.html"
    tmp.write_text(build_page(), encoding="utf-8")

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
    ]
    ok = sum(1 for _, c, _ in checks if c)
    for n, c, d in checks:
        print(("  ✓ " if c else "  ✗ ") + n + (f"  → {d}" if (d and not c) else ""))
    print(f"\n=== {ok}/{len(checks)} 通过 ===")
    print(f"截图：{OUT}")
    raise SystemExit(0 if ok == len(checks) else 1)


if __name__ == "__main__":
    asyncio.run(main())
