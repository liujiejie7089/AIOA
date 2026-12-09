#!/usr/bin/env python3
"""验收 2026-11-29 本地测试环境反馈的两个缺陷。

    W 段：搜索网络图片时无法返回图片信息
        根因：``web_search`` 只回 {title,url,snippet}，``web_fetch`` 又用 ``_TAG``
        把整页标签剥干净 —— 全链路没有任何图片字段，模型手里永远没有地址可写。

    R 段：当前操作生成的记录没出现在「最近记录」里
        根因：``loadOaExtras`` 的会话列表是「非空即跳过」（首次加载后永久不再取），
        而 ``oaSend`` 的 finally 里调的正是它 ⇒ 列表停在上次快照。

W 段不用网络：把 ``_get`` / ``_assert_public_url`` 换成桩，跑**真实函数**，
断言的是返回值形状与字段，不是「代码里出现过某个字符串」。这类断言不会因为
改动注释或换行而变绿/变红。

用法：python scripts/_check_web_image_and_recent.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "user-client" / "index.html"
AGENT = ROOT / "agent"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))


if not HTML.exists():
    print(f"✗ 找不到 {HTML}")
    sys.exit(2)

sys.path.insert(0, str(AGENT))
try:
    from aios_ai.tools import web_search as ws  # noqa: E402
    from aios_ai.graph.answer_sanitize import (  # noqa: E402
        extract_md_images, scrub_think_text, strip_internal_jargon)
except Exception as exc:  # noqa: BLE001
    print(f"✗ 无法导入 aios_ai.tools.web_search：{type(exc).__name__}: {exc}")
    sys.exit(2)

h = HTML.read_text(encoding="utf-8")

# =========================================================== W 段：联网检索带图
# 仿 Bing 结果页：第 1 条带正常缩略图 + 一个 16px 图标（应被跳过），第 2 条没有图，
# 第 3 条缩略图是协议相对地址（//tse1...），以及一段「相关图片」的 murl JSON。
PAGE = """
<html><body><ol id="b_results">
<li class="b_algo">
  <h2><a href="https://example.com/a">秋季常见花卉图鉴</a></h2>
  <div class="b_attribution"><img width="16" height="16" src="https://www.bing.com/rp/icon.png"></div>
  <p>本文收录二十种秋季常见花卉，附实拍图片。</p>
  <img class="rms_img" width="180" height="120" src="https://tse1.mm.bing.net/th?id=OIP.aaa&amp;pid=Api">
</li>
<li class="b_algo">
  <h2><a href="https://example.com/b">养花入门</a></h2>
  <p>浇水、光照与换盆。</p>
</li>
<li class="b_algo">
  <h2><a href="https://example.com/c">花卉市场行情</a></h2>
  <p>本周价格。</p>
  <img src="//tse2.mm.bing.net/th?id=OIP.bbb&amp;pid=Api">
