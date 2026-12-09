#!/usr/bin/env python3
"""验收回答富文本三条链路（2026-11-29 线上反馈）：图片 / 图表 / 思考过程。

    E1 图片：`![alt](url)` → 可点开大图的 <img>，且只放行 http(s)/data:image
    E2 图片降级：外链失效时不留破图，换成可读提示
    E3 图表：统计表（分类+数值）自动转 SVG，失败回退原表
    E4 思考：不再用「模型名」冒充 provider key 兜底；无推理模型时如实告知
    E5 一致性：实时与历史回放共用 formatAnswer（一处实现两处生效）

前端的正确性靠两类证据：本脚本的静态契约 + 用真实函数跑的行为断言（见 A 段，
把 index.html 里的 ansInline 抽出来在 node 里执行，而不是复制一份来测）。
用法：python scripts/_check_answer_rich_render.py
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "user-client" / "index.html"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))


if not HTML.exists():
    print(f"✗ 找不到 {HTML}")
    sys.exit(2)

h = HTML.read_text(encoding="utf-8")

# ---------------------------------------------------------------- E1 图片渲染
check("E1.1 实现 Markdown 图片语法解析（此前完全没有）",
      "var ANS_IMG_RE" in h and "function ansImgTag" in h
      and "replace(ANS_IMG_RE" in h)
check("E1.2 图片先抠成占位再跑其它行内替换（防数字高亮写坏标签）",
      "\\u0000IMG" in h and "imgs.push(ansImgTag" in h
      and h.count("\\u0000IMG") >= 2)   # 写入占位 + 还原占位各一次
check("E1.3 点击看原图用 <a target=_blank>（不依赖额外 JS/CSP）",
      'class="ans-img-link"' in h and 'target="_blank"' in h
      and "referrerpolicy=\"no-referrer\"" in h)
check("E1.4 懒加载（长回答多图不拖慢首屏）",
      'loading="lazy"' in h and 'decoding="async"' in h)

m = re.search(r"var ANS_IMG_RE = (.+?);\n", h)
pat = m.group(1) if m else ""
check("E1.5 放行 http(s)/站内相对路径/data:image，拦截 javascript:/file:///`//host`",
      "https?:\\/\\/" in pat and "data:image\\/" in pat
      and "\\/(?!\\/)" in pat          # 负向断言：协议相对地址（//host）不算站内
      and "javascript" not in pat.lower() and "file:" not in pat)

# ---------------------------------------------------------------- E2 降级
check("E2.1 图片加载失败降级为可读提示（error 需捕获阶段委托）",
      "function ansImgBoot" in h and "addEventListener('error'" in h
      and "}, true);" in h and "ans-img-broken" in h)
check("E2.2 图片样式与宽度约束在位（不吃掉整屏）",
      ".ans .ans-img{" in h and "max-height:220px" in h
      and ".ans-img-broken::before" in h)

# ---------------------------------------------------------------- E3 图表
check("E3.1 图表引擎在位（零依赖 SVG：柱/饼/折线）",
      all(k in h for k in ("function chartDetect", "function chartBarSvg",
                           "function chartPieSvg", "function chartLineSvg",
                           "function chartWrap")))
check("E3.2 表格分支确实调用 chartDetect，异常回退原表",
      "chartDetect(rows, sep, splitRow, ctxBefore" in h
      and "catch (e2) { out.push(html); }" in h)
check("E3.3 无「数值列」的表不强行画图（避免把编号画成柱状图）",
      "if(valCol < 0) return null;" in h)

# ---------------------------------------------------------------- E4 思考
check("E4.1 已移除「模型名冒充 provider key」的兜底",
      "THINK_MODEL_FALLBACK" not in h and "return THINK_MODEL_FALLBACK" not in h)
check("E4.2 pickThinkModelRef 找不到返回空串，调用方显式传 'default' 清会话绑定",
      "function pickThinkModelRef" in h
      and "return '';" in h
      and "modelRef = thinkRef ? thinkRef : 'default';" in h)
check("E4.3 无推理模型时如实提示，不假装有思考",
      "think-warn" in h and "当前没有可用的推理模型" in h)
check("E4.4 think.delta 仍按开关渲染（关掉不入正文）",
      "ev.event === 'think.delta'" in h and "if(t && h.onThink) h.onThink(t);" in h)

# ---------------------------------------------------------------- E5 一致性
calls = h.count("formatAnswer(")
check("E5.1 实时与历史回放共用 formatAnswer（>=3 处调用：实时/回放/列表）",
      calls >= 3, f"实际 {calls} 处")
check("E5.2 表格单元格同样走 ansInline（图片在表里也能渲染）",
      "ansInline(esc(c))" in h)

# ---------------------------------------------- E6 AI 生成图 / 网上图 都要能显示
check("E6.1 整行裸图片地址直接成图（模型常把地址单独贴一行）",
      "var ANS_IMG_LINE_RE" in h
      and "if(ANS_IMG_LINE_RE.test(raw.trim())) return ansImgTag('', raw.trim());" in h)
check("E6.2 裸地址行按扩展名白名单判定（普通网页链接不会被当图片）",
      "png|jpe?g|gif|webp|bmp|avif|svg" in h)
check("E6.3 站内相对路径可显示（AI 生成/平台落盘的 /api/files/… 图）",
      "\\/(?!\\/)" in pat)
check("E6.4 流式输出期间不把「半截地址」判成加载失败",
      "t.closest('.generating')" in h)

# ------------------------ E7 图文同答闭环（docs/126 §4，2026-12-09）
nodes_py = (ROOT / "agent" / "aios_ai" / "graph" / "nodes.py").read_text(encoding="utf-8")
sanitize_py = (ROOT / "agent" / "aios_ai" / "graph" / "answer_sanitize.py").read_text(encoding="utf-8")
check("E7.1 agent 清洗链提供公开的图片抽取函数",
      "def extract_md_images" in sanitize_py and "_MD_IMAGE_RE.finditer" in sanitize_py)
check("E7.2 工具轮正文转思考时图片单独进完成帧（两处分支）",
      nodes_py.count("extract_md_images(round_text)") >= 2
      and nodes_py.count("content_parts.extend(_imgs)") >= 2)
check("E7.3 收口合并函数在两处 onCompleted 都被调用",
      h.count("mergeMissingAnswerImages(text, scRaw)") >= 2)
check("E7.4 补图后强制重排，避免只显示裸 Markdown",
      h.count("setAnswerContent(tx, text, sc !== scRaw)") >= 1
      and h.count("setAnswerContent(tx, sc, sc !== scRaw)") >= 1)

# ------------------------------------- A 段：用真实函数跑行为（不复制实现）
node = shutil.which("node")
if node:
    start = h.find("var ANS_IMG_RE")
    end = h.find("/* 图片加载失败降级")
    snippet = h[start:end] if 0 <= start < end else ""
    js = """
