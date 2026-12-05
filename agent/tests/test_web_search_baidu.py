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
    """冷却状态是模块级全局量，测试之间必须复位，否则会互相污染。

    缓存同理（2026-12-05 新增）：同 query 命中缓存会跳过全部引擎请求，
    不复位的话「先跑成功用例、再跑失败用例」会拿到上一次的结果 —— 假绿。
    """
    for st in (ws._baidu_state, ws._so360_state, ws._sogou_state):
        st["cooldown_until"] = 0.0
        st["last"] = 0.0
    ws.reset_search_cache()
    yield
    for st in (ws._baidu_state, ws._so360_state, ws._sogou_state):
        st["cooldown_until"] = 0.0
        st["last"] = 0.0
    ws.reset_search_cache()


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
def _patch_engines(monkeypatch, *, baidu=None, bing=None, so360=None, sogou=None):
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
    async def fake_sogou(q, limit):
        if sogou is None:
            raise RuntimeError("搜狗失败")
        return "www.sogou.com", list(sogou), ""

    monkeypatch.setattr(ws, "_engine_360", fake_360)
    monkeypatch.setattr(ws, "_engine_sogou", fake_sogou)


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
    assert "拆坏" in str(exc.value)


def test_bing_drops_zero_overlap_results(monkeypatch):
    """「最近有什么大模型发布」→ 返回李圣杰的歌：不是词典站，但与主题零交集。"""
    songs = [
        {"title": "最近（李圣杰2006年演唱的歌曲）", "url": "https://music.example.com/a",
         "snippet": "收录于专辑《关于你的歌》", "image": ""},
        {"title": "最近 - 李圣杰 - 单曲", "url": "https://music.example.com/b",
         "snippet": "网易云音乐", "image": ""},
    ]

    async def fake_get(url, timeout, *, follow_redirects=True, headers=None):
        return "<html>songs</html>"

    monkeypatch.setattr(ws, "_get", fake_get)
    monkeypatch.setattr(ws, "_parse_bing", lambda page, limit: songs)
    with pytest.raises(RuntimeError) as exc:
        asyncio.run(ws._engine_bing("最近有什么大模型发布", 6))
    assert "拆坏" in str(exc.value)


def test_looks_off_topic_only_when_zero_overlap():
    terms = ws._query_terms("最近有什么大模型发布")
    off = [{"title": "最近（李圣杰的歌）", "url": "https://a.com", "snippet": "专辑", "image": ""}]
    on = [{"title": "2026年大模型发布盘点", "url": "https://b.com", "snippet": "", "image": ""}]
    assert ws._looks_off_topic(off, terms)
    assert not ws._looks_off_topic(on, terms)


@pytest.mark.parametrize("raw,expected", [
    ("最近有什么大模型发布", "大模型发布"),
    ("最新有哪些AI编程助手", "AI编程助手"),
    ("2026年四川省非遗保护政策有哪些", "2026年四川省非遗保护政策有哪些"),   # 年份不动
])
def test_strip_time_prefix(raw, expected):
    assert ws._strip_ask_prefix(raw) == expected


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


# --------------------------------------------------------------------------- 打分缺陷修复
# 2026-12-05 用外部检索做基准逐题比对后发现：真正的答案被本系统判成 irrelevant。
#   「DeepSeek最新发布的模型是什么」→ deepseek.com 首页/App/GitHub 是正解，却拿 0.106 分；
#   「2025年中国旅游人次是多少」→ 「2025年国民经济和社会发展统计公报」是正解，却拿 0.181 分。

def test_brand_official_site_gets_floor_score():
    r = {"title": "DeepSeek | Into the Unknown", "url": "https://www.deepseek.com/",
         "snippet": "", "image": ""}
    out = ws._score_result(r, ["deepseek"], "", "DeepSeek最新发布的模型是什么")
    assert out["brandOfficial"] is True
    assert out["score"] >= 0.45, out["score"]      # 官网必须过 good 线


def test_non_brand_host_gets_no_brand_bonus():
    r = {"title": "某第三方评测", "url": "https://example.com/a", "snippet": "", "image": ""}
    out = ws._score_result(r, ["deepseek"], "", "DeepSeek最新发布的模型是什么")
    assert out["brandOfficial"] is False
    assert out["score"] < 0.45


