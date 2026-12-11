# -*- coding: utf-8 -*-
"""生态保护区按县查询：确定性编排、权威计数透传、硬闸。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from aios_ai.tools import heritage_eco_query as heq
from aios_ai.tools.intent_filter import filter_mcp_tools_by_intent


@dataclass
class Outcome:
    ok: bool
    data: Any = None
    error: str = ""
    accessDenied: bool = False


def _payload(country: int, province: int, rows: int = 2) -> dict:
    return {"ok": True, "data": {
        "touristDirectoryProject": {
            "countryNum": country, "provinceNum": province,
            "listData": [{"project_name": "羌年", "sbx": "汶川县"}] * rows},
        "typicalInheritors": {
            "listData": [{"inheritor_name": "朱金龙"}]},
    }}


def _runner(responses: dict[str, Any], *, denied: bool = False):
    calls: list[tuple[str, dict]] = []

    async def invoke_fn(name: str, args: dict) -> Outcome:
        calls.append((name, args))
        if denied:
            return Outcome(False, None, "", True)
        return Outcome(True, responses[args["area"]])

    return invoke_fn, calls


def _run(arguments: dict, responses: dict[str, Any], **kw) -> tuple[dict, list]:
    fn, calls = _runner(responses, **kw)
    out = asyncio.run(heq.invoke(arguments, invoke_fn=fn))
    return out, calls


def test_plan_is_deterministic_and_uses_area_codes():
    plan = heq.build_plan({"counties": ["汶川县", "茂县", "理县", "松潘县", "黑水县"]})
    assert [s["args"]["area"] for s in plan] == [
        "513221000000", "513223000000", "513222000000", "513224000000", "513228000000"]
    assert all(s["tool"] == "mcp__scfy__eco_tourist_county_data" for s in plan)
    assert not any("eco_road" in s["tool"] for s in plan)


def test_unknown_county_not_guessed():
    plan = heq.build_plan({"counties": ["汶川县", "不存在的县"]})
    assert len(plan) == 1                    # 未知县不猜编码，宁可少查也不静默全零
    out, calls = _run({"counties": ["不存在的县"]}, {})
    assert out["ok"] is False and out["mode"] == "error"
    assert not calls


def test_counts_are_passed_through_verbatim():
    responses = {
        "513221000000": _payload(6, 11),
        "513223000000": _payload(4, 26),
        "513222000000": _payload(2, 14),
        "513224000000": _payload(1, 10),
        "513228000000": _payload(2, 8),
    }
    out, calls = _run({"counties": ["汶川县", "茂县", "理县", "松潘县", "黑水县"]}, responses)
    assert out["ok"] is True and out["callCount"] == 5
    assert out["counts"]["汶川县"] == {"countryNum": 6, "provinceNum": 11,
                                     "projectRows": 2, "inheritorRows": 1}
    assert out["counts"]["茂县"]["provinceNum"] == 26
    assert out["counts"]["黑水县"]["provinceNum"] == 8
    assert len(calls) == 5
    # 明细逐字取自上游，不推算
    assert out["results"][0]["fields"]["project_name"] == "羌年"


def test_area_single_and_denied():
    out, calls = _run({"area": "汶川县"}, {"513221000000": _payload(6, 11)})
    assert out["ok"] is True and len(calls) == 1
    assert out["query"]["counties"] == ["汶川县"]
    out, _ = _run({"counties": ["汶川县"]}, {}, denied=True)
    assert out["mode"] == "denied" and out["ok"] is False


def test_builtin_eco_tool_shadows_empty_road_tools():
    """硬闸：内置工具在场时，两个恒空接口不能再交给模型。"""
    def tool(name: str) -> dict:
        return {"function": {"name": name}}

    tools = [tool(heq.TOOL_NAME), tool("mcp__scfy__eco_road_data"),
             tool("mcp__scfy__eco_road_distribute"),
             tool("mcp__scfy__eco_tourist_county_data"),
             tool("mcp__scfy__eco_area_top_list")]
    kept, hint = filter_mcp_tools_by_intent(tools, "羌族文化生态保护区内茂县有多少国家级项目")
    names = [t["function"]["name"] for t in kept]
    assert heq.TOOL_NAME in names
    assert "mcp__scfy__eco_road_data" not in names
    assert "mcp__scfy__eco_road_distribute" not in names
    # 正确接口与其它 eco 工具照常保留
    assert "mcp__scfy__eco_tourist_county_data" in names
    assert "mcp__scfy__eco_area_top_list" in names
    assert "eco-builtin-only" in hint


def test_shadow_gate_only_fires_with_builtin():
    def tool(name: str) -> dict:
        return {"function": {"name": name}}

    tools = [tool("mcp__scfy__eco_road_data")]
    kept, hint = filter_mcp_tools_by_intent(tools, "羌族文化生态保护区内茂县有多少国家级项目")
    assert len(kept) == 1 and "eco-builtin-only" not in hint
