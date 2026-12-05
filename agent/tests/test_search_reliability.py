# -*- coding: utf-8 -*-
"""联网检索可靠性改造（2026-12-05 用户反馈「回答效果一般且找不到答案」）。

锁四件事，防止再退化：
1. ``site:`` 站点限定能被解析并回显（siteFilter），且不把 site 词算进相关性词项。
2. 每条结果都带 score / authority / matchedTerms，顶层 relevance 给 verdict + advice；
   跑题结果必须判 irrelevant，权威站点只在**有命中**时才加成。
3. ``top_k`` 能拿到更多候选（与 count 并存取较大者），且按 score 降序返回。
4. Agent 循环的搜索轮次上限（最多 3 轮）：到限后撤工具 + 拦调用，且拦下时回注的是
   「已达上限」文案而不是空结果（空结果会被模型当成「网上查不到」而拒答）。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from aios_ai.tools import web_search as ws
from aios_ai.tools.client import MAX_SEARCH_ROUNDS

# 问「就业政策」却返回节假日安排 —— 真实发生过的跑题形态（2026-10-30 实测）
OFF_TOPIC_PAGE = """
<html><body><ol id="b_results">
<li class="b_algo">
  <h2><a href="https://example.com/a">2026年节假日安排</a></h2>
  <p>国务院办公厅关于2026年部分节假日安排的通知。</p>
</li>
</ol></body></html>
"""

ON_TOPIC_PAGE = """
<html><body><ol id="b_results">
<li class="b_algo">
  <h2><a href="https://www.mohrss.gov.cn/a">2026年就业政策与补贴措施</a></h2>
  <p>人力资源社会保障部发布2026年就业政策，重点支持高校毕业生就业补贴。</p>
</li>
<li class="b_algo">
  <h2><a href="https://bbs.example.com/b">就业政策讨论贴</a></h2>
  <p>大家说说今年的就业政策怎么样。</p>