def test_authority_answer_document_gets_bonus():
    """统计公报这类「答案容器」标题不含主题词，但正文有答案。"""
    r = {"title": "中华人民共和国2025年国民经济和社会发展统计公报",
         "url": "https://www.stats.gov.cn/a.htm", "snippet": "全年国内旅游人次 56 亿。",
         "image": ""}
    out = ws._score_result(r, ws._query_terms("2025年中国旅游人次是多少"), "",
                           "2025年中国旅游人次是多少")
    assert out["authority"] is True
    assert out["score"] >= 0.2, out["score"]       # 至少不再判 irrelevant


def test_generic_terms_do_not_dilute_scoring():
    """泛词（发布/平台/方案…）出现在任何结果里，不该占分母稀释覆盖率。"""
    terms = ws._query_terms("DeepSeek最新发布的模型是什么")
    assert "发布" not in terms
    assert "deepseek" in terms


def test_score_never_exceeds_one():
    r = {"title": "统计公报 DeepSeek 更新日志", "url": "https://www.deepseek.com/news",
         "snippet": "统计公报 更新日志", "image": ""}
    out = ws._score_result(r, ["deepseek"], "", "DeepSeek 统计公报 更新日志")
    assert out["score"] <= 1.0


# --------------------------------------------------------------------------- 站内搜索镜像页
# 2026-12-05 批量对比：「2026年有哪些主流的AI编程助手」首条是
# 「2026年有哪些主流的ai编程助手-短视频大全-高清在线观看」与「…_360图片」——
# 标题就是查询原文，覆盖率满分拿 0.85，点进去却是站内搜索结果页。

def test_mirror_pages_are_demoted():
    q = "2026年有哪些主流的AI编程助手"
    for r in [
        {"title": "2026年有哪些主流的ai编程助手-短视频大全-高清在线观看",
         "url": "https://haokan.baidu.com/v?pd=x", "snippet": "", "image": ""},
        {"title": "2026年有哪些主流的ai编程助手_360图片",
         "url": "https://image.so.com/i?q=x", "snippet": "", "image": ""},
        {"title": "2026年有哪些主流的AI编程助手",          # SEO 页：标题=查询原文
         "url": "https://www.example-farm.com/a", "snippet": "", "image": ""},
    ]:
        out = ws._score_result(r, ws._query_terms(q), "", q)
        assert out["mirrorPage"] is True, r["url"]
        assert out["score"] < 0.45, (r["url"], out["score"])


def test_real_result_is_not_treated_as_mirror():
    q = "2026年有哪些主流的AI编程助手"
    r = {"title": "2026年AI编程助手横评：Cursor、CodeBuddy、Copilot 对比",
         "url": "https://www.example.com/a", "snippet": "八款工具实测", "image": ""}
    out = ws._score_result(r, ws._query_terms(q), "", q)
    assert out["mirrorPage"] is False


def test_authority_page_titled_like_query_is_not_demoted():
    """权威站/品牌官网标题恰好含查询原文时不能降权（那是真答案）。"""
    q = "DeepSeek最新发布的模型是什么"
    r = {"title": "DeepSeek最新发布的模型是什么", "url": "https://www.deepseek.com/news",
         "snippet": "", "image": ""}
    out = ws._score_result(r, ws._query_terms(q), "", q)
    assert out["mirrorPage"] is False
    assert out["score"] >= 0.45


# --------------------------------------------------------------------------- 搜狗（第四引擎）
SOGOU_PAGE = """
<html><body>
<div class="vrwrap">
  <h3 class="vr-title"><a href="/link?url=ABC" data-url="https://cnews.chinadaily.com.cn/a.htm">
    讯飞文旅亮相数字文化分论坛：AI智能体+运营</a></h3>
  <div class="space-txt">在提升文旅服务信用方面，智能体依托信用保障模式降低消费门槛。</div>
</div>
<div class="vrwrap">
  <h3 class="vr-title"><a href="/link?url=DEF">搭建城市级文旅智能体 推动全域智慧旅游</a></h3>
  <div class="space-txt">城市级文旅智能体匹配新一代文旅消费核心诉求。</div>
</div>
</body></html>
"""


