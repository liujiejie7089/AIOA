#!/usr/bin/env python3
"""用真实的 H5 脚本 + 真实样式渲染验证截图（不复制一份实现来画）。

为什么这么做
------------
本机 H5 走登录态、问答还要真调模型，自动化成本高且不稳定。所以截图验证取
「**真实脚本 + 真实 CSS**、只换数据」这条路：把 ``user-client/index.html`` 的全部
内联 ``<script>`` 整块注入（函数提升保证 ``formatAnswer`` / ``renderDrawer`` 可用），
样式把整份 ``<style>`` 注入，再交给 Chromium 真实渲染；图片由一个临时静态服务提供，
走真实 http 请求。这样截图能证明的是：
  * 网上的图 / AI 生成的图 / 模型裸贴的地址，在真实样式下**都看得见**
  * 失效外链降级成可读提示，而不是一个破图空框
  * ``renderDrawer`` 产出的「最近」列表里**确实有**本轮新建的那条会话

它不能证明的：真实图床是否可访问、真实后端是否返回了这条会话 —— 那两项
分别由 ``tests/test_web_search_images.py``（接口层）与 ``_check_web_image_and_recent``
的 R1–R6（触发链路）覆盖，需要部署后由人眼确认。

用法：python scripts/_shot_web_image_and_recent.py
"""
from __future__ import annotations

import functools
import json
import os
import re
import subprocess
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "user-client" / "index.html"
OUT_DIR = ROOT / ".tmp_shots"

CHROME_CANDIDATES = [
    Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright" /
    "chromium_headless_shell-1243" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright" /
    "chromium_headless_shell-1234" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe",
]


