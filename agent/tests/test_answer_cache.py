# -*- coding: utf-8 -*-
"""S2（docs/113）问题级答案缓存回归：默认关闭、租户/模型隔离、可回退。"""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from aios_ai import answer_cache
from aios_ai.contracts import ModelCredential, RunRequest, SseEvent, UserContext
from aios_ai.llm import Provider

FAKE = Provider(key="fake", driver="openai_compatible", base_url="http://fake.invalid",
                model="fake-1", api_key_env="AIOS_TEST_FAKE_KEY")


def _req(tenant: int = 1, text: str = "四川有多少项国家级非遗", model: str = "m1",
         with_history: bool = False, forms: list | None = None):
    return RunRequest(
        run_id="r1", conversation_id=1, text=text, model_ref=model,
        user_context=UserContext(user_id=7, tenant_id=tenant, username="u"),
        history=[{"role": "user", "content": "上一轮"}] if with_history else None,
        available_forms=forms,
    )


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "0")
    answer_cache.clear()
    yield
    answer_cache.clear()


def test_disabled_by_default(monkeypatch):
    """默认关闭：put 无效、get 恒 None（零回归硬判据）。"""
    k = answer_cache.cache_key(_req())
    assert not answer_cache.enabled()
    assert answer_cache.put(k, {"content": "x"}) is False
    assert answer_cache.get(k) is None


def test_hit_after_put(monkeypatch):
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    k = answer_cache.cache_key(_req())
    assert answer_cache.put(k, {"content": "A"}) is True
    assert answer_cache.get(k) == {"content": "A"}


def test_tenant_isolation(monkeypatch):
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    k1 = answer_cache.cache_key(_req(tenant=1))
    k2 = answer_cache.cache_key(_req(tenant=2))
    assert k1 != k2, "跨租户缓存键必须不同"
    answer_cache.put(k1, {"content": "租户1专属"})
    assert answer_cache.get(k2) is None


def test_model_and_data_version_isolation(monkeypatch):
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    base = answer_cache.cache_key(_req())
    other_model = answer_cache.cache_key(_req(model="m2"))
    other_data = answer_cache.cache_key(_req(), data_version="v2")
    assert len({base, other_model, other_data}) == 3


def test_scope_and_kb_are_part_of_key(monkeypatch):
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    a = _req()
    b = _req()
    b.scope = {"name": "审批助手"}
    c = _req()
    c.kb_on = True
    assert len({answer_cache.cache_key(a), answer_cache.cache_key(b),
                answer_cache.cache_key(c)}) == 3


def test_normalization_ignores_whitespace_and_punct(monkeypatch):
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    k1 = answer_cache.cache_key(_req(text="四川 有 多少项非遗？"))
    k2 = answer_cache.cache_key(_req(text="四川有多少项非遗"))
    assert k1 == k2


def test_get_returns_copy_not_reference(monkeypatch):
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    k = answer_cache.cache_key(_req())
    answer_cache.put(k, {"content": "A"})
    got = answer_cache.get(k)
    got["content"] = "TAMPERED"
    assert answer_cache.get(k)["content"] == "A"


def test_cacheable_false_skips_write(monkeypatch):
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    k = answer_cache.cache_key(_req())
    assert answer_cache.put(k, {"content": "隐私"}, cacheable=False) is False
    assert answer_cache.get(k) is None


def test_expiry(monkeypatch):
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "0.01")
    k = answer_cache.cache_key(_req())
    answer_cache.put(k, {"content": "A"})
    import time
    time.sleep(0.03)
    assert answer_cache.get(k) is None


def test_connector_switch_and_credential_are_part_of_key(monkeypatch):
    """关掉连接器 / 换用户自己的模型账号，必须另起缓存键（防串场景）。"""
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    base = _req()
    off = _req()
    off.disabled_connectors = ["wecom_cli"]
    cred = _req()
    cred.model_credential = ModelCredential(providerKey="deepseek", model="deepseek-chat")
    assert len({answer_cache.cache_key(base), answer_cache.cache_key(off),
                answer_cache.cache_key(cred)}) == 3