def test_parse_sogou_prefers_data_url():
    rs = ws._parse_sogou(SOGOU_PAGE, 10)
    assert rs, "应解析出条目"
    assert rs[0]["url"] == "https://cnews.chinadaily.com.cn/a.htm"
    assert "/link?url=" not in rs[0]["url"]
    assert "信用保障" in rs[0]["snippet"]


def test_parse_sogou_skips_blocks_without_real_url():
    rs = ws._parse_sogou(SOGOU_PAGE, 10)
    assert all(r["url"].startswith("http") for r in rs)
    assert len(rs) == 1          # 第二块没有 data-url，不能给模型跳转链接


def test_four_engines_merged(monkeypatch):
    _patch_engines(monkeypatch,
                   baidu=[_r("A", "https://a.com/1")],
                   bing=[_r("B", "https://b.com/2")],
                   so360=[_r("C", "https://c.com/3")],
                   sogou=[_r("D", "https://d.com/4")])
    data = asyncio.run(ws._search_once("文旅智能体", 8))
    assert set(data["engines"]) == {"www.baidu.com", "www.bing.com",
                                    "www.so.com", "www.sogou.com"}
    assert len(data["results"]) == 4


def test_sogou_alone_can_answer(monkeypatch):
    _patch_engines(monkeypatch, baidu=None, bing=None, so360=None,
                   sogou=[_r("讯飞文旅智能体", "https://d.com/4")])
    data = asyncio.run(ws._search_once("文旅智能体", 8))
    assert data["engine"] == "www.sogou.com"
    assert data["results"][0]["title"] == "讯飞文旅智能体"


# --------------------------------------------------------------------------- 结果缓存
# 为什么需要：国内引擎按请求密度反爬。2026-12-05 实测本机累计几百次请求后
# 百度/360/搜狗同时返回 302 验证码页，答案质量从「查到显生纪/游拍AI」掉到「未检索到」。
# 生产环境多用户共享一个出口 IP，密度只会更高 —— 缓存是不换 IP 就能降密度的唯一手段。
def _counting_engines(monkeypatch, results):
    """打桩四个引擎并统计实际被调用的次数。"""
    calls = {"n": 0}

    async def _mk(name, rs):
        async def _fn(q, limit):
            calls["n"] += 1
            return name, list(rs or []), ""
        return _fn

    async def _baidu(q, limit):
        calls["n"] += 1
        return "www.baidu.com", list(results or []), ""

    async def _empty(q, limit):
        calls["n"] += 1
        return "www.bing.com", [], ""

    monkeypatch.setattr(ws, "_engine_baidu", _baidu)
    monkeypatch.setattr(ws, "_engine_bing", _empty)
    monkeypatch.setattr(ws, "_engine_360", _empty)
    monkeypatch.setattr(ws, "_engine_sogou", _empty)
    return calls


def test_cache_hit_skips_all_engine_requests(monkeypatch):
    calls = _counting_engines(monkeypatch, [_r("文旅智能体平台方案", "https://a.com/1")])
    first = asyncio.run(ws._search_once("文旅智能体", 8))
    assert first["cached"] is False
    n_after_first = calls["n"]
    assert n_after_first == 4, "首次必须真的打四个引擎"

    second = asyncio.run(ws._search_once("文旅智能体", 8))
    assert second["cached"] is True
    assert calls["n"] == n_after_first, "命中缓存后不得再打任何引擎请求"
    assert second["results"][0]["title"] == first["results"][0]["title"]


def test_cache_is_deep_copied_so_callers_cannot_poison_it(monkeypatch):
    calls = _counting_engines(monkeypatch, [_r("文旅智能体平台方案", "https://a.com/1")])
    first = asyncio.run(ws._search_once("文旅智能体", 8))
    first["results"][0]["title"] = "被调用方改坏了"
    first["results"].clear()

    second = asyncio.run(ws._search_once("文旅智能体", 8))
    assert second["results"], "调用方清空自己的返回体不能影响缓存"
    assert second["results"][0]["title"] == "文旅智能体平台方案"


def test_cache_key_includes_limit(monkeypatch):
    calls = _counting_engines(monkeypatch, [_r("文旅智能体平台方案", "https://a.com/1")])
    asyncio.run(ws._search_once("文旅智能体", 8))
    n = calls["n"]
    asyncio.run(ws._search_once("文旅智能体", 16))
    assert calls["n"] > n, "limit 不同属于不同请求，必须重新打引擎"


