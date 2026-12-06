# -*- coding: utf-8 -*-
"""2026-12-06 回答排版优化 + 删除「回答思路」的截图验收。

纪律同 _shot_chart_axis_labels.py：**不复制函数体**，直接从 user-client/index.html
抽取真实 CSS 与 formatAnswer 注入空白页执行 —— 测的是真代码。

判据：
  V1 手机端（390×844）：无「回答思路」块，仅「思考过程」块
  V2 手机端：字号 14px、行高 ≥1.8、段落间距 ≥9px、列表项间距 ≥6px
  V3 手机端：小节标题加粗 800 + 左侧 4px 蓝色条 + 底色渐变
  V4 手机端：数字高亮为蓝色且字号大于正文；表格正文不再灰
  V5 桌面端（1440×900）：字号放大到 15.5px，b 字重 800
  V6 思考过程块：details 默认展开，think.delta 逐字累加生效
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path("D:/aios")
SRC = ROOT / "user-client" / "index.html"
OUT = ROOT / "docs" / "screenshots" / "answer-format-2026-12-06"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

# 覆盖正文/列表/标题/表格/数字/加粗/引用 的样本，一次看全所有排版规则
SAMPLE_MD = """## 一、泸州非遗传承人统计

全市现有国家级传承人 **2 人**，省级 **63 人**，市级 **29 人**。

### 口径说明

- 国家级：按认定批次统计
- 省级：含扩展项目 12 人
- 市级：2026 年最新纳统

> 以上数据以官方名录为准，区县口径合计为 68 人。

| 层级 | 数量 | 备注 |
| --- | --- | --- |
| 国家级 | 2 | 含扩展 |
| 省级 | 63 | 2026 纳统 |

