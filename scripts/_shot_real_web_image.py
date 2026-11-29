#!/usr/bin/env python3
"""真实联网图片搜索的前后对比截图（2026-11-29 第二轮反馈）。

为什么单独做这个脚本
--------------------
上一张 `web-image-and-recent.png` 用的是本地桩图，能证明「H5 会渲染图」，
但证明不了「用户端搜网图拿得到地址」。这次直接用真实的 `web_image_search`
打 Bing 图片页，把**真实返回的 image / sourceUrl**喂给 `index.html` 里的
`formatAnswer`，再让 Chromium 真加载这些外链截图。

画面上半部分是「修复前」：旧版只回文字、没有图片字段，模型只能说「图片地址
已随接口返回」；下半部分是「修复后」：真实地址写成 Markdown 图片，真实渲染。
截图能证明渲染与外链可达；不证明模型在每一次真实问答里都一定会按提示词输出图片
—— 那部分由单测、工具描述和提示词断言覆盖。

用法：agent/.venv/Scripts/python.exe scripts/_shot_real_web_image.py
产物：docs/assets/web-image-recent/2026-11-29-real-web-image-before-after.png
      docs/assets/web-image-recent/2026-11-29-real-web-image.json
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "user-client" / "index.html"
AGENT = ROOT / "agent"
OUT = ROOT / "docs" / "assets" / "web-image-recent"
QUERY = "大熊猫 图片"

CHROME_CANDIDATES = [
    Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright" /
    "chromium_headless_shell-1243" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright" /
    "chromium_headless_shell-1234" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe",
]

sys.path.insert(0, str(AGENT))
from aios_ai.tools import web_search as ws  # noqa: E402


def main() -> int:
    # 1) 真联网拿数据，失败就退出：绝不拿桩图冒充真实结果
    try:
        data = asyncio.run(ws.run_image_search(QUERY, 6))
    except Exception as exc:  # noqa: BLE001
        print(f"✗ 真实图片搜索失败：{type(exc).__name__}: {exc}")
        return 2
    if not data.get("results"):
        print("✗ 真实图片搜索没有结果，不生成截图")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "2026-11-29-real-web-image.json").write_text(
        json.dumps({"query": QUERY, **data}, ensure_ascii=False, indent=2),
        encoding="utf-8")

    # 2) 前后两种回答文本；「前」故意复刻旧版只有文字的失败形态
    before = (
        "我在网上检索到了「大熊猫 图片」的相关结果，共 %d 张。\n\n"
        "图片地址已随接口返回，可在结果页查看。" % data["count"]
    )
    lines = ["我在网上找到了以下图片（图片来自公开网页，出处随图列出）：", ""]
    for r in data["results"][:4]:
        title = r["title"][:42]
        lines.append(f"![{title}]({r['image']})")
        lines.append(f"出处：{r['sourceUrl']}")
        lines.append("")
    lines.append("说明：以上为 Bing 图片搜索返回的缩略图；来源站原图可能防盗链，请以出处页面为准。")
    after = "\n".join(lines)

    # 3) 用 index.html 的真实脚本与真实样式渲染（只换数据，不重写渲染逻辑）
    src = HTML.read_text(encoding="utf-8")
    styles = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", src, re.S))
    blocks = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", src, re.S)
    if not styles.strip() or not blocks:
        print("✗ 没取到 index.html 的样式/脚本块")
        return 2
    main_js = blocks[0].replace("</script", "<\\/script")

    info = json.dumps({
        "engine": data["engine"],
        "count": data["count"],
        "imageCount": data["imageCount"],
        "firstImage": data["images"][0],
    }, ensure_ascii=False)

    harness = f"""<!doctype html><html><head><meta charset="utf-8"><style>
{styles}
body{{background:#f6f7f9}}
.panel{{background:#fff;border:1px solid #e3e6ea;border-radius:12px;padding:12px 14px;margin:10px 0 20px}}
.tag{{display:inline-block;font-size:12px;padding:2px 8px;border-radius:10px;margin-bottom:8px}}
.bad{{background:#fdecea;color:#a52a1d}} .good{{background:#e7f6ee;color:#256c43}}
</style></head><body>
<div style="max-width:800px;margin:0 auto;padding:20px 16px 40px;font-family:sans-serif">
  <h2 style="font-size:18px;margin:0 0 4px">用户端「搜网上图片」真实前后对比</h2>
  <div style="font-size:12px;color:#666;margin-bottom:14px">
    检索词：{QUERY}　｜　真实工具返回：<span id="meta"></span>
  </div>
  <div class="panel">
    <span class="tag bad">修复前：旧版 web_search 只回文字</span>
    <div class="bubble"><div class="ans" id="before"></div></div>
  </div>
  <div class="panel">
    <span class="tag good">修复后：web_image_search 真实地址 + 真实渲染</span>
    <div class="bubble"><div class="ans" id="after"></div></div>
  </div>
  <div id="err" style="color:#c0392b;font-size:12px"></div>
</div>
<script>
{main_js}
</script>
<script>
try{{
  document.getElementById('meta').textContent = JSON.stringify({info});
  document.getElementById('before').innerHTML = formatAnswer({json.dumps(before, ensure_ascii=False)});
  document.getElementById('after').innerHTML = formatAnswer({json.dumps(after, ensure_ascii=False)});
}}catch(e){{
  document.getElementById('err').textContent = 'harness error: ' + e;
}}
</script>
</body></html>"""

    tmp = ROOT / ".tmp_shots"
    tmp.mkdir(exist_ok=True)
    page = tmp / "harness-real-web-image.html"
    page.write_text(harness, encoding="utf-8")
    png = OUT / "2026-11-29-real-web-image-before-after.png"

    chrome = next((p for p in CHROME_CANDIDATES if p.exists()), None)
    if chrome is None:
        print("✗ 找不到 chrome-headless-shell")
        return 2
    r = subprocess.run([
        str(chrome), "--headless", "--disable-gpu", "--hide-scrollbars",
        "--no-proxy-server", "--force-device-scale-factor=2",
        "--window-size=880,1900", "--virtual-time-budget=12000",
        f"--screenshot={png}", page.as_uri(),
    ], capture_output=True, text=True, timeout=180)
    if not png.exists():
        print("✗ 截图失败：", r.stderr[-500:])
        return 1
    print(f"✓ {png}  ({png.stat().st_size} B)")
    print(f"✓ {OUT / '2026-11-29-real-web-image.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
