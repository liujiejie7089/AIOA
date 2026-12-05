# -*- coding: utf-8 -*-
"""联网检索多引擎改造（2026-12-05）。

用户反馈：「我用豆包搜索『给我推荐一个文旅AI agent2.0』，豆包能找到很多产品，
但我的不可以」。根因实测为 **Bing 对中文查询会「首字退化」**：

    「文旅大模型」     → 文心官网 / 文（汉语文字）_百度百科 / 文 wén - 漢典
    「文旅 Agent 2.0」 → 文（汉语文字）_百度百科 / 文 wén - 漢典
    「显生纪 游拍AI」   → 显_百度百科 / 显 xiǎn - 汉典

而百度同一查询第 1 条就是「第三届AI赋能青岛文旅发展大会暨文旅Agent2.0发布会」，
摘要里带出主办方「显生纪(青岛)人工智能科技有限公司」。

本文件锁住四件事，防止再退化：
1. 百度 PC 版解析：真实 URL 取 ``mu``（不是 ``baidu.com/link?url=`` 跳转）、
   摘要能兜底、站内块被过滤。
2. 百度移动版解析（PC 被回「百度安全验证」时的降级路径）：以 mu 为锚向后取窗口。
3. 多引擎并行取并集：单引擎失败不影响整次检索，两边都空才抛错。
4. 口语请求前缀被剥掉（「给我推荐一个文旅AI agent2.0」→「文旅AI agent2.0」）。
"""
from __future__ import annotations

import asyncio

import pytest

from aios_ai.tools import web_search as ws

# --------------------------------------------------------------------------- 夹具
# 真实形态摘录（2026-12-05 真机抓取后精简）：mu 是落地页，h3 里是跳转链接，
# 摘要被百度拆在 content-right 容器里，末尾还塞着页面内嵌 JSON 噪声。
BAIDU_PC_PAGE = """
<html><body>
<div class="result c-container xpath-log new-pmd" mu="https://www.dzwww.com/a.htm">
  <h3 class="t"><a href="http://www.baidu.com/link?url=ABC">AI赋能文旅迈入“智能体”时刻 文旅Agent2.0发布会启幕</a></h3>
  <div class="content-right">文旅Agent2.0发布会在青岛软件园举行，由显生纪(青岛)人工智能科技有限公司主办。</div>
</div>
<div class="result c-container" mu="https://udour.cn/b">
  <h3 class="t"><a href="http://www.baidu.com/link?url=DEF">游逗AI游 — 文旅大模型 · 全域智能体 Agent</a></h3>
  <div class="content-right">6天前</div>
  <span class="cos-line-clamp-2">北京游逗科技自研文旅大模型，撑起 AI 伴游全场景体验。</span>
</div>
<div class="result c-container" mu="https://image.baidu.com/search/index?tn=baiduimage">
  <h3 class="t"><a href="http://www.baidu.com/link?url=GHI">给我推荐一个文旅AI agent2.0 - 百度图片</a></h3>
  <div class="content-right">百度图片搜索入口，不是第三方资料。</div>
</div>
</body></html>
"""

# 移动版：mu 在 data-log 的单引号 JSON 里，h3 没有 href，摘要只能走纯文本兜底
BAIDU_M_PAGE = """
<html><body>
<div class="c-result result" data-log='{"fm":"alop","mu":"https://sd.ifeng.com/c/8yMo"}'>
  <div class="cosc-card-content"><div data-module="title">
    <h3 class="cosc-title"><span>智能体重构文旅获客转化 文旅Agent2.0将落地青岛</span></h3>
  </div>
  <div data-module="summary-multi-image">文旅Agent2.0以智能体为底层核心，打通景区引流、游客转化全链路。"}],"not_st</div>
  </div>
</div>
<div class="c-result result" data-log='{"mu":"https://mbd.baidu.com/newspage/data/x"}'>
  <h3 class="cosc-title">百度站内聚合页</h3>
  <div>站内聚合，不是第三方资料。</div>
</div>
</body></html>
"""

VERIFY_PAGE = "<html><head><title>百度安全验证</title></head><body></body></html>"


@pytest.fixture(autouse=True)
def _reset_baidu_throttle():
    """冷却状态是模块级全局量，测试之间必须复位，否则会互相污染。"""
    ws._baidu_state["cooldown_until"] = 0.0
    ws._baidu_state["last_ok"] = 0.0
    yield
    ws._baidu_state["cooldown_until"] = 0.0
    ws._baidu_state["last_ok"] = 0.0