def test_cache_key_is_case_insensitive(monkeypatch):
    calls = _counting_engines(monkeypatch, [_r("文旅智能体平台方案", "https://a.com/1")])
    asyncio.run(ws._search_once("文旅智能体", 8))
    n = calls["n"]
    asyncio.run(ws._search_once("文旅智能体", 8))
    assert calls["n"] == n
    asyncio.run(ws._search_once("  文旅智能体  ", 8))
    assert calls["n"] == n, "首尾空白与大小写不该让缓存失效"


def test_irrelevant_result_is_not_cached(monkeypatch):
    """跑题结果正是「这一轮没查到」，下一轮该重打（换 IP / 过了冷却期）。"""
    calls = _counting_engines(monkeypatch, [_r("完全不相干的标题", "https://a.com/1")])
    first = asyncio.run(ws._search_once("文旅智能体", 8))
    assert first["relevance"]["verdict"] == "irrelevant"
    n = calls["n"]
    asyncio.run(ws._search_once("文旅智能体", 8))
    assert calls["n"] > n, "irrelevant 不得进缓存"


def test_cache_expires_after_ttl(monkeypatch):
    calls = _counting_engines(monkeypatch, [_r("文旅智能体平台方案", "https://a.com/1")])
    asyncio.run(ws._search_once("文旅智能体", 8))
    n = calls["n"]
    real_time = ws.time.time
    monkeypatch.setattr(ws.time, "time", lambda: real_time() + ws._SEARCH_CACHE_TTL + 1)
    asyncio.run(ws._search_once("文旅智能体", 8))
    assert calls["n"] > n, "超过 TTL 必须重新检索"


def test_cache_evicts_oldest_beyond_max(monkeypatch):
    monkeypatch.setattr(ws, "_SEARCH_CACHE_MAX", 2)
    calls = _counting_engines(monkeypatch, [_r("文旅智能体平台方案", "https://a.com/1")])
    for q in ("文旅智能体甲", "文旅智能体乙", "文旅智能体丙"):
        asyncio.run(ws._search_once(q, 8))
    assert len(ws._search_cache) <= 2, "LRU 上限必须生效，不能无限增长"
    n = calls["n"]
    asyncio.run(ws._search_once("文旅智能体甲", 8))
    assert calls["n"] > n, "被淘汰的条目必须重新检索"


def test_cache_failure_is_never_cached(monkeypatch):
    """异常不能进缓存，否则一次反爬会毒化整个 TTL。"""
    async def _boom(q, limit):
        raise RuntimeError("反爬拦截")
    for fn in ("_engine_baidu", "_engine_bing", "_engine_360", "_engine_sogou"):
        monkeypatch.setattr(ws, fn, _boom)
    with pytest.raises(RuntimeError):
        asyncio.run(ws._search_once("文旅智能体", 8))
    assert not ws._search_cache, "失败不得写入缓存"


# --------------------------------------------------------------------------- 来源等级
# 2026-12-05 用户要求：来源优先级 1 政府 > 2 协会/白皮书 > 3 主流媒体 > 4 企业官网
# > 5 百科 > 6 自媒体/转载；每条事实都要标等级；百科与企业稿不得作唯一权威证据。
def _lv(url, title="标题", snippet=""):
    r = {"url": url, "title": title, "snippet": snippet}
    return ws._source_level(r)


def test_level1_government():
    assert _lv("https://www.mohrss.gov.cn/xxgk/2026.html")[0] == 1
    assert _lv("https://www.gov.cn/zhengce/1.htm")[0] == 1


def test_level2_association_and_research():
    assert _lv("https://www.caict.ac.cn/report/1.html")[0] == 2
    assert _lv("https://www.china-xxx.org.cn/news/1.html")[0] == 2


def test_level3_mainstream_media():
    assert _lv("https://www.xinhuanet.com/politics/1.htm")[0] == 3
    assert _lv("https://www.thepaper.cn/newsDetail_1.html")[0] == 3


def test_level5_encyclopedia_never_authoritative():
    assert _lv("https://baike.baidu.com/item/文旅")[0] == 5
    assert _lv("https://zh.wikipedia.org/wiki/文旅")[0] == 5