def extract_fn(src: str, name: str) -> str:
    """按函数名切出**原样**函数体（大括号配平，跳过字符串与注释）。

    只用于「最近记录」那几个小函数：OA 形态的整块脚本包在一个 IIFE 里
    （块尾是 ``})();``），它的 renderDrawer 在页面全局拿不到，必须原样搬出来执行。
    搬完会先过一次 ``node --check``，切坏了就报错退出，不会拿假截图充数。
    """
    m = re.search(rf"\nfunction {re.escape(name)}\s*\(", src)
    if not m:
        raise SystemExit(f"✗ 找不到函数 {name}")
    start = m.start() + 1
    i = src.index("{", m.end() - 1)
    depth = 0
    quote = ""
    while i < len(src):
        ch = src[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in "\"'`":
            quote = ch
        elif src.startswith("/*", i):
            i = src.index("*/", i) + 2
            continue
        elif src.startswith("//", i):
            i = src.index("\n", i) + 1
            continue
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
        i += 1
    raise SystemExit(f"✗ 函数 {name} 大括号不配平")


def main() -> int:
    src = HTML.read_text(encoding="utf-8")
    styles = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", src, re.S))
    if not styles.strip():
        raise SystemExit("✗ 没取到样式块")

    # 主脚本块注入（块 1 定义 formatAnswer）。块 2 整体包在 IIFE 里，注入只会多跑一次
    # oaBoot，故只取块 1；抽屉那几个函数单独按名切出来（见 extract_fn）。
    blocks = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", src, re.S)
    if not blocks:
        raise SystemExit("✗ 没取到脚本块")
    main_js = blocks[0]

    dep_js = "\n".join(extract_fn(src, n) for n in (
        "$o", "has", "asArray", "arr", "txt", "ic", "empty", "dt", "oaConvTitle",
        "renderDrawer",
    ))
    node_check = subprocess.run(
        ["node", "--check", "-"], input=dep_js, capture_output=True, text=True)
    if node_check.returncode != 0:
        raise SystemExit("✗ 切出来的 renderDrawer 依赖语法有问题：\n"
                         + node_check.stderr[-400:])

    m = re.search(r"var ANS_IMG_RE = .+?;\n", src)
    if not m:
        raise SystemExit("✗ 找不到 ANS_IMG_RE")
    img_re = m.group(0)

    # 真实图片：起一个只读静态服务，让 <img> 走**真的 http 请求**（file:// 下加载
    # data: 图看不出「网络图能不能显示」这件事）。四张图分别代表：
    # 网上检索到的图 / AI 生成的图 / 模型直接贴的裸地址 / 故意失效的外链。
    img_dir = OUT_DIR / "img"
    img_dir.mkdir(parents=True, exist_ok=True)

    def write_svg(name: str, label: str, color: str) -> None:
        (img_dir / name).write_text(
            f'<svg xmlns="http://www.w3.org/2000/svg" width="360" height="200">'
            f'<rect width="360" height="200" fill="{color}"/>'
            f'<text x="180" y="105" font-size="19" fill="#fff" text-anchor="middle"'
            f' font-family="sans-serif">{label}</text></svg>', encoding="utf-8")

    write_svg("web-1.svg", "web image 1", "#3f7d5a")
    write_svg("web-2.svg", "web image 2", "#4a6d8c")
    write_svg("ai-1.svg", "AI generated image", "#7a4f8c")
    write_svg("ai-2.svg", "AI generated (bare url)", "#8c6a3f")

    class _Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *a):   # noqa: A002
            pass

    srv = ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(_Quiet, directory=str(OUT_DIR)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}/img"

    answer_md = (
        "本周花卉市场行情（联网检索 + AI 配图）：\n\n"
        f"![秋季菊花实拍（联网检索）]({base}/web-1.svg)\n"
        f"![花卉市场摊位（联网检索）]({base}/web-2.svg)\n\n"
        "**要点**：菊花批发价较上周上涨 3 次调价，累计 **98%** 的商户已更新报价，"
        "平均到货周期 2 小时。\n\n"
        f"![AI 生成配图：菊花花束]({base}/ai-1.svg)\n\n"
        "模型直接把地址贴成一行（无 markdown 包裹），也应自动成图：\n"
        f"{base}/ai-2.svg\n\n"
        "![失效外链示例](https://img.invalid.example.com/gone.jpg)\n"
    )

    convs = [
        {"id": 301, "title": "本周花卉行情与采购建议", "msgCount": 2,
         "lastMsgAt": "2026-11-29T11:08:00", "pinned": 0},
        {"id": 302, "title": "11 月报销进度", "msgCount": 6,
         "lastMsgAt": "2026-11-28T18:05:00", "pinned": 1},
        {"id": 303, "title": "会议室预订规则", "msgCount": 4,
         "lastMsgAt": "2026-11-27T09:31:00", "pinned": 0},
    ]

    # 整块注入时避免提前闭合 <script>（脚本里出现字符串 "</script>" 会截断）
    main_js = main_js.replace("</script", "<\\/script")

    harness = f"""<!doctype html><html><head><meta charset="utf-8"><style>
{styles}
</style></head><body>
<div class="wrap" style="max-width:760px;margin:0 auto;padding:22px 18px 40px">
  <h2 style="font-size:17px;margin:0 0 6px">① 网上图 / AI 生成图：真实 formatAnswer 渲染</h2>
  <div class="hint" style="font-size:12px;color:#666;margin-bottom:12px">
    气泡 HTML 由 index.html 里的 formatAnswer 原样产出，样式取自同一文件的 &lt;style&gt;，
    图片走真实 http 请求。第 1–2 张＝网上检索到的图，第 3 张＝AI 生成的图，
    第 4 张＝模型裸贴一行的地址（自动成图），第 5 张故意失效（降级文案）。
  </div>
  <div class="bubble"><div class="ans" id="answer"></div></div>

  <h2 style="font-size:17px;margin:26px 0 6px">② 最近记录：真实 renderDrawer 渲染</h2>
  <div class="hint" style="font-size:12px;color:#666;margin-bottom:12px">
    框住的那条「本周花卉行情与采购建议」就是本轮刚生成的会话 —— 以前它不会出现在这里。
    列表由 renderDrawer 用 state.conversations 原样产出，容器与样式都用真实抽屉结构。
  </div>
  <div class="oa" style="display:flex;flex-direction:column;max-width:360px;border:1px solid #e3e6ea;border-radius:12px;padding:10px 8px">
    <div class="dnav-label">最近</div>
    <div class="recent" id="oaDrawerRecent"></div>
  </div>
  <div id="err" style="margin-top:16px;color:#c0392b;font-size:12px"></div>
</div>
<script>
{main_js}
</script>
<script>
{img_re}
{dep_js}
try{{
  var CONVS = {json.dumps(convs, ensure_ascii=False)};
  state.conversations = CONVS;
  document.getElementById('answer').innerHTML = formatAnswer({json.dumps(answer_md, ensure_ascii=False)});
  renderDrawer();
  document.querySelectorAll('#oaDrawerRecent .recent-item').forEach(function(el){{
    if(el.dataset.conv === '301'){{ el.style.outline = '2px solid #e0b34a'; el.style.borderRadius = '8px'; }}
  }});
}}catch(e){{
  document.getElementById('err').textContent = 'harness error: ' + e;
}}
</script>
</body></html>"""

    OUT_DIR.mkdir(exist_ok=True)
    page = OUT_DIR / "harness.html"
    page.write_text(harness, encoding="utf-8")
    png = OUT_DIR / "web-image-and-recent.png"

    chrome = next((p for p in CHROME_CANDIDATES if p.exists()), None)
    if chrome is None:
        print("✗ 找不到 chrome-headless-shell")
        srv.shutdown()
        return 2

    try:
        r = subprocess.run([
            str(chrome), "--headless", "--disable-gpu", "--hide-scrollbars",
            "--force-device-scale-factor=2", "--window-size=820,1750",
            "--allow-file-access-from-files",
            "--virtual-time-budget=6000",
            f"--screenshot={png}", page.as_uri(),
        ], capture_output=True, text=True, timeout=120)
    finally:
        srv.shutdown()

    if not png.exists():
        print("✗ 截图失败：", r.stderr[-500:])
        return 1
    print(f"✓ {png}  ({png.stat().st_size} B)")
    if r.returncode != 0:
        print("chrome 退出码", r.returncode, r.stderr[-300:])
    return 0


if __name__ == "__main__":
    sys.exit(main())