# --------------------------------------------------------------------------- PC 解析
def test_parse_baidu_prefers_mu_over_redirect_link():
    rs = ws._parse_baidu(BAIDU_PC_PAGE, 10)
    assert rs, "应解析出条目"
    assert rs[0]["url"] == "https://www.dzwww.com/a.htm"
    assert "baidu.com/link" not in rs[0]["url"]


def test_parse_baidu_keeps_product_snippet():
    rs = ws._parse_baidu(BAIDU_PC_PAGE, 10)
    assert "显生纪" in rs[0]["snippet"]
    # 摘要容器只装了个日期（「6天前」）时必须走纯文本兜底
    assert "游逗科技" in rs[1]["snippet"]


def test_parse_baidu_snippet_has_no_json_noise():
    rs = ws._parse_baidu(BAIDU_PC_PAGE, 10)
    for r in rs:
        assert '","url":"' not in r["snippet"]
        assert "<a " not in r["snippet"]


def test_baidu_self_hosts_are_recognised():
    # 解析器本身不过滤（它只负责抽），过滤发生在 _search_once 的合并层 ——
    # 这里锁判定口径，合并层的过滤由 test_search_once_drops_baidu_self_blocks 锁。
    assert ws._is_baidu_self("https://image.baidu.com/search/index")
    assert ws._is_baidu_self("https://www.baidu.com/link?url=x")
    assert ws._is_baidu_self("https://mbd.baidu.com/newspage/data/x")
    assert not ws._is_baidu_self("https://www.dzwww.com/a.htm")


def test_search_once_drops_baidu_self_blocks(monkeypatch):
    _patch_engines(monkeypatch, baidu=ws._parse_baidu(BAIDU_PC_PAGE, 10), bing=None)
    data = asyncio.run(ws._search_once("文旅 Agent 2.0", 10))
    assert data["results"], "站内块被过滤后仍应有第三方结果"
    assert all("baidu.com" not in r["url"] for r in data["results"])


# --------------------------------------------------------------------------- 移动版解析
def test_parse_baidu_mobile_uses_mu_as_anchor():
    rs = ws._parse_baidu_mobile(BAIDU_M_PAGE, 10)
    assert rs, "移动版应解析出条目"
    assert rs[0]["url"] == "https://sd.ifeng.com/c/8yMo"
    assert "文旅Agent2.0" in rs[0]["title"]
    assert "智能体" in rs[0]["snippet"]
    assert '"}]' not in rs[0]["snippet"]          # JSON 尾巴被砍掉


def test_parse_baidu_mobile_filters_self_hosts():
    rs = ws._parse_baidu_mobile(BAIDU_M_PAGE, 10)
    assert all("mbd.baidu.com" not in r["url"] for r in rs)


# --------------------------------------------------------------------------- 多引擎
def _patch_engines(monkeypatch, *, baidu=None, bing=None, so360=None):
    async def fake_baidu(q, limit):
        if baidu is None:
            raise RuntimeError("百度失败")
        return "www.baidu.com", list(baidu), BAIDU_PC_PAGE

    async def fake_bing(q, limit):
        if bing is None:
            raise RuntimeError("Bing 失败")
        return "www.bing.com", list(bing), ""

    async def fake_360(q, limit):
        if so360 is None:
            raise RuntimeError("360 失败")
        return "www.so.com", list(so360), ""

    monkeypatch.setattr(ws, "_engine_baidu", fake_baidu)
    monkeypatch.setattr(ws, "_engine_bing", fake_bing)
    monkeypatch.setattr(ws, "_engine_360", fake_360)


def _r(title, url):
    return {"title": title, "url": url, "snippet": title, "image": ""}


def test_single_engine_failure_does_not_fail_search(monkeypatch):
    _patch_engines(monkeypatch, baidu=[_r("文旅Agent2.0发布会", "https://a.com/1")], bing=None,
                   so360=None)
    data = asyncio.run(ws._search_once("文旅 Agent 2.0", 6))
    assert data["count"] == 1
    assert data["engine"] == "www.baidu.com"
    # 其余引擎挂了不能被当成「网上没有」
    assert data["results"][0]["engine"] == "www.baidu.com"


