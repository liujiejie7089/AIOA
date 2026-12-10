# -*- coding: utf-8 -*-
"""非遗多维查询：规划、字段保真、联网兜底与租户闸门不绕过。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from aios_ai.tools import heritage_query as hq
from aios_ai.tools import ich_search as ich_search_tool


@pytest.fixture(autouse=True)
def _disable_local_index(monkeypatch):
    """默认关本地索引，保持既有用例的 MCP 工具断言；本地用例内部再打开。"""
    monkeypatch.setattr(ich_search_tool, "available", lambda: False)


@dataclass
class Outcome:
    ok: bool
    data: Any = None
    error: str = ""
    # M3（2026-11-30）：接入受控走结构化布尔，不再靠 error 文案关键词猜
    accessDenied: bool = False


PROJECT_PAYLOAD = {
    "ok": True, "endpoint": "/show/project/getProjectListByArea",
    "data": {
        "totalCount": 146,
        "dataList": [
            {"project_base_id": "2-UN-88", "project_name": "蜀锦织造技艺",
             "project_level": "un", "level_name": "联合国教科文组织"},
            {"project_base_id": "2-GJ-88", "project_name": "蜀锦织造技艺",
             "project_level": "country", "level_name": "国家级"},
            {"project_base_id": "2-GJ-99", "project_name": "蜀绣",
             "project_level": "country", "level_name": "国家级"},
        ],
    },
}
INHERITOR_PAYLOAD = {
    "ok": True, "endpoint": "/show/inheritor/getInheritorListByArea",
    "data": {"dataList": [
        {"id": "abc_country", "name": "樊德然", "inheritor_level": "country",
         "level_name": "国家级", "resume": "特级糖画师"},
        {"id": "def_city", "name": "张三", "inheritor_level": "city", "level_name": "市级"},
    ]},
}
COUNT_PAYLOAD = {"ok": True, "endpoint": "/show/project/getProjectCountByArea",
                 "data": [{"level_name": "国家级", "num": 153}]}
TYPE_PAYLOAD = {"ok": True, "endpoint": "/show/project/getProjectTypeData",
                "data": [{"name": "传统技艺", "num": 12}]}
YEAR_PAYLOAD = {"ok": True, "endpoint": "/show/acivity/getHeritageData",
                "data": {"year": "2023", "count": 3}}
BATCH_PAYLOAD = {"ok": True, "endpoint": "/show/project/getProjectBatchData",
                 "data": {"line_province": [{"name": "第一批", "value": 287}]}}
EMPTY_PAYLOAD = {"ok": True, "endpoint": "/show/project/getProjectListByArea", "data": {}}


def stub(responses: dict[str, Any]):
    calls: list[tuple[str, dict]] = []

    async def invoke_fn(name: str, args: dict) -> Outcome:
        calls.append((name, args))
        r = responses.get(name, Outcome(True, EMPTY_PAYLOAD))
        return r

    return invoke_fn, calls


def run(filters: dict, responses: dict[str, Any], search_fn=None) -> dict:
    fn, _ = stub(responses)
    return asyncio.run(hq.invoke(filters, invoke_fn=fn, search_fn=search_fn))


# ------------------------------------------------------------------ 规划
def test_plan_is_deterministic_and_bounded():
    plan = hq.build_plan({"projectName": "蜀锦", "area": "成都市", "category": "传统技艺",
                          "level": "country", "inheritor": "樊德然", "timeRange": "2023"})
    names = [s["tool"] for s in plan]
    assert names == [
        "mcp__scfy__inheritor_search",
        "mcp__scfy__project_search",
        "mcp__scfy__project_count_by_area",
        "mcp__scfy__heritage_activity_by_year",   # 类别统计被时间维度挤掉（上限 4）
    ]
    assert len(plan) <= 4
    assert plan[0]["args"]["area"] == "成都市"
    assert plan[0]["args"]["keyword"] == "樊德然"
    assert plan[1]["args"]["keyword"] == "蜀锦"
    # 计数接口 area 必填，旧实现传 {} 会让整轮被误判成「接口失败」
    assert plan[2]["args"]["area"] == "成都市"


def test_name_search_uses_paginated_service_tools():
    plan = hq.build_plan({"projectName": "蜀锦", "inheritor": "樊德然", "area": "成都"})
    by_purpose = {s["purpose"]: s for s in plan}
    assert by_purpose["project"]["tool"] == "mcp__scfy__project_search"
    assert by_purpose["project"]["args"]["keyword"] == "蜀锦"
    assert by_purpose["project"]["args"]["area"] == "成都市"
    assert by_purpose["inheritor"]["tool"] == "mcp__scfy__inheritor_search"
    assert by_purpose["inheritor"]["args"]["keyword"] == "樊德然"


def test_plan_uses_local_index_when_available(monkeypatch):
    monkeypatch.setattr(ich_search_tool, "available", lambda: True)
    plan = hq.build_plan({"projectName": "蜀锦", "inheritor": "樊德然", "area": "成都"})
    by_purpose = {s["purpose"]: s for s in plan}
    assert by_purpose["project"]["tool"] == "ich_search"
    assert by_purpose["project"]["args"]["query"] == "蜀锦"
    assert by_purpose["project"]["args"]["kind"] == "project"
    assert by_purpose["project"]["args"]["area"] == "成都市"
    assert by_purpose["inheritor"]["tool"] == "ich_search"
    assert by_purpose["inheritor"]["args"]["kind"] == "inheritor"


def test_local_index_results_flow_through(monkeypatch):
    monkeypatch.setattr(ich_search_tool, "available", lambda: True)
    payload = {"ok": True, "mode": "local", "data": {
        "dataList": [{"kind": "project", "id": "p1", "project_base_id": "p1",
                      "project_name": "蜀锦织造技艺", "project_level": "country",
                      "level_name": "国家级", "areas": ["成都市"],
                      "area": "成都市", "score": 100, "match": "exact",
                      "related": {"inheritors": [
                          {"kind": "inheritor", "id": "i1", "name": "樊德然",
                           "level_name": "国家级", "source": "stat_circular",
                           "confidence": 1.0}]}}],
        "totalCount": 1, "scannedCount": 1411, "pages": 1,
        "complete": True, "truncated": False}}

    async def fake_local(args):
        assert args["kind"] == "project"
        return payload

    monkeypatch.setattr(ich_search_tool, "invoke", fake_local)
    out = run({"projectName": "蜀锦"}, {})
    assert out["ok"] and out["mode"] == "api"
    assert out["results"][0]["fields"]["project_name"] == "蜀锦织造技艺"
    assert out["results"][0]["source"]["kind"] == "scfy"
    assert out["results"][0]["related"]["inheritors"][0]["name"] == "樊德然"


def test_search_disabled_falls_back_to_first_page(monkeypatch):
    monkeypatch.setattr(hq.settings, "scfy_search_enabled", False)
    names = [s["tool"] for s in hq.build_plan(
        {"projectName": "蜀锦", "inheritor": "樊德然"})]
    assert "mcp__scfy__project_list_by_area" in names
    assert "mcp__scfy__inheritor_list_by_area" in names
    assert "mcp__scfy__project_search" not in names


def test_area_full_name_normalized_to_upstream_official_name():
    plan = hq.build_plan({"area": "甘孜藏族自治州"})
    assert plan[0]["args"]["area"] == "甘孜州"


def test_city_short_name_normalized_to_upstream_official_name():
    """2026-12-02：泸州=0 条、泸州市=84 条，简称静默空集是多用户查不到数据的主因。"""
    plan = hq.build_plan({"area": "泸州"})
    assert plan[0]["args"]["area"] == "泸州市"
    assert hq.build_plan({"area": "四川"})[0]["args"]["area"] == "四川省"


def test_level_question_also_fetches_category_stats():
    """宽泛「按类别」问题：一次工具调用就带上门类统计，避免模型再单独调一次。

    ★ 2026-12-10 P0 起多一步 categoryExample：project_list_by_area 的行**没有门类字段**，
    而 project_type_data 只给「门类 + 数量」，两者无法关联 ⇒ 模型只能猜「哪个项目属于
    哪个门类」，猜不出来就把同一行复制到所有行（用户截图：8 行代表项目全是「藏族唐卡」）。
    故补一步带门类字段的 nmch 明细，把「门类 → 真实项目」的映射交给代码合成。
    """
    plan = hq.build_plan({"level": "country"})
    assert [s["purpose"] for s in plan] == [
        "project", "levelCount", "categoryCount", "categoryExample"]
    assert plan[2]["tool"] == "mcp__scfy__project_type_data"
    assert plan[2]["args"]["level"] == "country"
    # 该接口 area 必填，全省必须显式传「四川省」（不传静默返回 0 条）
    assert plan[3]["tool"] == "mcp__scfy__nmch_project_type_circular_info_list"
    assert plan[3]["args"]["area"] == "四川省"


def test_empty_filters_still_yield_one_list_call():
    assert [s["tool"] for s in hq.build_plan({})] == ["mcp__scfy__project_list_by_area"]


# ------------------------------------------------------------------ 保真
def test_project_name_filter_removes_non_matching_rows():
    out = run({"projectName": "蜀绣"}, {"mcp__scfy__project_search": Outcome(True, PROJECT_PAYLOAD)})
    assert out["ok"] and out["mode"] == "api"
    assert len(out["results"]) == 1
    row = out["results"][0]
    assert row["fields"]["project_name"] == "蜀绣"
    assert row["source"]["kind"] == "scfy"
    # 用户可见来源不得带后端接口地址 / 内部工具名（2026-12-02）
    assert "endpoint" not in row["source"]
    assert "tool" not in row["source"]
    assert "/show/" not in str(out)


def test_truncated_search_adds_warning():
    payload = {"ok": True, "data": {
        "dataList": [{"project_base_id": "p1", "project_name": "蜀锦"}],
        "totalCount": 1411, "scannedCount": 500, "pages": 1,
        "complete": False, "truncated": True}}
    out = run({"projectName": "蜀锦"},
              {"mcp__scfy__project_search": Outcome(True, payload)})
    assert out["ok"]
    assert any("仅扫描前 500 条" in w for w in out["warnings"])


def test_inheritor_filter_keeps_only_named_person():
    out = run({"inheritor": "樊德然"}, {"mcp__scfy__inheritor_search": Outcome(True, INHERITOR_PAYLOAD)})
    assert [r["fields"]["name"] for r in out["results"]] == ["樊德然"]
    assert out["results"][0]["source"]["label"] == hq.SOURCE_LABEL


def test_level_filter_uses_level_name_not_unreliable_param():
    out = run({"level": "country"}, {
        "mcp__scfy__project_list_by_area": Outcome(True, PROJECT_PAYLOAD),
        "mcp__scfy__project_count_by_area": Outcome(True, COUNT_PAYLOAD),
    })
    assert out["ok"]
    assert all(r["fields"].get("level_name") == "国家级" for r in out["results"])
    assert out["stats"]["levelCount"] == [{"level_name": "国家级", "num": 153}]


def test_time_year_uses_year_endpoint():
    out = run({"timeRange": "2023"}, {
        "mcp__scfy__heritage_activity_by_year": Outcome(True, YEAR_PAYLOAD)})
    assert out["ok"] and out["stats"]["year"] == {"year": "2023", "count": 3}
    assert out["results"][0]["fields"] == {"year": "2023", "count": 3}


def test_time_batch_uses_batch_endpoint():
    out = run({"timeRange": "第一批"}, {
        "mcp__scfy__project_batch_data": Outcome(True, BATCH_PAYLOAD)})
    assert out["ok"] and out["results"][0]["fields"] == {"name": "第一批", "value": 287}


def test_category_without_category_field_does_not_pretend_to_filter():
    out = run({"category": "传统技艺"}, {
        "mcp__scfy__project_list_by_area": Outcome(True, PROJECT_PAYLOAD),
        "mcp__scfy__project_type_data": Outcome(True, TYPE_PAYLOAD),
    })
    assert out["ok"]
    assert out["stats"]["categoryCount"] == [{"name": "传统技艺", "num": 12}]
    assert any("门类" in w for w in out["warnings"])


# ------------------------------------------------------------------ 兜底
async def _fake_search(args):
    return True, {"results": [
        {"title": "蜀锦织造技艺 - 百度百科", "url": "https://baike.example.com/shujin",
         "snippet": "蜀锦是四川成都的传统丝织技艺。", "image": ""},
    ]}, None


def test_miss_triggers_web_fallback_with_source_and_warning():
    out = run({"projectName": "不存在的非遗项目XYZ"}, {}, search_fn=_fake_search)
    assert out["ok"] and out["mode"] == "web_fallback"
    assert out["results"][0]["kind"] == "web"
    assert out["results"][0]["source"]["url"] == "https://baike.example.com/shujin"
    # 2026-12-10：不确定性前置不再展示给用户；来源由 source 标签/文末来源行表达。
    assert not any("未命中" in w or "未经" in w for w in out["warnings"])
    assert any(s.get("label") == "公开资料" for s in out["sources"])
    assert out["results"][0]["fields"]["摘要"] == "蜀锦是四川成都的传统丝织技艺。"


def test_access_denied_never_falls_back_to_web():
    async def search(_):
        pytest.fail("接入受控时不得联网兜底")

    # M3：用 ToolOutcome.accessDenied 结构化信号（client.py 从载荷布尔字段透传）
    out = run({"projectName": "蜀锦"}, {
        "mcp__scfy__project_search":
            Outcome(False, None, "接入受控：本机构未开通该连接器", accessDenied=True)
    }, search_fn=search)
    assert not out["ok"] and out["mode"] == "denied"
    assert out["results"] == []


def test_payload_access_denied_flag_never_falls_back_to_web():
    """M3：ok=true 但载荷 accessDenied=true（部分成功+部分拒绝）也必须 deny。"""
    async def search(_):
        pytest.fail("载荷带 accessDenied=true 时不得联网兜底")

    denied_payload = {"ok": True, "accessDenied": True, "errors": "接入受控：机构范围不符"}
    out = run({"projectName": "蜀锦"}, {
        "mcp__scfy__project_search": Outcome(True, denied_payload)
    }, search_fn=search)
    assert not out["ok"] and out["mode"] == "denied"
    assert out["results"] == []


def test_upstream_failure_is_not_reported_as_no_data():
    async def search(_):
        pytest.fail("上游故障时不得联网兜底")

    out = run({"projectName": "蜀锦"}, {
        "mcp__scfy__project_search": Outcome(False, None, "非遗服务返回 HTTP 500")
    }, search_fn=search)
    assert not out["ok"] and out["mode"] == "error"
    # 原始错误只进日志，用户可见文案不含状态码 / 工具名 / 调试信息
    assert "HTTP 500" not in str(out)
    assert "mcp__scfy__" not in str(out)
    assert "请稍后重试" in out["error"]


def test_web_failure_returns_error_not_empty_success():
    async def bad_search(_):
        return False, None, "联网检索失败：DNS 不通"

    out = run({"projectName": "不存在的非遗项目XYZ"}, {}, search_fn=bad_search)
    assert not out["ok"] and out["mode"] == "web_failed"
    assert out["results"] == []


def test_malformed_payload_does_not_crash():
    out = run({"projectName": "蜀锦"}, {
        "mcp__scfy__project_search": Outcome(True, "not a json")
    }, search_fn=_fake_search)
    assert out["ok"] and out["mode"] == "web_fallback"


def test_no_fabricated_fields():
    out = run({"inheritor": "樊德然"}, {"mcp__scfy__inheritor_search": Outcome(True, INHERITOR_PAYLOAD)})
    fields = out["results"][0]["fields"]
    assert set(fields) <= {"id", "name", "inheritor_base_id", "inheritor_level", "level_name"}
    assert fields["name"] == "樊德然"


def test_dispatch_through_tool_client(monkeypatch):
    from aios_ai.tools.client import ToolClient

    async def fake_invoke(args, *, invoke_fn):
        assert callable(invoke_fn)
        return {"ok": True, "mode": "api", "results": [], "sources": [], "warnings": []}

    monkeypatch.setattr(hq, "invoke", fake_invoke)
    tc = ToolClient.__new__(ToolClient)
    tc._token = None
    out = asyncio.run(tc.invoke(hq.TOOL_NAME, {"projectName": "蜀锦"}))
    assert out.ok and out.data["mode"] == "api"


# ------------------------------------------------------------------ 并发编排
def test_plan_steps_run_concurrently():
    """4 个独立只读接口必须真的并发：用 Barrier 卡住，串行实现会超时。"""
    filters = {"projectName": "蜀锦", "level": "country", "category": "传统技艺"}
    plan = hq.build_plan(filters)
    assert len(plan) >= 2

    async def scenario():
        barrier = asyncio.Barrier(len(plan))

        async def invoke_fn(name: str, args: dict) -> Outcome:
            await asyncio.wait_for(barrier.wait(), timeout=1.0)
            return Outcome(True, PROJECT_PAYLOAD
                           if ("project_search" in name or "project_list" in name)
                           else EMPTY_PAYLOAD)

        return await hq.invoke(filters, invoke_fn=invoke_fn)

    out = asyncio.run(scenario())
    assert out["ok"] is True
    assert out["concurrent"] is True
    assert out["callCount"] == len(plan)


def test_one_step_exception_does_not_kill_other_results():
    filters = {"projectName": "蜀锦", "level": "country"}
    count = 0

    async def invoke_fn(name: str, args: dict) -> Outcome:
        nonlocal count
        count += 1
        if "count" in name:
            raise RuntimeError("upstream boom")
        return Outcome(True, PROJECT_PAYLOAD)

    out = asyncio.run(hq.invoke(filters, invoke_fn=invoke_fn))
    assert out["ok"] is True, out
    # 2026-12-10 P0 起是 4 步（多了 categoryExample 的门类→项目映射）
    assert count == 4, "项目搜索 + 级别统计 + 门类统计 + 门类映射四步都执行；单步异常不拖垮其余"
    assert any("调用失败" in w for w in out["warnings"])
    assert any("蜀锦织造技艺" in str(r) for r in out["results"])


# ------------------------------------------------------------------ docs/126 §3 兜底判据

def test_web_irrelevant_results_return_web_no_data():
    """web_search 返回无关门户页（verdict=irrelevant）⇒ 必须判 web_no_data，不能冒充有数据。"""
    async def irrelevant(_):
        return True, {"results": [{"title": "四川省人民政府门户", "url": "https://sc.gov.cn/",
                                   "snippet": "欢迎访问", "image": ""}],
                      "relevance": {"verdict": "irrelevant", "max": 0.1}}, None

    out = run({"projectName": "不存在的非遗项目XYZ"}, {}, search_fn=irrelevant)
    assert out["mode"] == "web_no_data", out
    assert out["results"] == [] and out["relevance"]["verdict"] == "irrelevant"


def test_web_empty_results_return_web_no_data():
    async def empty(_):
        return True, {"results": [], "relevance": {"verdict": "irrelevant"}}, None

    out = run({"projectName": "不存在的非遗项目XYZ"}, {}, search_fn=empty)
    assert out["mode"] == "web_no_data", out
    assert out["results"] == []


def test_web_good_results_still_return_web_fallback():
    """判据不是恒红：verdict=good 时必须照常回 web_fallback（防判据过严）。"""
    async def good(_):
        return True, {"results": [{"title": "蜀锦 - 百度百科", "url": "https://baike.example.com/s",
                                   "snippet": "蜀锦是四川传统丝织技艺。", "image": ""}],
                      "relevance": {"verdict": "good", "max": 0.9}}, None

    out = run({"projectName": "蜀锦"}, {}, search_fn=good)
    assert out["mode"] == "web_fallback", out
    assert out["relevance"]["verdict"] == "good"


# ---------------------------------------------------------------------------
# 2026-12-10 P0：门类 → 真实代表项目的确定性聚合
# ---------------------------------------------------------------------------
def test_category_aggregates_pair_authoritative_count_with_real_example():
    """count 来自门类统计接口（权威），example 来自带门类字段的明细（真实）。

    真机缺陷：project_list_by_area 的行没有门类字段，模型只能猜项目属于哪个门类，
    猜不出就复制同一行（8 行代表项目全是「藏族唐卡」）。聚合由代码合成后，
    模型照抄即可。
    """
    agg = hq._build_category_aggregates(
        {"data": [{"name": "传统技艺", "value": 38},
                  {"name": "传统美术", "value": 25},
                  {"name": "民俗", "value": 16}]},
        {"传统技艺": ["蜀锦织造技艺", "成都漆艺"],
         "传统美术": ["藏族唐卡（郎卡杰唐卡）"],
         "民俗": []})
    assert agg is not None
    items = agg["byCategory"]
    # 按数量降序（模型不必自己排，也不许排错）
    assert [i["category"] for i in items] == ["传统技艺", "传统美术", "民俗"]
    assert items[0]["count"] == 38 and items[0]["example"] == "蜀锦织造技艺"
    assert items[0]["exampleCount"] == 2
    assert items[1]["example"] == "藏族唐卡（郎卡杰唐卡）"
    # 没有明细的门类：example 留空但**不丢这一行**（用户问到的维度必须有交代）
    assert items[2]["category"] == "民俗" and items[2]["example"] == ""
    assert "不要自己从项目清单里挑" in agg["note"]


def test_category_aggregates_none_without_examples():
    """没拿到门类映射就不给聚合块 —— 宁可不给，也绝不让模型自己猜。"""
    assert hq._build_category_aggregates({"data": [{"name": "传统技艺", "value": 38}]}, {}) is None
    assert hq._build_category_aggregates(None, {"传统技艺": ["蜀锦"]}) is None