</li>
</ol></body></html>
"""


# ------------------------------------------------------------------ site: 解析

def test_split_site_extracts_host_and_cleans_query():
    q, site = ws._split_site("2026年 就业政策 site:gov.cn")
    assert site == "gov.cn"
    assert "site:" not in q and "就业政策" in q


def test_split_site_handles_scheme_and_path():
    q, site = ws._split_site("就业 site:https://www.mohrss.gov.cn/xxgk")
    assert site == "www.mohrss.gov.cn"
    assert "site:" not in q


def test_split_site_without_site_returns_empty():
    q, site = ws._split_site("2026年 就业政策")
    assert site == "" and q == "2026年 就业政策"


def test_site_token_not_counted_as_relevance_term():
    terms = ws._query_terms("就业政策 site:gov.cn")
    assert not any("site" in t or "gov" in t for t in terms)


# ------------------------------------------------------------------ 相关性打分

def test_query_terms_drops_stopwords_and_dedups():
    terms = ws._query_terms("请问一下最新的就业政策")
    assert "一下" not in terms and "最新" not in terms and "请问" not in terms
    assert "就业" in terms and "政策" in terms
    assert len(terms) == len(set(terms))


def test_off_topic_result_is_scored_irrelevant():
    terms = ws._query_terms("2026年 就业政策 补贴")
    scored = [ws._score_result(r, terms, "") for r in ws._parse_bing(OFF_TOPIC_PAGE, 6)]
    verdict = ws._judge(scored)
    assert verdict["verdict"] == "irrelevant"
    # 判跑题时必须给出「改写重查」的指引，而不是让模型据此拒答
    assert "重查" in verdict["advice"]
    assert "网上没有" in verdict["advice"]


def test_on_topic_authoritative_result_scores_good():
    terms = ws._query_terms("2026年 就业政策 补贴")
    scored = [ws._score_result(r, terms, "") for r in ws._parse_bing(ON_TOPIC_PAGE, 6)]
    verdict = ws._judge(scored)
    assert verdict["verdict"] == "good"
    gov = next(r for r in scored if "mohrss.gov.cn" in r["url"])
    bbs = next(r for r in scored if "bbs.example.com" in r["url"])
    assert gov["authority"] is True and bbs["authority"] is False
    assert gov["score"] > bbs["score"]
    assert gov["matchedTerms"]


def test_authority_bonus_requires_keyword_hit():
    """权威站点上的无关页面不得因为 gov.cn 就拿高分。"""
    terms = ws._query_terms("就业政策")
    page = ('<li class="b_algo"><h2><a href="https://www.gov.cn/x">节假日安排</a></h2>'
            '<p>放假通知。</p></li>')
    scored = [ws._score_result(r, terms, "") for r in ws._parse_bing(page, 6)]
    assert scored[0]["authority"] is True
    assert scored[0]["score"] == 0.0


def test_site_mismatch_is_penalized_but_kept():
    terms = ws._query_terms("就业政策")
    scored = [ws._score_result(r, terms, "gov.cn")
              for r in ws._parse_bing(ON_TOPIC_PAGE, 6)]
    gov = next(r for r in scored if "mohrss.gov.cn" in r["url"])
    bbs = next(r for r in scored if "bbs.example.com" in r["url"])
    assert gov["siteMatch"] is True and bbs["siteMatch"] is False
    assert bbs["score"] < ws._score_result(bbs, terms, "")["score"]


def test_judge_empty_results_is_irrelevant_not_success():
    v = ws._judge([])
    assert v["verdict"] == "irrelevant" and v["max"] == 0.0


# ------------------------------------------------------------------ run_search 契约

def _patch(monkeypatch, page):
    async def fake_get(url, timeout, *, follow_redirects=True, headers=None):
        return page
    monkeypatch.setattr(ws, "_get", fake_get)


def test_run_search_returns_scores_and_relevance(monkeypatch):
    _patch(monkeypatch, ON_TOPIC_PAGE)
    data = asyncio.run(ws.run_search("2026年 就业政策 补贴", 6))
    assert {"siteFilter", "terms", "relevance", "results"} <= set(data)
    assert data["relevance"]["verdict"] == "good"
    assert all({"score", "authority", "siteMatch", "matchedTerms"} <= set(r)
               for r in data["results"])
    # 高分在前
    scores = [r["score"] for r in data["results"]]
    assert scores == sorted(scores, reverse=True)


def test_run_search_echoes_site_filter(monkeypatch):
    _patch(monkeypatch, ON_TOPIC_PAGE)
    data = asyncio.run(ws.run_search("就业政策 site:gov.cn", 6))
    assert data["siteFilter"] == "gov.cn"


def test_top_k_widens_candidate_pool(monkeypatch):
    seen = []

    async def fake_get(url, timeout, *, follow_redirects=True, headers=None):
        seen.append(url)
        return ON_TOPIC_PAGE

    monkeypatch.setattr(ws, "_get", fake_get)
    asyncio.run(ws.run_search("就业政策", 6, 16))
    # 多引擎后不再是「第一个请求」：支持条数参数的引擎（Bing count / 百度 rn）
    # 都必须收到 top_k；360 没有条数参数，固定每页条数，不参与该断言。
    assert seen and all(("count=16" in u) or ("rn=16" in u)
                        for u in seen if "so.com" not in u)


def test_top_k_non_integer_falls_back_without_error(monkeypatch):
    _patch(monkeypatch, ON_TOPIC_PAGE)
    data = asyncio.run(ws.run_search("就业政策", 6, "很多"))
    assert data["count"] >= 1          # 取默认，不抛异常


def test_invoke_passes_top_k(monkeypatch):
    _patch(monkeypatch, ON_TOPIC_PAGE)
    ok, data, err = asyncio.run(ws.invoke("web_search", {"query": "就业政策", "top_k": 12}))
    assert ok and err is None and data["relevance"]["verdict"] in ("good", "weak", "irrelevant")


# ------------------------------------------------------------------ 跑题时的缩短重查
# 真机实测：Bing 对多词中文查询会退化成「只按第一个词检索」，
# 「新职业 报告」返回的是「新」的词典释义。这类结果不是「网上没有」，是查询形态问题。

def test_shorten_query_picks_longest_phrase():
    assert ws._shorten_query("新职业 报告") == "新职业"
    assert ws._shorten_query("2026年 就业政策") == "就业政策"


def test_shorten_query_keeps_site_filter():
    assert ws._shorten_query("就业政策 补贴 site:gov.cn") == "就业政策 site:gov.cn"


def test_shorten_query_returns_empty_for_single_phrase():
    assert ws._shorten_query("就业政策") == ""


NEW_JOB_PAGE = """
<html><body><ol id="b_results">
<li class="b_algo">
  <h2><a href="https://www.mohrss.gov.cn/a">第八批新职业发布</a></h2>
  <p>人力资源社会保障部发布第八批新职业，含 11 个新职业、23 个新工种。</p>
