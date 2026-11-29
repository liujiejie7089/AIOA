# -*- coding: utf-8 -*-
"""联网检索的图片字段（2026-11-29 反馈：「搜索网络图片时无法返回图片信息」）。

缺陷本体：``run_search`` 只回 ``{title,url,snippet}``、``run_fetch`` 又用 ``_TAG``
把整页标签剥干净，**全链路没有任何图片字段**。提示词早就要求「带图必须写
``![名称](地址)``」，但模型手里从来没有地址 —— 于是只能回「图片地址已随接口返回」。

这里锁三件事，防止再退化：
1. 有图就把地址带出来（含 ``&amp;`` 反转义、``//`` 补协议、相对路径补 origin）
2. 没图就是空串 / 空列表，**绝不编造**（字段恒存在，模型不用判断 key 在不在）
3. 抓图失败不能影响正文：``web_fetch`` 的主体职责仍是「读出正文」
"""
from __future__ import annotations

import asyncio

import pytest

from aios_ai.tools import web_search as ws

BING_PAGE = """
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
<script>var rel={"murl&quot;:&quot;https://img.example.com/origin1.jpg&quot;};</script>
</body></html>
"""


def test_parse_bing_keeps_three_fields_and_adds_image():
    out = ws._parse_bing(BING_PAGE, 5)
    assert len(out) == 3
    assert out[0]["title"] == "秋季常见花卉图鉴"
    assert out[0]["url"] == "https://example.com/a"
    assert "二十种" in out[0]["snippet"]
    # 字段恒存在：没有图是空串，不是缺 key
    assert all("image" in r for r in out)


def test_parse_bing_picks_content_image_and_skips_icon():
    out = ws._parse_bing(BING_PAGE, 5)
    assert out[0]["image"] == "https://tse1.mm.bing.net/th?id=OIP.aaa&pid=Api"
    assert "r.bing.com/rp/" not in out[0]["image"]
    # 无图条目：空串，绝不编造
    assert out[1]["image"] == ""


def test_parse_bing_resolves_protocol_relative_image():
    out = ws._parse_bing(BING_PAGE, 5)
    assert out[2]["image"] == "https://tse2.mm.bing.net/th?id=OIP.bbb&pid=Api"


def test_page_images_reads_murl_original():
    assert ws._page_images(BING_PAGE) == ["https://img.example.com/origin1.jpg"]


def test_abs_img_rejects_inline_and_ui_assets():
    assert ws._abs_img("data:image/png;base64,AAAA") == ""
    assert ws._abs_img("https://r.bing.com/rp/x.png") == ""
    assert ws._abs_img("https://ok.example.com/a.jpg") == "https://ok.example.com/a.jpg"
    assert ws._abs_img("/static/a.jpg", "https://blog.example.com/p/1") == \
        "https://blog.example.com/static/a.jpg"


def test_html_images_drops_tracking_pixel():
    page = ('<img src="/img/cover.jpg" width="640" height="480">'
            '<img src="https://cdn.example.com/inline.png">'
            '<img src="/img/dot.gif" width="1" height="1">')
    assert ws._html_images(page, "https://blog.example.com/post/1") == [
        "https://blog.example.com/img/cover.jpg",
        "https://cdn.example.com/inline.png",
    ]


def test_run_fetch_returns_images_but_text_stays_plain(monkeypatch):
    page = ("<html><head><style>body{color:#000}</style></head><body>"
            "<article><h1>标题</h1><p>正文第一段。</p>"
            '<img src="/img/cover.jpg" width="640" height="480"></article></body></html>')

    async def fake_get(url, timeout, *, follow_redirects=True):
        return page

    monkeypatch.setattr(ws, "_get", fake_get)
    monkeypatch.setattr(ws, "_assert_public_url", lambda u: None)
    data = asyncio.run(ws.run_fetch("https://blog.example.com/post/1"))

    assert data["images"] == ["https://blog.example.com/img/cover.jpg"]
    assert data["imageCount"] == 1
    # 正文仍是纯文本：标签、样式、图片都不残留
    assert "<" not in data["text"] and "color:#000" not in data["text"]
    assert "正文第一段" in data["text"]
    assert {"url", "chars", "text", "truncated", "elapsedMs"} <= set(data)


def test_run_fetch_without_images_is_not_a_failure(monkeypatch):
    async def fake_get(url, timeout, *, follow_redirects=True):
        return "<html><body><p>纯文字页面</p></body></html>"

    monkeypatch.setattr(ws, "_get", fake_get)
    monkeypatch.setattr(ws, "_assert_public_url", lambda u: None)
    data = asyncio.run(ws.run_fetch("https://blog.example.com/plain"))
    assert data["images"] == [] and data["imageCount"] == 0
    assert "纯文字页面" in data["text"]


def test_run_search_returns_images_key(monkeypatch):
    async def fake_get(url, timeout, *, follow_redirects=True):
        return BING_PAGE

    monkeypatch.setattr(ws, "_get", fake_get)
    data = asyncio.run(ws.run_search("秋季花卉", 6))
    assert {"query", "engine", "count", "results", "images", "imageCount"} <= set(data)
    assert data["count"] == 3
    assert data["images"] == ["https://img.example.com/origin1.jpg"]


def test_tool_specs_tell_model_to_emit_markdown_images():
    assert "图片地址" in str(ws.WEB_SEARCH_TOOL)
    assert "![名称](地址)" in str(ws.WEB_SEARCH_TOOL)
    assert "images" in str(ws.WEB_FETCH_TOOL)


@pytest.mark.parametrize("bad", ["", "data:image/gif;base64,AA", "javascript:alert(1)"])
def test_abs_img_returns_empty_for_unusable_src(bad):
    assert ws._abs_img(bad) == ""


def test_prompt_tells_model_both_kinds_of_image_paths():
    """网上图（http）与 AI 生成图（平台相对路径）都要能输出，不能只认一种。"""
    from aios_ai.prompt import answer

    rules = "\n".join(answer.rules())
    assert "图片必须真的放出来" in rules
    assert "/api/files" in rules          # 站内相对路径（生成图/落盘图）
    assert "相对路径" in rules
    assert "没有取到图片" in rules         # 拿不到就明说，不许编地址
