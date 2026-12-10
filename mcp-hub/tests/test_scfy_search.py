# -*- coding: utf-8 -*-
"""scfy 服务端分页搜索：停止条件、去重、过滤。

这些用例只测纯逻辑（不联网、不依赖 FastMCP）：``fetch_page`` 是注入的协程。
"""
from __future__ import annotations

import asyncio

from mcp_hub.scfy import search


def run(coro):
    return asyncio.run(coro)


def test_finds_match_on_second_page():
    pages = {
        1: {"dataList": [{"project_base_id": "p1", "project_name": "蜀绣"}], "totalCount": 2},
        2: {"dataList": [{"project_base_id": "p2", "project_name": "蜀锦织造技艺"}],
            "totalCount": 2},
    }
    calls: list[tuple[int, int]] = []

    async def fetch(page: int, size: int) -> dict:
        calls.append((page, size))
        return pages.get(page, {"dataList": []})

    result = run(search.paged_search(
        fetch, search.project_matcher("蜀锦"), limit=10, page_size=1, max_pages=4))

    assert [r["project_base_id"] for r in result["rows"]] == ["p2"]
    assert calls == [(1, 1), (2, 1)]
    assert result["pages"] == 2
    assert result["scanned"] == 2
    assert result["total"] == 2
    assert result["complete"] is True
    assert result["truncated"] is False


def test_stops_on_empty_page_when_total_is_missing():
    pages = {1: {"dataList": [{"id": "a"}]}, 2: {"dataList": []}}
    calls: list[int] = []

    async def fetch(page: int, size: int) -> dict:
        calls.append(page)
        return pages.get(page, {"dataList": []})

    result = run(search.paged_search(
        fetch, lambda row: True, limit=10, page_size=1, max_pages=5))

    assert [r["id"] for r in result["rows"]] == ["a"]
    assert calls == [1, 2]
    assert result["pages"] == 2
    assert result["complete"] is True
    assert result["truncated"] is False


def test_max_pages_truncates_honestly():
    async def fetch(page: int, size: int) -> dict:
        return {"dataList": [{"id": str(page)}], "totalCount": 10}

    result = run(search.paged_search(
        fetch, lambda row: False, limit=10, page_size=1, max_pages=2))

    assert result["pages"] == 2
    assert result["scanned"] == 2
    assert result["total"] == 10
    assert result["complete"] is False
    assert result["truncated"] is True


def test_budget_stops_scan_before_max_pages():
    now = [0.0]

    def clock() -> float:
        return now[0]

    async def fetch(page: int, size: int) -> dict:
        now[0] += 1.0
        return {"dataList": [{"id": str(page)}], "totalCount": 100}

    result = run(search.paged_search(
        fetch, lambda row: False, limit=10, page_size=1, max_pages=10,
        budget_s=2.5, clock=clock))

    assert result["pages"] == 3
    assert result["scanned"] == 3
    assert result["complete"] is False
    assert result["truncated"] is True


def test_deduplicates_rows_across_pages():
    async def fetch(page: int, size: int) -> dict:
        if page == 1:
            return {"dataList": [{"id": "same"}, {"id": "same"}], "totalCount": 2}
        return {"dataList": []}

    result = run(search.paged_search(
        fetch, lambda row: True, limit=10, page_size=100, max_pages=3))

    assert len(result["rows"]) == 1
    assert result["complete"] is True


def test_limit_stops_early_and_marks_truncated():
    async def fetch(page: int, size: int) -> dict:
        return {"dataList": [{"id": f"{page}-{i}"} for i in range(3)],
                "totalCount": 100}

    result = run(search.paged_search(
        fetch, lambda row: True, limit=2, page_size=3, max_pages=4))

    assert len(result["rows"]) == 2
    assert result["pages"] == 1
    assert result["complete"] is False
    assert result["truncated"] is True


def test_project_matcher_keyword_level_category():
    match = search.project_matcher("蜀锦", level="country", category="传统技艺")

    assert match({"project_name": "蜀锦织造技艺", "level_name": "国家级",
                  "project_type": "传统技艺"})
    assert not match({"project_name": "蜀绣", "level_name": "国家级",
                      "project_type": "传统技艺"})
    assert not match({"project_name": "蜀锦", "level_name": "省级",
                      "project_type": "传统技艺"})
    assert not match({"project_name": "蜀锦", "level_name": "国家级",
                      "project_type": "传统音乐"})
    # 行内没有门类字段时不能假装筛过：保留
    assert match({"project_name": "蜀锦", "level_name": "国家级"})


def test_inheritor_matcher_keyword_level():
    match = search.inheritor_matcher("樊", level="country")

    assert match({"name": "樊德然", "level_name": "国家级"})
    assert not match({"name": "张三", "level_name": "国家级"})
    assert not match({"name": "樊德然", "level_name": "省级"})


def test_area_alias_is_normalized():
    assert search.normalize_area("泸州") == "泸州市"
    assert search.normalize_area("甘孜") == "甘孜州"
    assert search.normalize_area("成都市") == "成都市"
    assert search.normalize_area("") == ""


def test_catalog_exposes_meta_search_tools():
    from mcp_hub.scfy import catalog

    ids = {t["id"] for t in catalog.TOOLS}
    assert {"project_search", "inheritor_search"} <= ids
    assert catalog.tool_count() == len(catalog.TOOLS) == 86
    for meta in catalog.META_TOOLS:
        assert meta["kind"] == "meta"
        assert "path" not in meta
        assert meta["inputSchema"]["required"] == ["keyword"]


def test_meta_tool_schemas_are_model_facing():
    from mcp_hub.scfy import catalog

    project = catalog.BY_NAME["project_search"]
    inheritor = catalog.BY_NAME["inheritor_search"]
    assert set(project["inputSchema"]["properties"]) >= {
        "keyword", "area", "level", "category", "limit"}
    assert set(inheritor["inputSchema"]["properties"]) >= {
        "keyword", "area", "level", "limit"}
    assert project["read_only"] is True
    assert inheritor["read_only"] is True