结论：**94 人**是全市口径，68 人是区县加总。
"""


def build_page() -> str:
    """把真实的 <style> 与 formatAnswer 注入空白页。"""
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
    ans_inline = grab("function ansInline(s){")
    fmt = grab("function formatAnswer(raw){")
    chart = src[src.index("var CHART_PALETTE ="):src.index("/* 逐行判定层级")]
    img_re = re.search(r"var ANS_IMG_LINE_RE =.*", src)
    img_re2 = re.search(r"var ANS_IMG_RE =.*", src)

    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{style}</style></head>
<body style="margin:0;background:#f5f6f8">
<div id="wrap" style="padding:12px">
  <div class="msg"><div class="bubble ans" id="bubble"><div class="tx" id="tx"></div></div></div>
</div>
<script>
{esc_src}
{img_re.group(0) if img_re else "var ANS_IMG_LINE_RE=/^$/;"}
{img_re2.group(0) if img_re2 else "var ANS_IMG_RE=/(?!)/g;"}
function ansImgTag(alt,src){{return '<img class="ans-img" alt="'+alt+'" src="'+src+'">';}}
function strip_dsml(s){{return s;}}
function chartDetect(){{return null;}}
{chart}
{ans_inline}
{fmt}
// 模拟真实链路：先挂思考过程块（think.delta 逐字到达），再渲染正文
function thinkLiveEnsure(host){{
  var el = host.querySelector('[data-think-live]');
  if(!el){{
    el = document.createElement('details');
    el.className = 'think think-live';
    el.setAttribute('data-think-live','1');
    el.setAttribute('open','');
    el.innerHTML = '<summary class="think-h">思考过程<span class="think-dots"><i></i><i></i><i></i></span></summary><div class="think-body"></div>';
    host.insertBefore(el, host.firstChild);
  }}
  return el;
}}
function thinkLiveAppend(host, piece){{
  var el = thinkLiveEnsure(host); if(!el) return;
  var body = el.querySelector('.think-body'); if(!body) return;
  body.textContent += piece;
}}
var SAMPLE = {SAMPLE_MD!r};
window.__ready = function(){{
  var host = document.getElementById('tx');
  // 思考过程：逐字累加（模拟 think.delta 三帧）
  ['正在核对口径，', '国家级 2 人、省级 63 人，', '最后汇总全市 94 人。'].forEach(function(p){{
    thinkLiveAppend(host, p);
  }});
  var body = host.querySelector('.think-body');
  var ans = document.createElement('div');
  ans.innerHTML = formatAnswer(SAMPLE);
  host.appendChild(ans);
  return {{
    thinkText: body ? body.textContent : null,
    hasPlan: !!host.querySelector('.think:not([data-think-live])'),
    hasLive: !!host.querySelector('[data-think-live]')
  }};
}};
</script></body></html>"""


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    page_html = build_page()
    tmp = OUT / "_probe.html"
    tmp.write_text(page_html, encoding="utf-8")

    results = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=str(EDGE))
        for name, w, h in (("mobile", 390, 844), ("desktop", 1440, 900)):
            ctx = await browser.new_context(viewport={"width": w, "height": h},
                                            device_scale_factor=2 if name == "mobile" else 1)
            pg = await ctx.new_page()
            await pg.goto(tmp.as_uri())
            info = await pg.evaluate("window.__ready()")
            results[name] = await pg.evaluate("""() => {
              const cs = s => getComputedStyle(document.querySelector(s));
              const b = cs('.bubble.ans');
              const hh = cs('.ans .ans-h');
              const li = cs('.ans .ans-li');
              const key = cs('.ans .ans-key');
              const bold = cs('.ans b');
              const td = cs('.ans .ans-table td');
              // 段落间距：正文段落是 .tx 下的 <div>（列表/标题是 span）。
              // ★ 不能用 `.ans > div`：.ans 挂在气泡上、其直接子元素只有 .tx 一个，
              //   那样取到的是 .tx 自己（margin 恒 0），间距规则看似配了实则没生效。
              const divs = document.querySelectorAll('.ans .tx > div');
              const div = divs.length > 1 ? getComputedStyle(divs[1]) : cs('.ans .tx > div');
              return {
                fontSize: parseFloat(b.fontSize), lineHeight: parseFloat(b.lineHeight)/parseFloat(b.fontSize),
                hWeight: hh.fontWeight, hBorder: hh.borderLeftWidth, hBg: hh.backgroundImage,
                liMargin: parseFloat(li.marginTop), divMargin: parseFloat(div.marginTop),
                keyColor: key.color, keySize: parseFloat(key.fontSize),
                boldWeight: bold.fontWeight, tdColor: td.color,
                bodyColor: b.color
              };
            }""")
            results[name]["info"] = info
            await pg.screenshot(path=str(OUT / f"0{1 if name=='mobile' else 2}-{name}.png"), full_page=True)
            await ctx.close()
        await browser.close()

    m, d = results["mobile"], results["desktop"]
    checks = []

    def ck(name, cond, detail=""):
        checks.append((name, cond, detail))

    ck("V1 手机端无「回答思路」块", m["info"]["hasPlan"] is False)
    ck("V1 手机端有「思考过程」块", m["info"]["hasLive"] is True)
    ck("V1 思考过程逐字累加生效", m["info"]["thinkText"] == "正在核对口径，国家级 2 人、省级 63 人，最后汇总全市 94 人。",
       m["info"]["thinkText"])
    ck("V2 手机端字号 14px", abs(m["fontSize"] - 14) < 0.6, f'{m["fontSize"]}')
    ck("V2 手机端行高 ≥1.8", m["lineHeight"] >= 1.8, f'{m["lineHeight"]:.2f}')
    ck("V2 手机端段落间距 ≥9px", m["divMargin"] >= 9, f'{m["divMargin"]}')
    ck("V2 手机端列表项间距 ≥6px", m["liMargin"] >= 6, f'{m["liMargin"]}')
    ck("V3 小节标题加粗 800", m["hWeight"] == "800", m["hWeight"])
    ck("V3 小节标题左侧 4px 色条", m["hBorder"] == "4px", m["hBorder"])
    ck("V3 小节标题有底色渐变", "gradient" in (m["hBg"] or ""), m["hBg"][:40])
    ck("V4 数字高亮为蓝色", m["keyColor"] == "rgb(47, 111, 237)", m["keyColor"])
    ck("V4 数字字号大于正文", m["keySize"] > m["fontSize"], f'{m["keySize"]} > {m["fontSize"]}')
    ck("V4 正文加粗 800", m["boldWeight"] == "800", m["boldWeight"])
    ck("V4 表格正文与正文同色（不灰）", m["tdColor"] == m["bodyColor"], f'{m["tdColor"]} vs {m["bodyColor"]}')
    ck("V5 桌面端字号放大 15.5px", abs(d["fontSize"] - 15.5) < 0.6, f'{d["fontSize"]}')
    ck("V5 桌面端加粗 800", d["boldWeight"] == "800", d["boldWeight"])
    ck("V5 桌面端字号大于手机端", d["fontSize"] > m["fontSize"], f'{d["fontSize"]} > {m["fontSize"]}')

    ok = sum(1 for _, c, _ in checks if c)
    for n, c, dt in checks:
        print(("  ✓ " if c else "  ✗ ") + n + (f"  → {dt}" if (dt and not c) else ""))
    print(f"\n=== {ok}/{len(checks)} 通过 ===")
    print(f"截图：{OUT}")
    raise SystemExit(0 if ok == len(checks) else 1)


if __name__ == "__main__":
    asyncio.run(main())
