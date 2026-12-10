# -*- coding: utf-8 -*-
"""工坊 ``cityName`` 必填性契约（2026-12-11，坑 208）。

背景：``catalog.json`` 原先把 13 个 shop 工具的 ``cityName`` 全列入 ``required``，
而同一条 description 写着「不传该参数表示全省数据」—— schema 与描述自相矛盾。
``server._make_tool_fn`` 按 ``required`` 决定参数有没有默认值 ⇒ FastMCP 生成的
inputSchema **强制模型必须传** ⇒ 模型层面无法一次查全省，只能逐市州枚举
⇒ 用户拿到「只有几个市州」的表却以为是全省（静默覆盖不全，不报错）。

真源是 Java ``ScfyCatalog``（``ScfyMcpCatalogExportTest`` 导出）。本测试锁死导出物的形状，
防止下一次导出时静默回退 —— 回退不会让任何现有测试变红，只会让模型重新开始枚举市州。

实测依据（``mcp-hub/_probe_shop_cityname.py``，2026-12-11）：13 个接口里 12 个不传即返回
全省数据，只有 ``/areaMapChart`` 返回 ``code=500``。
"""
from __future__ import annotations

import json
from pathlib import Path

_CATALOG = Path(__file__).resolve().parent.parent / "mcp_hub" / "scfy" / "catalog.json"

# 唯一实测必填的 shop 接口（不传 cityName 上游返回 code=500）
_REQUIRED_CITY_NAME = {"shop_area_map_chart"}


def _shop_tools() -> list[dict]:
    data = json.loads(_CATALOG.read_text(encoding="utf-8"))
    return [t for t in data["tools"] if str(t["id"]).startswith("shop_")]


def test_shop_tools_all_declare_city_name():
    tools = _shop_tools()
    assert len(tools) == 13, f"shop 工具应为 13 个，实际 {len(tools)}"
    for t in tools:
        props = t["inputSchema"].get("properties") or {}
        assert "cityName" in props, f"{t['id']} 缺少 cityName 参数"


def test_only_area_map_chart_requires_city_name():
    """12 个可选（不传=全省）+ 1 个必填（不传 code=500）。"""
    for t in _shop_tools():
        required = set(t["inputSchema"].get("required") or [])
        expect = t["id"] in _REQUIRED_CITY_NAME
        assert ("cityName" in required) is expect, (
            f"{t['id']} 的 cityName required 应为 {expect}，实际 required={sorted(required)}"
        )


def test_area_map_chart_description_does_not_claim_province_without_city():
    """必填接口的描述不能再写「不传该参数表示全省数据」—— 那句话对它 是假的。"""
    for t in _shop_tools():
        props = t["inputSchema"].get("properties") or {}
        desc = str((props.get("cityName") or {}).get("description") or "")
        if t["id"] in _REQUIRED_CITY_NAME:
            assert "不传该参数表示全省数据" not in desc, (
                f"{t['id']} 必填 cityName，描述却仍声称不传是全省：{desc}")
            # 必须明确交代「不传会怎样」，否则模型看到 optional 会直接省掉这个参数
            assert "必须传" in desc or "必填" in desc, (
                f"{t['id']} 的描述应写明该参数必须传：{desc}")
            assert "500" in desc, f"{t['id']} 的描述应写明不传的上游错误码：{desc}"
        else:
            assert "不传该参数表示全省数据" in desc, (
                f"{t['id']} 可选，描述应保留「不传表示全省」：{desc}")