global.window = {};
%s
const cases = [
  ['![封面](https://a.com/x.jpg)', true],
  ['![封面](https://a.com/x.jpg?w=1&h=2)', true],
  ['![封面](https://a.com/a.WEBP)', true],
  ['![生成图](/api/files/gen-1.png)', true],       // 站内相对路径（AI 生成/落盘）
  ['![生成图](data:image/png;base64,iVBORw0KGgo=)', true],
  ['https://a.com/photo.jpg', true],               // 整行裸地址 ⇒ 直接成图
  ['/api/files/gen-2.png', true],
  ['见 https://a.com/photo.jpg 这张', false],       // 混在文字里的地址不强行成图
  ['https://a.com/doc.pdf', false],                // 非图片扩展名
  ['![x](javascript:alert(1))', false],
  ['![x](//evil.com/a.jpg)', false],               // 协议相对：可能指向外站
  ['[doc](https://a.com/d.pdf)', false],
];
let bad = 0;
for (const [inp, want] of cases) {
  const out = ansInline(inp);
  const has = out.indexOf('class="ans-img"') >= 0;
  if (has !== want) { bad++; console.log('MISMATCH', inp, '=>', has); }
}
const mixed = ansInline('![c](https://a.com/y.jpg) 共 3 次');
if (mixed.indexOf('ans-img') < 0 || mixed.indexOf('ans-key') < 0) { bad++; console.log('MIXED FAIL'); }
process.exit(bad ? 1 : 0);
""" % snippet
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "t.js"
        f.write_text(js, encoding="utf-8")
        r = subprocess.run([node, str(f)], capture_output=True, text=True)
    ok = r.returncode == 0
    check("A1 真实函数行为：网上图/生成图/裸地址/不安全链接 12 例 + 图文混排", ok,
          (r.stdout or r.stderr).strip()[:160])
else:
    check("A1 真实函数行为断言", False, "未找到 node，无法执行（请安装 Node 或在本机跑）")

# ---------- A2 真实函数行为：收口合并只补缺失图片，不重写完成帧正文
if node:
    ms = h.find("function mdImageMatches")
    me = h.find("/* ── 思考时长")
    merge_snippet = h[ms:me] if 0 <= ms < me else ""
    js2 = """
global.window = {};
%s
%s
let bad = 0;
const merged = mergeMissingAnswerImages('先说文字 ![a](https://a.com/1.jpg)', '先说文字');
if(merged.indexOf('先说文字') !== 0) { bad++; console.log('TEXT LOST'); }
if((merged.match(/https:\\/\\/a.com\\/1.jpg/g) || []).length !== 1) { bad++; console.log('IMG COUNT WRONG'); }
if(ansInline(merged).indexOf('ans-img') < 0) { bad++; console.log('MERGED IMG NOT RENDERED'); }
const same = mergeMissingAnswerImages('![a](https://a.com/1.jpg)', '答案 ![a](https://a.com/1.jpg)');
if(same !== '答案 ![a](https://a.com/1.jpg)') { bad++; console.log('DUPLICATE IMG'); }
const none = mergeMissingAnswerImages('无图', '也无图');
if(none !== '也无图') { bad++; console.log('NO-IMG CHANGED'); }
const two = mergeMissingAnswerImages('![a](https://a.com/1.jpg) ![b](https://a.com/2.jpg)', '正文');
if((two.match(/!\\[/g) || []).length !== 2) { bad++; console.log('SECOND IMG LOST'); }
process.exit(bad ? 1 : 0);
""" % (snippet if node and 'snippet' in dir() else "", merge_snippet)
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "t2.js"
        f.write_text(js2, encoding="utf-8")
        r = subprocess.run([node, str(f)], capture_output=True, text=True)
    ok2 = r.returncode == 0
    check("A2 收口合并真实函数：补缺失图/不重复/不改正文/补后能渲染", ok2,
          (r.stdout or r.stderr).strip()[:160])
else:
    check("A2 收口合并真实函数断言", False, "未找到 node，无法执行")

failed = [x for x in results if not x[1]]
for name, ok, detail in results:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  -- {detail}" if detail else ""))
print(f"\n{len(results) - len(failed)}/{len(results)} PASS")
sys.exit(1 if failed else 0)