def test_three_engines_merged_and_deduped(monkeypatch):
    _patch_engines(monkeypatch,
                   baidu=[_r("文旅Agent2.0发布会", "https://a.com/1")],
                   bing=[_r("文旅Agent2.0发布会", "https://a.com/1/"),
                         _r("游逗AI游", "https://b.com/2")],
                   so360=[_r("游拍AI", "https://c.com/3")])
    data = asyncio.run(ws._search_once("文旅 Agent 2.0", 6))
    urls = [r["url"] for r in data["results"]]
    assert len(urls) == len(set(urls)), "同一条不能重复"
    assert "https://b.com/2" in urls and "https://c.com/3" in urls
    assert set(data["engines"]) == {"www.baidu.com", "www.bing.com", "www.so.com"}


def test_360_alone_can_answer_when_others_blocked(monkeypatch):
    """百度冷却 + Bing 退化时，360 独撑也不能让整轮检索失败。"""
    _patch_engines(monkeypatch, baidu=None, bing=None,
                   so360=[_r("文旅Agent2.0发布会", "https://c.com/3")])
    data = asyncio.run(ws._search_once("文旅 Agent 2.0", 6))
    assert data["engine"] == "www.so.com"
    assert data["results"][0]["title"] == "文旅Agent2.0发布会"


def test_all_engines_fail_raises(monkeypatch):
    _patch_engines(monkeypatch, baidu=None, bing=None)
    with pytest.raises(RuntimeError):
        asyncio.run(ws._search_once("文旅 Agent 2.0", 6))


def test_baidu_verify_page_is_not_treated_as_no_result(monkeypatch):
    async def fake_get(url, timeout, *, follow_redirects=True, headers=None):
        return VERIFY_PAGE

    monkeypatch.setattr(ws, "_get", fake_get)
    with pytest.raises(RuntimeError) as exc:
        asyncio.run(ws._engine_baidu("文旅 Agent 2.0", 6))
    assert "安全验证" in str(exc.value)


def test_baidu_uses_full_navigation_headers(monkeypatch):
    seen = {}

    async def fake_get(url, timeout, *, follow_redirects=True, headers=None):
        seen["headers"] = headers or {}
        return BAIDU_PC_PAGE

    monkeypatch.setattr(ws, "_get", fake_get)
    asyncio.run(ws._engine_baidu("文旅 Agent 2.0", 6))
    # 只带 UA 会被回安全验证页（实测 2.6KB），必须带齐导航头
    for key in ("Referer", "Sec-Fetch-Mode", "Accept", "Accept-Language"):
        assert key in seen["headers"], f"缺 {key}"


# --------------------------------------------------------------------------- 口语前缀
@pytest.mark.parametrize("raw,expected", [
    ("给我推荐一个文旅AI agent2.0", "文旅AI agent2.0"),
    ("请帮我查一下就业政策", "就业政策"),
    ("介绍一下智慧文旅", "智慧文旅"),
    ("帮我找找非遗传承人", "非遗传承人"),
])
def test_strip_ask_prefix(raw, expected):
    assert ws._strip_ask_prefix(raw) == expected


def test_strip_ask_prefix_keeps_query_when_nothing_left():
    assert ws._strip_ask_prefix("推荐") == "推荐"
    assert ws._strip_ask_prefix("") == ""


def test_strip_ask_prefix_keeps_site_filter():
    assert ws._strip_ask_prefix("帮我查就业政策 site:gov.cn") == "就业政策 site:gov.cn"


def test_run_search_reports_raw_query(monkeypatch):
    _patch_engines(monkeypatch, baidu=[_r("文旅Agent2.0", "https://a.com/1")], bing=None)
    data = asyncio.run(ws.run_search("给我推荐一个文旅AI agent2.0", 6))
    assert data["rawQuery"] == "给我推荐一个文旅AI agent2.0"
    assert data["query"] == "文旅AI agent2.0"


# --------------------------------------------------------------------------- Bing 退化
DICT_RESULTS = [
    {"title": "文（汉语文字）_百度百科", "url": "https://baike.baidu.com/x", "snippet": "", "image": ""},
    {"title": "文 wén - 漢典", "url": "https://www.zdic.net/hans/%E6%96%87", "snippet": "", "image": ""},
    {"title": "文的意思与解释", "url": "https://www.hanyuguoxue.com/x", "snippet": "", "image": ""},
]
NORMAL_RESULTS = [
    {"title": "文旅Agent2.0发布会启幕", "url": "https://www.dzwww.com/a", "snippet": "", "image": ""},
    {"title": "游逗AI游 文旅大模型", "url": "https://udour.cn/b", "snippet": "", "image": ""},
]


