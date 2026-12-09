# -*- coding: utf-8 -*-
"""非遗多维查询：规划、字段保真、联网兜底与租户闸门不绕过。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from aios_ai.tools import heritage_query as hq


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
        "mcp__scfy__inheritor_list_by_area",
        "mcp__scfy__project_list_by_area",
        "mcp__scfy__project_count_by_area",
        "mcp__scfy__heritage_activity_by_year",   # 类别统计被时间维度挤掉（上限 4）
    ]
    assert len(plan) <= 4
    assert plan[0]["args"]["area"] == "成都市"
    # 计数接口 area 必填，旧实现传 {} 会让整轮被误判成「接口失败」
    assert plan[2]["args"]["area"] == "成都市"


def test_area_full_name_normalized_to_upstream_official_name():
    plan = hq.build_plan({"area": "甘孜藏族自治州"})
    assert plan[0]["args"]["area"] == "甘孜州"


def test_city_short_name_normalized_to_upstream_official_name():
    """2026-12-02：泸州=0 条、泸州市=84 条，简称静默空集是多用户查不到数据的主因。"""
    plan = hq.build_plan({"area": "泸州"})
    assert plan[0]["args"]["area"] == "泸州市"
    assert hq.build_plan({"area": "四川"})[0]["args"]["area"] == "四川省"


def test_empty_filters_still_yield_one_list_call():
    assert [s["tool"] for s in hq.build_plan({})] == ["mcp__scfy__project_list_by_area"]


# ------------------------------------------------------------------ 保真
def test_project_name_filter_removes_non_matching_rows():
    out = run({"projectName": "蜀绣"}, {"mcp__scfy__project_list_by_area": Outcome(True, PROJECT_PAYLOAD)})
    assert out["ok"] and out["mode"] == "api"
    assert len(out["results"]) == 1
    row = out["results"][0]
    assert row["fields"]["project_name"] == "蜀绣"
    assert row["source"]["kind"] == "scfy"
    # 用户可见来源不得带后端接口地址 / 内部工具名（2026-12-02）
    assert "endpoint" not in row["source"]
    assert "tool" not in row["source"]
    assert "/show/" not in str(out)


def test_inheritor_filter_keeps_only_named_person():
    out = run({"inheritor": "樊德然"}, {"mcp__scfy__inheritor_list_by_area": Outcome(True, INHERITOR_PAYLOAD)})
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
    assert any("未经四川非遗数据库核验" in w for w in out["warnings"])
    assert out["results"][0]["fields"]["摘要"] == "蜀锦是四川成都的传统丝织技艺。"


def test_access_denied_never_falls_back_to_web():
    async def search(_):
        pytest.fail("接入受控时不得联网兜底")

    # M3：用 ToolOutcome.accessDenied 结构化信号（client.py 从载荷布尔字段透传）
    out = run({"projectName": "蜀锦"}, {
        "mcp__scfy__project_list_by_area":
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
        "mcp__scfy__project_list_by_area": Outcome(True, denied_payload)
    }, search_fn=search)
    assert not out["ok"] and out["mode"] == "denied"
    assert out["results"] == []


def test_upstream_failure_is_not_reported_as_no_data():
    async def search(_):
        pytest.fail("上游故障时不得联网兜底")

    out = run({"projectName": "蜀锦"}, {
        "mcp__scfy__project_list_by_area": Outcome(False, None, "非遗服务返回 HTTP 500")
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
        "mcp__scfy__project_list_by_area": Outcome(True, "not a json")
    }, search_fn=_fake_search)
    assert out["ok"] and out["mode"] == "web_fallback"


def test_no_fabricated_fields():
    out = run({"inheritor": "樊德然"}, {"mcp__scfy__inheritor_list_by_area": Outcome(True, INHERITOR_PAYLOAD)})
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
            return Outcome(True, PROJECT_PAYLOAD if "project_list" in name else EMPTY_PAYLOAD)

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
    assert count == 2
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