def test_level6_self_media_and_aggregator():
    assert _lv("https://baijiahao.baidu.com/s?id=1")[0] == 6
    assert _lv("https://mp.weixin.qq.com/s/abc")[0] == 6
    assert _lv("https://www.163.com/dy/article/1.html")[0] == 6


def test_level4_brand_official_site():
    r = {"url": "https://www.deepseek.com/news", "title": "DeepSeek", "snippet": ""}
    assert ws._source_level(r, brand="deepseek")[0] == 4


def test_reprint_downgrades_mainstream_media_to_level6():
    """主流媒体转载别人的稿子仍是二手来源：降级并标 reprint，供模型声明「未核验原文」。"""
    level, reprint = _lv("https://www.thepaper.cn/newsDetail_1.html",
                         title="转载：某某报告发布", snippet="来源：某网")
    assert level == 6, "转载必须降级"
    assert reprint is True


def test_reprint_flag_on_government_page_keeps_level1():
    """政府站上的转载标记不影响等级（域名本身就是权威），但仍标 reprint 提醒核验。"""
    level, reprint = _lv("https://www.gov.cn/a.htm", title="转载自某报")
    assert level == 1
    assert reprint is True


def test_unknown_host_defaults_to_lowest_level():
    """未知站点一律 L6 —— 保守方向：宁可声明证据不足，也不把来路不明当权威。"""
    assert _lv("https://some-random-site.xyz/a")[0] == 6


def test_score_result_carries_level_fields():
    r = {"url": "https://www.gov.cn/zhengce/1.htm", "title": "2026年就业政策", "snippet": "政策"}
    out = ws._score_result(r, ["就业", "政策"], "", "2026年就业政策")
    assert out["sourceLevel"] == 1
    assert out["sourceLevelName"] == "政府官网正式发文"
    assert out["reprint"] is False


def test_judge_flags_only_weak_evidence():
    scored = [ws._score_result({"url": "https://baike.baidu.com/item/a", "title": "文旅AI",
                                "snippet": "文旅"}, ["文旅"], "", "文旅AI"),
              ws._score_result({"url": "https://baijiahao.baidu.com/s?id=1", "title": "文旅AI",
                                "snippet": "文旅"}, ["文旅"], "", "文旅AI")]
    v = ws._judge(scored)
    assert v["bestLevel"] == 5
    assert v["onlyWeakEvidence"] is True, "只有百科/自媒体时必须标记证据等级不足"
    assert "无权威来源" in v["advice"]


def test_judge_flags_needs_original_check_when_reprints_present():
    scored = [ws._score_result({"url": "https://www.thepaper.cn/a.html",
                                "title": "转载：2026年就业政策", "snippet": "来源：某网"},
                               ["就业", "政策"], "", "就业政策")]
    v = ws._judge(scored)
    assert v["reprintCount"] == 1
    assert v["needsOriginalCheck"] is True, "有转载条目时必须提示抓原文核验"
    assert "web_fetch" in v["advice"]


def test_judge_empty_marks_weak():
    v = ws._judge([])
    assert v["onlyWeakEvidence"] is True
    assert v["bestLevel"] == 6


# --------------------------------------------------------------------------- 官方定向检索
def test_official_queries_triggered_for_policy_questions():
    cands = ws._official_queries("2026年 就业政策 补贴")
    assert cands, "政策类问题必须自动补 site 定向检索"
    assert len(cands) <= ws._MAX_OFFICIAL_ROUNDS
    assert any("site:gov.cn" in c for c in cands)
    assert all("补贴" in c or "就业政策" in c for c in cands), "主体必须保留主题词"


def test_official_queries_not_triggered_for_product_questions():
    """给产品查询硬加 site:gov.cn 会把真正发布产品的企业页全挡掉（既有血泪）。"""
    assert ws._official_queries("给我推荐一个文旅AI agent2.0") == []


def test_official_queries_skip_when_site_already_given():
    assert ws._official_queries("就业政策 site:gov.cn") == []


def test_official_queries_drop_generic_terms():
    cands = ws._official_queries("行业 报告 平台")
    # 三个词全是泛词 → 主体为空 → 不生成定向查询（泛词单独检索必然跑题）
    assert cands == []