def test_degraded_dictionary_results_are_detected():
    assert ws._looks_degraded(DICT_RESULTS)
    assert not ws._looks_degraded(NORMAL_RESULTS)


def test_bing_drops_degraded_page_and_falls_to_next_host(monkeypatch):
    pages = {"www.bing.com": "<html>degraded</html>", "cn.bing.com": "<html>ok</html>"}

    async def fake_get(url, timeout, *, follow_redirects=True, headers=None):
        return pages["www.bing.com"] if "www.bing.com" in url else pages["cn.bing.com"]

    def fake_parse(page, limit):
        return DICT_RESULTS if "degraded" in page else NORMAL_RESULTS

    monkeypatch.setattr(ws, "_get", fake_get)
    monkeypatch.setattr(ws, "_parse_bing", fake_parse)
    name, results, _ = asyncio.run(ws._engine_bing("文旅智能体", 6))
    assert name == "cn.bing.com"
    assert results == NORMAL_RESULTS


def test_bing_all_hosts_degraded_raises(monkeypatch):
    async def fake_get(url, timeout, *, follow_redirects=True, headers=None):
        return "<html>degraded</html>"

    monkeypatch.setattr(ws, "_get", fake_get)
    monkeypatch.setattr(ws, "_parse_bing", lambda page, limit: DICT_RESULTS)
    with pytest.raises(RuntimeError) as exc:
        asyncio.run(ws._engine_bing("文旅智能体", 6))
    assert "退化" in str(exc.value)


# --------------------------------------------------------------------------- 百度冷却
def test_baidu_enters_cooldown_after_verify_pages(monkeypatch):
    async def fake_get(url, timeout, *, follow_redirects=True, headers=None):
        return VERIFY_PAGE

    async def _no_sleep(_):
        return None

    monkeypatch.setattr(ws, "_get", fake_get)
    monkeypatch.setattr(ws.asyncio, "sleep", _no_sleep)
    with pytest.raises(RuntimeError):
        asyncio.run(ws._engine_baidu("文旅 Agent 2.0", 6))
    assert not ws._baidu_available()
    # 冷却期内不再白打请求
    with pytest.raises(RuntimeError) as exc:
        asyncio.run(ws._engine_baidu("文旅 Agent 2.0", 6))
    assert "冷却" in str(exc.value)


# --------------------------------------------------------------------------- 缩短重查
def test_shorten_never_produces_generic_single_word():
    cands = ws._shorten_queries("AI Agent 2.0 文旅 智慧旅游 平台 发布 site:gov.cn")
    assert cands, "应有候选"
    assert all("发布" not in c for c in cands), cands
    assert any("智慧旅游" in c for c in cands)


def test_shorten_keeps_tail_noun_for_long_sentence():
    # 用户整句提问：句末核心名词（新职业）必须仍是候选
    cands = ws._shorten_queries("介绍未来5年潜力大的3个新职业")
    assert any("新职业" in c for c in cands)


def test_retry_result_is_rejected_without_verdict_upgrade(monkeypatch):
    """max 分更高但判定等级没提升 ⇒ 不许替换原结果（泛词查询会骗到高分）。"""
    async def fake_once(q, limit):
        if q == "文旅智能体":
            return {"query": q, "results": [], "relevance": {"verdict": "irrelevant", "max": 0.05}}
        return {"query": q, "results": [], "relevance": {"verdict": "irrelevant", "max": 0.42}}

    monkeypatch.setattr(ws, "_search_once", fake_once)
    monkeypatch.setattr(ws, "_shorten_queries", lambda q: ["智慧旅游"])
    data = asyncio.run(ws.run_search("文旅智能体", 6))
    assert data["query"] == "文旅智能体"
    assert "rewrittenFrom" not in data


def test_retry_result_is_accepted_with_verdict_upgrade(monkeypatch):
    async def fake_once(q, limit):
        if q == "文旅智能体":
            return {"query": q, "results": [], "relevance": {"verdict": "irrelevant", "max": 0.05}}
        return {"query": q, "results": [], "relevance": {"verdict": "good", "max": 0.85}}

    monkeypatch.setattr(ws, "_search_once", fake_once)
    monkeypatch.setattr(ws, "_shorten_queries", lambda q: ["智慧旅游"])
    data = asyncio.run(ws.run_search("文旅智能体", 6))
    assert data["query"] == "智慧旅游"
    assert data["rewrittenFrom"] == "文旅智能体"
