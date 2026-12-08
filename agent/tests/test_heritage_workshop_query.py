# -*- coding: utf-8 -*-
"""非遗工坊一站式查询：确定性编排、字段保真、不联网兜底、提示词分支。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from aios_ai.contracts import RunRequest, UserContext
from aios_ai.prompt import builder
from aios_ai.tools import heritage_workshop_query as hwq


@dataclass
class Outcome:
    ok: bool
    data: Any = None
    error: str = ""
    accessDenied: bool = False


PIE_PAYLOAD = {
    "ok": True,
    "data": {"stores": 58, "pieChartList": [{"name": "传统技艺", "value": 12}]},
}
MAP_PAYLOAD = {
    "ok": True,
    "data": {"type1": [{"name": "成都市", "value": 9}],
             "type3": [{"name": "锦江区", "value": 4}]},
}
SUM_PAYLOAD = {"ok": True, "data": {"offlineSales": 0.0, "onlineSales": 0.0,
                                    "laozihaoZh": 1}}
TABLE_PAYLOAD = {"ok": True, "data": {"list": [
    {"shop_id": "140", "name": "蜀锦工坊", "cityName": "成都市"},
    {"shop_id": "141", "name": "糖画工坊", "cityName": "成都市"},
]}}
RESPONSES = {
    "mcp__scfy__shop_pie_and_stores": PIE_PAYLOAD,
    "mcp__scfy__shop_map_chart": MAP_PAYLOAD,
    "mcp__scfy__shop_category_sum": SUM_PAYLOAD,
    "mcp__scfy__shop_table": TABLE_PAYLOAD,
}


def _runner(responses: dict[str, Any], *, denied: bool = False, error: str = ""):
    calls: list[tuple[str, dict]] = []

    async def invoke_fn(name: str, args: dict) -> Outcome:
        calls.append((name, args))
        if denied:
            return Outcome(False, None, "", True)
        if error:
            return Outcome(False, None, error)
        return Outcome(True, responses[name])

    return invoke_fn, calls


# ------------------------------------------------------------------ 规划
def test_plan_is_deterministic_and_normalizes_city():
    plan = hwq.build_plan({"area": "成都", "limit": 3})
    assert [s["tool"] for s in plan] == [
        "mcp__scfy__shop_pie_and_stores",
        "mcp__scfy__shop_map_chart",
        "mcp__scfy__shop_category_sum",
        "mcp__scfy__shop_table",
    ]
    assert all(s["args"]["cityName"] == "成都市" for s in plan)
    # shop_table 的 schema 只声明 cityName，多传 pageSize 会被上游校验拒掉
    assert all("pageSize" not in s["args"] for s in plan)


def test_province_and_autonomous_prefecture_names():
    assert hwq.build_plan({"area": "四川"})[0]["args"]["cityName"] == ""
    assert hwq.build_plan({"area": "甘孜藏族自治州"})[0]["args"]["cityName"] == "甘孜州"


# ------------------------------------------------------------------ 保真
def test_invoke_returns_all_dimensions_without_web_fallback():
    invoke_fn, calls = _runner(RESPONSES)
    search_calls: list[dict] = []

    async def search_fn(args: dict):
        search_calls.append(args)
        return True, {"results": []}, ""

    out = asyncio.run(hwq.invoke({"area": "成都", "limit": 1},
                                 invoke_fn=invoke_fn, search_fn=search_fn))
    assert out["ok"] and out["mode"] == "api"
    assert len(calls) == 4
    assert search_calls == [], "工坊是受控数据源，绝不能用联网结果补数"
    assert out["stats"]["countAndCategory"]["stores"] == 58
    assert out["stats"]["categorySummary"]["laozihaoZh"] == 1
    assert any(r["kind"] == "countAndCategorySummary" and r["fields"]["stores"] == 58
               for r in out["results"])
    assert any(r["fields"].get("name") == "传统技艺" for r in out["results"])
    assert out["query"]["area"] == "成都市"
    # 用户可见结果不得带接口地址/内部工具名
    assert "/show/" not in str(out)
    assert "mcp__" not in str(out)
    assert all(r["source"]["label"] == hwq.SOURCE_LABEL for r in out["results"])
    # limit 只在本地截断清单，不篡改上游参数
    assert calls[-1][1] == {"cityName": "成都市"}


def test_all_named_groups_are_kept_and_list_survives_large_limit():
    """M1/M4：type2/type3 不能被 type1 挤掉；limit=20 时工坊清单必须先占位。"""
    many_rows = [{"name": f"工坊{i}", "shop_id": str(i)} for i in range(25)]
    responses = dict(RESPONSES)
    responses["mcp__scfy__shop_map_chart"] = {
        "ok": True, "data": {"type1": [{"name": "成都市", "value": 9}],
                             "type2": [{"name": "锦江区", "value": 4}],
                             "type3": [{"name": "某镇", "value": 2}]}}
    responses["mcp__scfy__shop_table"] = {"ok": True, "data": {"list": many_rows}}
    invoke_fn, _ = _runner(responses)
    out = asyncio.run(hwq.invoke({"limit": 20}, invoke_fn=invoke_fn))
    kinds = [r["kind"] for r in out["results"]]
    assert any(k == "areaDistribution/type1" for k in kinds)
    assert any(k == "areaDistribution/type2" for k in kinds)
    assert any(k == "areaDistribution/type3" for k in kinds), "区县级分布被静默丢弃"
    list_rows = [r for r in out["results"] if r["kind"] == "list/list"]
    assert len(list_rows) == 20, "limit=20 时清单被统计明细挤掉"
    assert {r["fields"]["name"] for r in list_rows} == {f"工坊{i}" for i in range(20)}


# ------------------------------------------------------------------ 闸门
def test_access_denied_is_not_pretended_as_no_data():
    invoke_fn, _ = _runner({}, denied=True)
    out = asyncio.run(hwq.invoke({"area": "成都市"}, invoke_fn=invoke_fn))
    assert out["ok"] is False and out["mode"] == "denied"
    assert out["results"] == []


def test_all_upstream_failures_are_explicit_error():
    invoke_fn, _ = _runner({}, error="upstream timeout")
    out = asyncio.run(hwq.invoke({}, invoke_fn=invoke_fn))
    assert out["ok"] is False and out["mode"] == "error"


# ------------------------------------------------------------------ 提示词
def test_prompt_routes_workshop_question_to_orchestrator():
    req = RunRequest(
        run_id="r_workshop",
        conversation_id=1,
        text="四川非遗工坊的分布和类别情况怎么样？",
        user_context=UserContext(user_id=1, tenant_id=1),
    )
    system = builder.build_messages(req)[0]["content"]
    assert "heritage_workshop_query" in system
    assert "不要用 heritage_query 冒充工坊查询" in system
    assert "shop_pie_and_stores" in system and "shop_category_sum" in system
    assert "必须调用 web_search 检索与问题相关的最新公开信息" in system
    assert "已使用网络搜索" in system and "无法确认" in system