</li>
</ol></body></html>
"""


def test_run_search_retries_with_short_query_when_irrelevant(monkeypatch):
    # 多引擎并行后不能按「调用次数」喂页面，按**查询词**分流更贴近真实行为：
    # 首查（原查询）一律跑题，缩短重查（去掉「报告」）才切题。
    async def fake_get(url, timeout, *, follow_redirects=True, headers=None):
        q = url.split("q=")[-1].split("&")[0] if "q=" in url else url.split("wd=")[-1].split("&")[0]
        from urllib.parse import unquote_plus
        return NEW_JOB_PAGE if unquote_plus(q).strip() == "新职业" else OFF_TOPIC_PAGE

    monkeypatch.setattr(ws, "_get", fake_get)
    data = asyncio.run(ws.run_search("新职业 报告", 6))
    assert data["rewrittenFrom"] == "新职业 报告"
    assert data["query"] == "新职业"
    assert data["relevance"]["verdict"] == "good"


def test_run_search_does_not_retry_when_relevant(monkeypatch):
    calls = []

    async def fake_get(url, timeout, *, follow_redirects=True, headers=None):
        calls.append(url)
        return ON_TOPIC_PAGE

    monkeypatch.setattr(ws, "_get", fake_get)
    asyncio.run(ws.run_search("就业政策 补贴", 6))
    # 判 good 就绝不重查：多引擎会打多个请求，但**不能出现缩短后的查询词**
    from urllib.parse import unquote_plus
    queried = set()
    for u in calls:
        for key in ("wd=", "word=", "q="):
            if key in u:
                queried.add(unquote_plus(u.split(key)[-1].split("&")[0]))
                break
    assert queried == {"就业政策 补贴"}


def test_retry_failure_keeps_original_results(monkeypatch):
    # 首查（原查询）跑题，缩短重查（短词）直接抛错 ⇒ 必须保留首轮结果而不是整次失败
    async def fake_get(url, timeout, *, follow_redirects=True, headers=None):
        from urllib.parse import unquote_plus
        q = (unquote_plus(url.split("wd=")[-1].split("&")[0]) if "wd=" in url
             else unquote_plus(url.split("q=")[-1].split("&")[0]))
        if q.strip() == "新职业":
            raise RuntimeError("HTTP 403")
        return OFF_TOPIC_PAGE

    monkeypatch.setattr(ws, "_get", fake_get)
    data = asyncio.run(ws.run_search("新职业 报告", 6))
    # 重查失败不能让整次检索失败：仍返回首轮结果 + irrelevant 判定，让模型继续改写
    assert data["relevance"]["verdict"] == "irrelevant"
    assert "rewrittenFrom" not in data


# ------------------------------------------------------------------ 循环轮次上限

def test_max_search_rounds_is_three():
    assert MAX_SEARCH_ROUNDS == 3


def test_search_round_tools_exclude_web_fetch():
    from aios_ai.graph import nodes
    assert nodes._SEARCH_ROUND_TOOLS == frozenset({"web_search", "web_image_search"})
    assert "web_fetch" not in nodes._SEARCH_ROUND_TOOLS


def test_search_limit_note_tells_model_to_stop_claiming_more_searches():
    from aios_ai.graph import nodes
    assert "已达上限" in nodes.SEARCH_LIMIT_NOTE
    assert "不得编造" in nodes.SEARCH_LIMIT_NOTE


def test_prompt_has_rewrite_rules_and_branches():
    from aios_ai.contracts import RunRequest, UserContext
    from aios_ai.prompt import builder

    req = RunRequest(run_id="r_search", conversation_id=1, text="介绍未来5年潜力大的3个新职业",
                     user_context=UserContext(user_id=1, tenant_id=0,
                                              roles=["ROLE_USER"], trace_id="t"))
    sys_text = "\n".join(str(m.get("content") or "") for m in builder.build_messages(req)
                         if m.get("role") == "system")
    assert "检索词改写" in sys_text
    assert "site:" in sys_text
    assert "top_k" in sys_text
    for branch in ("分支 A", "分支 B", "分支 C", "分支 D"):
        assert branch in sys_text
    # 禁止行为三条必须都在
    assert "严禁编造不存在的官方文件" in sys_text
    assert "严禁隐瞒来源风险" in sys_text
    assert "严禁仅仅因为夹杂无关内容就整体拒答" in sys_text


def test_branch_d_can_be_switched_off(monkeypatch):
    from aios_ai.config import settings
    from aios_ai.contracts import RunRequest, UserContext
    from aios_ai.prompt import builder

    req = RunRequest(run_id="r_search2", conversation_id=1, text="介绍未来5年潜力大的3个新职业",
                     user_context=UserContext(user_id=1, tenant_id=0,
                                              roles=["ROLE_USER"], trace_id="t"))
    monkeypatch.setattr(settings, "search_allow_consensus", False, raising=False)
    sys_text = "\n".join(str(m.get("content") or "") for m in builder.build_messages(req)
                         if m.get("role") == "system")
    assert "分支 D" not in sys_text
    assert "分支 C" in sys_text      # 证据不足分支仍在，不能一起没了


# ------------------------------------------------------------------ tools 节点闸门（行为级）

def _state(search_rounds: int, calls: list[dict]) -> dict:
    from aios_ai.contracts import RunRequest, UserContext
    req = RunRequest(run_id="r_tools", conversation_id=1, text="查一下就业政策",
                     user_context=UserContext(user_id=1, tenant_id=0,
                                              roles=["ROLE_USER"], trace_id="t"))
    return {"req": req.model_dump(), "pending_calls": calls,
            "search_rounds": search_rounds, "messages": [],
            "search_params": (6, 0.5, "hybrid", None), "tool_calls_log": [],
            "citations": [], "mcp_breakers": {}}


def _fake_client(monkeypatch, executed: list[str]):
    from aios_ai.graph import nodes

    class FakeClient:
        @classmethod
        def from_request(cls, token):
            return cls()

        async def invoke(self, name, arguments=None):
            executed.append(name)
            return nodes.ToolOutcome(name=name, arguments=arguments or {}, ok=True,
                                     data={"query": "就业政策", "results": [], "relevance": {}})

    monkeypatch.setattr(nodes, "ToolClient", FakeClient)


def test_tools_node_blocks_search_after_limit(monkeypatch):
    from aios_ai.graph import nodes

    executed: list[str] = []
    _fake_client(monkeypatch, executed)
    out = asyncio.run(nodes.tools(_state(MAX_SEARCH_ROUNDS, [
        {"id": "c1", "name": "web_search", "arguments": {"query": "就业政策"}},
    ])))
    assert executed == []                       # 真的没执行
    tool_msgs = [m for m in out["messages"] if m.get("role") == "tool"]
    assert len(tool_msgs) == 1                  # 但必须回注，否则上游判协议错误
    body = json.loads(tool_msgs[0]["content"])
    assert body["ok"] is False
    assert "已达上限" in body["error"]          # 不是空结果，模型不会误判成「网上查不到」
    assert out["search_rounds"] == MAX_SEARCH_ROUNDS


def test_tools_node_counts_one_round_per_batch(monkeypatch):
    from aios_ai.graph import nodes

    executed: list[str] = []
    _fake_client(monkeypatch, executed)
    out = asyncio.run(nodes.tools(_state(0, [
        {"id": "c1", "name": "web_search", "arguments": {"query": "就业政策"}},
        {"id": "c2", "name": "web_search", "arguments": {"query": "就业补贴"}},
    ])))
    assert sorted(executed) == ["web_search", "web_search"]
    assert out["search_rounds"] == 1            # 同轮并行算 1 轮


def test_tools_node_does_not_count_web_fetch(monkeypatch):
    from aios_ai.graph import nodes

    executed: list[str] = []
    _fake_client(monkeypatch, executed)
    out = asyncio.run(nodes.tools(_state(MAX_SEARCH_ROUNDS, [
        {"id": "c1", "name": "web_fetch", "arguments": {"url": "https://example.com"}},
    ])))
    assert executed == ["web_fetch"]            # 读已拿到的链接不算新的一轮搜索
    assert out["search_rounds"] == MAX_SEARCH_ROUNDS