def test_eligible_is_guarded(monkeypatch):
    """默认关；开启后也只有自包含非遗事实问句可缓存。"""
    fact = _req(text="四川非遗项目有多少个？")
    assert answer_cache.eligible(fact) is False
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    assert answer_cache.eligible(fact) is True
    assert answer_cache.eligible(_req(text="我的额度和非遗项目")) is False
    assert answer_cache.eligible(_req(text="总结本周非遗工作")) is False
    fact.history = [{"role": "user", "content": "上一个问题"}]
    assert answer_cache.eligible(fact) is False


@pytest.mark.parametrize("completed,run_completed,expected", [
    ({"content": "共 6 项", "tool_calls": [
        {"name": "mcp__scfy__nmch_project_count", "ok": True}]},
     {"delivery_complete": True}, True),
    ({"content": "共 6 项", "tool_calls": [
        {"name": "mcp__scfy__nmch_project_count", "ok": True}]},
     {"delivery_complete": False}, False),
    ({"content": "共 6 项", "tool_calls": [
        {"name": "mcp__scfy__nmch_project_count", "ok": False}]},
     {"delivery_complete": True}, False),
    ({"content": "共 6 项", "citations": [{"docId": 1, "source": "web"}], "tool_calls": [
        {"name": "mcp__scfy__nmch_project_count", "ok": True}]},
     {"delivery_complete": True}, False),
    ({"content": "共 6 项", "citations": [{"docId": 1, "source": "knowledge_base"}],
      "tool_calls": [{"name": "mcp__scfy__nmch_project_count", "ok": True}]},
     {"delivery_complete": True}, False),
    # 非遗数据源引用必须放行，否则唯一可缓存题类永远写不进缓存（2026-12-08 真机）
    ({"content": "共 6 项", "citations": [
        {"docId": 7, "title": "蜀锦织造技艺", "source": "scfy"}],
      "tool_calls": [{"name": "mcp__scfy__nmch_project_search", "ok": True}]},
     {"delivery_complete": True}, True),
    # 无 source 字段的引用按「来源不明」拦掉，宁可少命中
    ({"content": "共 6 项", "citations": [{"docId": 1}], "tool_calls": [
        {"name": "mcp__scfy__nmch_project_count", "ok": True}]},
     {"delivery_complete": True}, False),
    ({"content": "本轮回答不完整【本轮回答不完整】", "tool_calls": [
        {"name": "mcp__scfy__nmch_project_count", "ok": True}]},
     {"delivery_complete": True}, False),
    # 回退兜底产出的半句碎片不许固化（2026-12-08 真机：14 字独白尾巴进了缓存）
    ({"content": "特别是按十大类别的详细统计。", "tool_calls": [
        {"name": "mcp__scfy__nmch_project_count", "ok": True}]},
     {"delivery_complete": True}, False),
    ({"content": "另外还有 3 个", "tool_calls": [
        {"name": "mcp__scfy__nmch_project_count", "ok": True}]},
     {"delivery_complete": True}, False),
    # 工具清单兜底（模型跑满轮次仍没写正文）不是答案，不许固化
    ({"content": "已完成的工具查询结果：\n· mcp__scfy__project_type_data：成功", "tool_calls": [
        {"name": "mcp__scfy__project_type_data", "ok": True}]},
     {"delivery_complete": True}, False),
    # 短但有数字的答案照常缓存（「共 6 项」是合法短答，不能按长度一刀切）
    ({"content": "共 6 项", "tool_calls": [
        {"name": "mcp__scfy__nmch_project_count", "ok": True}]},
     {"delivery_complete": True}, True),
])
def test_storeable_guard(completed, run_completed, expected):
    assert answer_cache.storeable(completed, run_completed) is expected


async def _run_events(req):
    from aios_ai import entry

    return [ev async for ev in entry.run(req)]


def test_entry_replays_cache_hit_without_graph(monkeypatch):
    """命中：跳过整条图，按原 SSE 契约回放，且 usage 归零。"""
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    req = _req(text="四川非遗项目有多少个？", model="fake")
    answer_cache.put(answer_cache.cache_key(req), {"content": "共 6 项"})

    async def forbidden(*a, **kw):
        raise AssertionError("命中缓存时不得再跑图")

    with patch("aios_ai.entry.resolve", return_value=FAKE), \
         patch("aios_ai.graph.facade.run", forbidden):
        events = asyncio.run(_run_events(req))

    types = [e.type for e in events]
    assert types[0] == "run.started" and types[-2:] == ["message.completed", "run.completed"]
    assert all(t == "message.delta" for t in types[1:-2])
    assert "".join(e.data["text"] for e in events if e.type == "message.delta") == "共 6 项"
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    done = next(e for e in events if e.type == "message.completed")
    assert done.data["tool_calls"] == []
    assert done.data["usage"]["prompt_tokens"] == 0
    assert events[-1].data.get("answer_cache_hit") is True


