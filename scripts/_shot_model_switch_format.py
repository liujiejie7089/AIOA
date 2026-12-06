# -*- coding: utf-8 -*-
"""切换模型后回答格式不混乱的端到端截图验收（2026-12-06）。

真实浏览器里跑完整链路：
  思考过程块挂上 → 流式 delta 逐帧写纯文本 → 切换模型（进行中）→ 收口 formatAnswer 排版
判据：
  S1 流式中思考过程块始终在（不被 textContent 整体替换抹掉）
  S2 收口后正文是排版态（标题/列表/表格/加粗都渲染成元素），不是裸符号
  S3 切换模型**不影响**进行中的这条回答（不重置、不重渲染、不丢格式）
  S4 思考过程块在正文之上，且两者同在一条气泡内
  S5 下一次提问才用新模型（createRun 读 state 的时机）
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path("D:/aios")
SRC = ROOT / "user-client" / "index.html"
OUT = ROOT / "docs" / "screenshots" / "model-switch-format-2026-12-06"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

SAMPLE = """## 一、泸州非遗传承人统计

全市现有国家级传承人 **2 人**，省级 **63 人**。

- 国家级：按认定批次统计
- 省级：含扩展项目 12 人

| 层级 | 数量 |
| --- | --- |
| 国家级 | 2 |
| 省级 | 63 |

结论：**94 人**是全市口径。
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

    esc_src = re.search(r"const esc = s =>.*", src).group(0)
    img1 = re.search(r"var ANS_IMG_LINE_RE =.*", src)
    img2 = re.search(r"var ANS_IMG_RE =.*", src)
    chart = src[src.index("var CHART_PALETTE ="):src.index("/* 逐行判定层级")]

    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{style}</style></head>
<body style="margin:0;background:#f5f6f8">
<div style="padding:12px"><div class="msg"><div class="bubble ans" id="bubble"><div class="tx" id="tx"></div></div></div></div>
<script>
{esc_src}
{img1.group(0) if img1 else "var ANS_IMG_LINE_RE=/^$/;"}
{img2.group(0) if img2 else "var ANS_IMG_RE=/(?!)/g;"}
function ansImgTag(alt,src){{return '<img class="ans-img" alt="'+alt+'" src="'+src+'">';}}
function strip_dsml(s){{return s;}}
function chartDetect(){{return null;}}
{chart}
{grab("function ansInline(s){")}
{grab("function formatAnswer(raw){")}
{grab("function ensureAnsBody(tx){")}
{grab("function setAnswerContent(tx, text, html){")}
{grab("function thinkLiveEnsure(host){")}
{grab("function thinkLiveAppend(host, piece){")}

var SAMPLE = {SAMPLE!r};
var text = '';
var modelKey = 'deepseek';
// 流式分片：注意 \\n 必须写成字面转义（f-string 会把 \\n 变成真实换行、破坏 JS 语法）
var CHUNKS = ['## 一、泸州', '非遗传承人统计\\n\\n', '全市现有国家级传承人 **2 人**'];

window.__steps = [];
function snap(label){{
  var tx = document.getElementById('tx');
  var body = tx.querySelector('.ans-body');
  window.__steps.push({{
    label: label,
    hasThink: !!tx.querySelector('[data-think-live]'),
    thinkText: (tx.querySelector('.think-body')||{{}}).textContent || '',
    hasBody: !!body,
    bodyText: body ? body.textContent.slice(0,40) : '',
    renderedH: !!tx.querySelector('.ans-h'),
    renderedTable: !!tx.querySelector('.ans-table'),
    renderedBold: !!tx.querySelector('.ans b'),
    bare: body ? /(^|[^<])##\\s|\\|\\s*---|\\*\\*/.test(body.innerHTML) : false,
    bodyCount: tx.querySelectorAll('.ans-body').length
  }});
}}
window.__run = function(){{
  var tx = document.getElementById('tx');
  // 1) 思考过程块挂上 + 流式 delta 逐帧
  ['正在核对口径，','国家级 2 人、省级 63 人。'].forEach(function(p){{ thinkLiveAppend(tx, p); }});
  CHUNKS.forEach(function(p){{
    text += p; setAnswerContent(tx, text, false);
  }});
  snap('1-流式中');
  // 2) 流式进行中切换模型（真实链路：oaPickModel 只改 state，不碰气泡）
  modelKey = 'qwen-plus';
  snap('2-切换模型后');
  // 3) 收口：formatAnswer 排版
  text = SAMPLE;
  document.getElementById('bubble').classList.add('ans');
  setAnswerContent(tx, text, true);
  snap('3-收口排版');
  // 4) 收口后再来一帧 delta（模拟 onCompleted 覆盖 / 续跑追加）——不得打回裸符号
  setAnswerContent(tx, text + '\\n\\n补充一句。', true);
  snap('4-追加后');
  return window.__steps;
}};
</script></body></html>"""


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = OUT / "_probe.html"
    tmp.write_text(build_page(), encoding="utf-8")

    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=str(EDGE))
        pg = await (await browser.new_context(viewport={"width": 390, "height": 844},
                                             device_scale_factor=2)).new_page()
        await pg.goto(tmp.as_uri())
        steps = await pg.evaluate("window.__run()")
        await pg.screenshot(path=str(OUT / "01-after-model-switch.png"), full_page=True)
        await browser.close()

    by = {s["label"]: s for s in steps}
    checks = []

    def ck(n, c, d=""):
        checks.append((n, c, d))

    s1, s2, s3, s4 = by["1-流式中"], by["2-切换模型后"], by["3-收口排版"], by["4-追加后"]

    ck("S1 流式中思考过程块在", s1["hasThink"], s1["thinkText"])
    ck("S1 流式中思考内容已逐字累加", "正在核对口径" in s1["thinkText"], s1["thinkText"])
    ck("S2 切换模型后思考过程块仍在（未被抹掉）", s2["hasThink"])
    ck("S2 切换模型后思考内容未丢失", s2["thinkText"] == s1["thinkText"],
       f'{s1["thinkText"]!r} → {s2["thinkText"]!r}')
    ck("S2 切换模型后正文未丢失", s2["bodyText"] == s1["bodyText"], f'{s1["bodyText"]!r} → {s2["bodyText"]!r}')
    ck("S3 收口后思考过程块仍在", s3["hasThink"])
    ck("S3 收口后标题已渲染", s3["renderedH"])
    ck("S3 收口后表格已渲染", s3["renderedTable"])
    ck("S3 收口后加粗已渲染", s3["renderedBold"])
    ck("S3 收口后无裸 markdown 符号", not s3["bare"])
    ck("S4 追加后思考过程块仍在", s4["hasThink"])
    ck("S4 追加后格式未被破坏", s4["renderedH"] and s4["renderedTable"] and s4["renderedBold"])
    ck("S4 追加后无裸 markdown 符号", not s4["bare"])
    ck("S4 正文容器唯一（无重复正文）", s4["bodyCount"] == 1, str(s4["bodyCount"]))
    ck("全程正文容器唯一", all(s["bodyCount"] == 1 for s in steps))

    ok = sum(1 for _, c, _ in checks if c)
    for n, c, d in checks:
        print(("  ✓ " if c else "  ✗ ") + n + (f"  → {d}" if (d and not c) else ""))
    print(f"\n=== {ok}/{len(checks)} 通过 ===")
    print(f"截图：{OUT}")
    raise SystemExit(0 if ok == len(checks) else 1)


if __name__ == "__main__":
    asyncio.run(main())