</li>
</ol>
<script>var rel={"murl&quot;:&quot;https://img.example.com/origin1.jpg&quot;,
"murl":"https://img.example.com/origin2.jpg"};</script>
</body></html>
"""

res = ws._parse_bing(PAGE, 5)

check("W1 结果条目仍能解析（title/url/snippet 三字段未被破坏）",
      len(res) == 3 and res[0]["title"] == "秋季常见花卉图鉴"
      and res[0]["url"] == "https://example.com/a"
      and "二十种" in res[0]["snippet"], f"n={len(res)}")
check("W2 每条结果恒带 image 字段（没有图就是空串，不是缺 key）",
      all("image" in r for r in res))
check("W3 取到结果块内的缩略图（并反转义 &amp;）",
      res[0]["image"] == "https://tse1.mm.bing.net/th?id=OIP.aaa&pid=Api",
      res[0]["image"])
check("W4 跳过 16px 图标，不把 Bing 的 UI 资源当正文图",
      "r.bing.com/rp/" not in res[0]["image"])
check("W5 无图条目的 image 是空串（宁可空，也不编造）",
      res[1]["image"] == "", repr(res[1].get("image")))
check("W6 协议相对地址补成 https",
      res[2]["image"] == "https://tse2.mm.bing.net/th?id=OIP.bbb&pid=Api",
      res[2]["image"])

page_imgs = ws._page_images(PAGE)
check("W7 页面级原图（murl 的 &quot; 与 \\\" 两种写法都认）",
      page_imgs == ["https://img.example.com/origin1.jpg",
                    "https://img.example.com/origin2.jpg"], str(page_imgs))

check("W8 data: 内联图与 Bing UI 静态资源一律丢弃",
      ws._abs_img("data:image/png;base64,AAAA") == ""
      and ws._abs_img("https://r.bing.com/rp/x.png") == ""
      and ws._abs_img("https://ok.example.com/a.jpg") == "https://ok.example.com/a.jpg")
check("W9 站内相对路径按被访问页 origin 补全（web_fetch 用）",
      ws._abs_img("/static/a.jpg", "https://blog.example.com/post/1") ==
      "https://blog.example.com/static/a.jpg")

FETCH_PAGE = """
<html><head><style>body{color:#000}</style></head><body>
<article><h1>标题</h1><p>正文第一段。</p>
<img src="/img/cover.jpg" width="640" height="480">
<img src="https://cdn.example.com/inline.png">
<img src="/img/dot.gif" width="1" height="1">
</article></body></html>
"""


def _run_fetch() -> dict:
    async def fake_get(url, timeout, *, follow_redirects=True):
        return FETCH_PAGE

    real_get, real_assert = ws._get, ws._assert_public_url
    ws._get = fake_get
    ws._assert_public_url = lambda u: None
    try:
        return asyncio.run(ws.run_fetch("https://blog.example.com/post/1"))
    finally:
        ws._get, ws._assert_public_url = real_get, real_assert


fetched = _run_fetch()
check("W10 web_fetch 返回正文图片（相对路径已补全，1px 像素图被剔除）",
      fetched["images"] == ["https://blog.example.com/img/cover.jpg",
                           "https://cdn.example.com/inline.png"], str(fetched["images"]))
check("W11 web_fetch 正文仍是纯文本（标签、样式、图片都不残留在 text 里）",
      "<" not in fetched["text"] and "color:#000" not in fetched["text"]
      and "正文第一段" in fetched["text"], fetched["text"][:60])
check("W12 web_fetch 仍返回既有字段（url/chars/text/truncated/elapsedMs 不回归）",
      {"url", "chars", "text", "truncated", "elapsedMs"} <= set(fetched))


def _run_search() -> dict:
    async def fake_get(url, timeout, *, follow_redirects=True):
        return PAGE

    real_get = ws._get
    ws._get = fake_get
    try:
        return asyncio.run(ws.run_search("秋季花卉", 6))
    finally:
        ws._get = real_get


searched = _run_search()
check("W13 web_search 返回值带 images / imageCount（工具结果整体形状）",
      searched.get("images") == ["https://img.example.com/origin1.jpg",
                                 "https://img.example.com/origin2.jpg"]
      and searched.get("imageCount") == 2, str(searched.get("images")))
check("W14 web_search 既有形状不回归（query/engine/count/results）",
      {"query", "engine", "count", "results"} <= set(searched)
      and searched["count"] == 3 and len(searched["results"]) == 3)

spec = str(ws.WEB_SEARCH_TOOL)
check("W15 工具描述告知模型「有图片地址、要用 ![名称](地址) 输出」",
      "图片地址" in spec and "![名称](地址)" in spec)
check("W16 web_fetch 工具描述同样说明 images",
      "images" in str(ws.WEB_FETCH_TOOL))

check("W17 抓图失败不影响正文返回（无图页面 images=[]，不抛错）",
      ws._html_images("<html><body><p>纯文字</p></body></html>") == [])

# W18–W22：2026-11-29 第二轮反馈。上一版字段齐全却恒空 —— 真实 b_algo 里
# 没有 <img>/murl。这里锁「图片专用入口」的解析、注册与失败降级。
IMAGE_PAGE = """
<html><body>
<a class="iusc" m="{&quot;t&quot;:&quot;大熊猫实拍&quot;,&quot;murl&quot;:&quot;https://img.example.com/panda.jpg&quot;,&quot;turl&quot;:&quot;https://ts1.mm.bing.net/th?id=OIP.aaa&amp;pid=15.1&quot;,&quot;purl&quot;:&quot;https://page.example.com/panda&quot;}"></a>
<a class="iusc" m="{bad json}"></a>
</body></html>
"""
img_parsed = ws._parse_bing_images(IMAGE_PAGE, 6)
check("W18 图片搜索页解析 HTML 转义 JSON（坏条目跳过，不整页失败）",
      len(img_parsed) == 1
      and img_parsed[0]["image"] == "https://ts1.mm.bing.net/th?id=OIP.aaa&pid=15.1"
      and img_parsed[0]["original"] == "https://img.example.com/panda.jpg"
      and img_parsed[0]["sourceUrl"] == "https://page.example.com/panda", str(img_parsed))


def _run_image_search() -> dict:
    async def fake_get(url, timeout, *, follow_redirects=True):
        return IMAGE_PAGE

    real_get = ws._get
    ws._get = fake_get
    try:
        return asyncio.run(ws.run_image_search("大熊猫 图片", 6))
    finally:
        ws._get = real_get


img_data = _run_image_search()
check("W19 web_image_search 返回可展示图 + 原图 + 出处，images 恒为可展示地址",
      img_data["imageCount"] == 1
      and img_data["images"] == [img_parsed[0]["image"]]
      and img_data["originals"] == [img_parsed[0]["original"]], str(img_data)[:120])
check("W20 web_image_search 已注册进内置工具（ToolClient 按 is_web_tool 分流）",
      ws.is_web_tool("web_image_search")
      and ws.WEB_IMAGE_SEARCH_TOOL["function"]["name"] == "web_image_search")
check("W21 工具描述明确「先展示缩略图、再标 sourceUrl」，不以防盗链原图充数",
      "sourceUrl" in str(ws.WEB_IMAGE_SEARCH_TOOL)
      and "original" in str(ws.WEB_IMAGE_SEARCH_TOOL))


def _run_search_with_images() -> dict:
    import re

    plain_web = re.sub(r"<script>.*?</script>", "", PAGE, flags=re.S)

    async def fake_get(url, timeout, *, follow_redirects=True):
        return IMAGE_PAGE if "/images/search" in url else plain_web

    real_get = ws._get
    ws._get = fake_get
    try:
        return asyncio.run(ws.run_search("大熊猫 图片", 6))
    finally:
        ws._get = real_get


with_img = _run_search_with_images()
check("W22 用户问图片时 web_search 自动补图，正文仍不失败",
      with_img["count"] == 3 and with_img["imageCount"] == 1
      and with_img["images"] == [img_parsed[0]["image"]], str(with_img.get("images")))

# W23–W24（docs/126 §4）：图片拼成 Markdown 后必须扛住完整清洗链。
# 旧版 scrub_think_text 的 URL 正则把 ![alt](url) 洗成 ![alt]，工具轮正文转
# 思考时图片在两端各丢一次。这里用真实解析结果拼串，跑真实清洗函数。
_img_md = "![大熊猫](%s)" % img_parsed[0]["image"]
_body_clean = strip_internal_jargon(_img_md)
_think_clean = scrub_think_text(_img_md)
check("W23 Bing 图片拼成 Markdown 后过正文/思考两条清洗链，URL 逐字存活",
      _body_clean == _img_md and _think_clean == _img_md,
      f"body={_body_clean!r} think={_think_clean!r}")
_multi = "正文\n" + _img_md + "\n![蜀锦](https://img.example.com/b.jpg)"
check("W24 多张图片过思考清洗后全部抽回（占位还原无泄漏）",
      extract_md_images(scrub_think_text(_multi)) ==
      [_img_md, "![蜀锦](https://img.example.com/b.jpg)"],
      str(extract_md_images(scrub_think_text(_multi))))

# =========================================================== R 段：最近记录刷新
check("R1 loadOaExtras 支持 force 参数（可强制重取会话列表）",
      "async function loadOaExtras(force)" in h)
check("R2 会话列表按 needConv 判断，而不是「非空即永久跳过」",
      "var needConv = force || !arr(state.conversations).length;" in h
      and "(needConv ? API.listConversations(true)" in h)
check("R3 拉取失败返回 null 而非 []（区分「没拿到」与「后端说没有」）",
      "API.listConversations(true).catch(function(){ return null; })" in h
      and "if(r[2] !== null && r[2] !== undefined){" in h)
check("R4 拿到新数据后立刻重绘抽屉（开着抽屉聊完也能看到新记录）",
      "if(typeof renderDrawer === 'function'){ try{ renderDrawer(); }catch(e){} }" in h)
check("R5 refreshShared 强制刷新会话列表（oaSend 收口走的正是它）",
      "await loadOaExtras(true);" in h)
check("R6 oaSend 的 finally 仍调用 refreshShared（收口链路未断）",
      "refreshShared();" in h and "S.busy = false;" in h)
check("R7 打开抽屉时后台对齐一次，失败静默（不弹「刷新会话失败」）",
      "oaReloadRecent(true);" in h and "async function oaReloadRecent(silent)" in h
      and "if(!silent) toast('刷新会话失败：" in h)
check("R8 置顶/重命名仍走后端重排（本地乐观更新后再对齐）",
      h.count("await oaReloadRecent();") >= 2)

run_service = (ROOT / "server" / "aios-chat" / "src" / "main" / "java" / "cn" / "aios"
               / "chat" / "service" / "RunService.java").read_text(encoding="utf-8")
check("R9 后端 msg_count 语义未被改动（建 run +1、落回答再 +1）",
      run_service.count('.setSql("msg_count = COALESCE(msg_count, 0) + 1")') == 2,
      f"count={run_service.count('.setSql(\"msg_count = COALESCE(msg_count, 0) + 1\")')}")

conv_service = (ROOT / "server" / "aios-chat" / "src" / "main" / "java" / "cn" / "aios"
                / "chat" / "service" / "ConversationService.java").read_text(encoding="utf-8")
check("R10 onlyAsked 过滤未被改动（空壳会话依旧不进最近列表）",
      "msg_count > 0" in conv_service)

# ------------------------------------------------------------------------ 汇总
bad = [n for n, ok, _ in results if not ok]
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"  ← {detail}" if (detail and not ok) else ""
    print(f"[{mark}] {name}{extra}")

print(f"\n{len(results) - len(bad)}/{len(results)} 通过")
if bad:
    print("失败项：" + "；".join(bad))
sys.exit(0 if not bad else 1)