def test_official_search_replaces_when_level_improves(monkeypatch):
    calls = {"n": 0}

    async def _weak(q, limit):
        calls["n"] += 1
        if "site:" in q:
            return "www.baidu.com", [{"url": "https://www.gov.cn/a.htm",
                                      "title": "2026年就业政策通知", "snippet": "就业政策"}], ""
        return "www.baidu.com", [{"url": "https://baijiahao.baidu.com/s?id=1",
                                  "title": "2026年就业政策", "snippet": "就业政策"}], ""

    async def _empty(q, limit):
        return "www.bing.com", [], ""

    monkeypatch.setattr(ws, "_engine_baidu", _weak)
    monkeypatch.setattr(ws, "_engine_bing", _empty)
    monkeypatch.setattr(ws, "_engine_360", _empty)
    monkeypatch.setattr(ws, "_engine_sogou", _empty)

    data = asyncio.run(ws.run_search("2026年就业政策补贴", 6))
    assert data["relevance"]["bestLevel"] == 1, "定向检索找到政府原文后必须替换"
    assert data.get("officialSearch", {}).get("improved") is True


def test_official_search_marks_failure_when_no_better_source(monkeypatch):
    async def _only_self_media(q, limit):
        return "www.baidu.com", [{"url": "https://baijiahao.baidu.com/s?id=1",
                                  "title": "2026年就业政策", "snippet": "就业政策"}], ""

    async def _empty(q, limit):
        return "www.bing.com", [], ""

    for fn in ("_engine_baidu", "_engine_bing", "_engine_360", "_engine_sogou"):
        monkeypatch.setattr(ws, fn, _only_self_media if fn == "_engine_baidu" else _empty)

    data = asyncio.run(ws.run_search("2026年就业政策补贴", 6))
    os_ = data.get("officialSearch") or {}
    assert os_.get("improved") is False, "定向检索没找到权威原文时必须留下标记"
    assert "未找到" in (os_.get("note") or "")


# ------------------------------------------------------------------ 来源等级参与排序
# 真机实测（2026-12-05）：只按相关性分数排序时「L6 自媒体 0.76」会排在
# 「L1 政府原文 0.67」前面，模型从上往下读就先吃到二手稿。
def test_rank_key_puts_authoritative_source_above_higher_scoring_self_media():
    gov = {"score": 0.67, "sourceLevel": 1}
    self_media = {"score": 0.76, "sourceLevel": 6}
    assert ws._rank_key(gov) > ws._rank_key(self_media), \
        "来源等级必须参与排序：L1 政府原文要压过分数更高的 L6 自媒体"


def test_rank_key_does_not_lift_off_topic_results():
    """跑题结果（score=0）不得因为来源权威而被抬起来。"""
    assert ws._rank_key({"score": 0.0, "sourceLevel": 1}) == 0.0


def test_rank_key_does_not_change_score_field():
    """等级加权只影响排序键，绝不能改 score —— score 参与 good/weak/irrelevant 判定，
    压低它会让 borderline 查询掉到 irrelevant ⇒ 触发缩短重查 ⇒ 把够用的结果整个换掉。"""
    r = {"url": "https://baijiahao.baidu.com/s?id=1", "title": "就业政策", "snippet": "就业政策"}
    scored = ws._score_result(r, ws._query_terms("就业政策"), "")
    before = scored["score"]
    ws._rank_key(scored)
    assert scored["score"] == before


def test_run_search_orders_by_level_aware_rank(monkeypatch):
    async def _mixed(q, limit):
        return "www.baidu.com", [
            {"url": "https://baijiahao.baidu.com/s?id=1",
             "title": "2026年就业政策 就业政策 就业政策", "snippet": "就业政策 就业政策"},
            {"url": "https://www.gov.cn/a.htm",
             "title": "2026年就业政策通知", "snippet": "就业政策"},
        ], ""

    async def _empty(q, limit):
        return "www.bing.com", [], ""

    for fn in ("_engine_baidu", "_engine_bing", "_engine_360", "_engine_sogou"):
        monkeypatch.setattr(ws, fn, _mixed if fn == "_engine_baidu" else _empty)

    data = asyncio.run(ws.run_search("2026年就业政策", 6))
    assert data["results"][0]["sourceLevel"] == 1, "政府原文必须排在自媒体前面"