def test_entry_stores_only_successful_completion(monkeypatch):
    """未命中：跑图并把成功答案写入缓存；交付未达标的不写。"""
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    req = _req(text="四川非遗项目有多少个？", model="fake")

    async def fake_graph(req, seq_start=1):
        yield SseEvent(seq=1, type="run.started", data={"model": "fake-1"})
        yield SseEvent(seq=2, type="message.completed", data={
            "content": "共 6 项", "citations": [], "tool_calls": [
                {"name": "heritage_workshop_query", "ok": True}]})
        yield SseEvent(seq=3, type="run.completed",
                       data={"status": "SUCCEEDED", "delivery_complete": True})

    with patch("aios_ai.entry.resolve", return_value=FAKE), \
         patch("aios_ai.graph.facade.run", fake_graph):
        events = asyncio.run(_run_events(req))
    assert [e.type for e in events] == ["run.started", "message.completed", "run.completed"]
    assert answer_cache.get(answer_cache.cache_key(req)) == {"content": "共 6 项", "citations": []}


def test_entry_keeps_scfy_citations_on_replay(monkeypatch):
    """非遗引用要随答案一起固化并在命中时回放，否则用户看到的答案没有来源。"""
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    answer_cache.clear()
    req = _req(text="蜀锦织造技艺是哪个类别的非遗项目？", model="fake")
    cites = [{"docId": 7, "title": "蜀锦织造技艺", "source": "scfy",
              "label": "四川非遗数据库", "action": "数据查询"}]

    async def fake_graph(req, seq_start=1):
        yield SseEvent(seq=1, type="run.started", data={"model": "fake-1"})
        yield SseEvent(seq=2, type="message.completed", data={
            "content": "蜀锦织造技艺属于传统技艺类。", "citations": cites,
            "tool_calls": [{"name": "mcp__scfy__nmch_project_search", "ok": True}]})
        yield SseEvent(seq=3, type="run.completed",
                       data={"status": "SUCCEEDED", "delivery_complete": True})

    with patch("aios_ai.entry.resolve", return_value=FAKE), \
         patch("aios_ai.graph.facade.run", fake_graph):
        asyncio.run(_run_events(req))

    stored = answer_cache.get(answer_cache.cache_key(req))
    assert stored is not None and stored["citations"] == cites

    async def forbidden(*a, **kw):
        raise AssertionError("命中缓存时不得再跑图")

    with patch("aios_ai.entry.resolve", return_value=FAKE), \
         patch("aios_ai.graph.facade.run", forbidden):
        events = asyncio.run(_run_events(req))
    done = next(e for e in events if e.type == "message.completed")
    assert done.data["citations"] == cites
    assert events[-1].data.get("answer_cache_hit") is True


def test_ineligible_reason_reports_first_blocker(monkeypatch):
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    answer_cache.clear()
    assert answer_cache.ineligible_reason(_req()) == ""
    assert answer_cache.ineligible_reason(_req(with_history=True)) == "has_history"
    assert answer_cache.ineligible_reason(_req(text="你好")) == "not_fact_question"
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "0")
    assert answer_cache.ineligible_reason(_req()) == "cache_disabled"


def test_available_forms_do_not_block_cache_but_are_in_key(monkeypatch):
    """Java 每个 run 都下发 available_forms；不能因此让缓存永不命中。"""
    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    answer_cache.clear()
    forms_a = [{"code": "LEAVE", "name": "请假"}]
    forms_b = [{"code": "EXPENSE", "name": "报销"}]
    a = _req(forms=forms_a)
    b = _req(forms=forms_b)
    assert answer_cache.eligible(a) is True
    assert answer_cache.cache_key(a) != answer_cache.cache_key(b)
    assert answer_cache.ineligible_reason(a) == ""
