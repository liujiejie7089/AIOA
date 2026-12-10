# -*- coding: utf-8 -*-
"""hub 工具层：授权、分页结果归一、脱敏、截断提示。"""
from __future__ import annotations

import asyncio
import json

from mcp_hub.scfy import server


def _patch_common(monkeypatch, pages, *, verdict=None, fetched=None):
    async def authorize(ctx, tool):
        return verdict or server._Verdict(True)

    async def fetch(base, path, area, page, size):
        if fetched is not None:
            fetched.append({"base": base, "path": path, "area": area,
                            "page": page, "size": size})
        return pages.get(page, {"dataList": []})

    monkeypatch.setattr(server, "_authorize", authorize)
    monkeypatch.setattr(server, "_fetch_search_page", fetch)
    monkeypatch.setattr(server, "_cache_get", lambda key: None)
    monkeypatch.setattr(server, "_cache_put", lambda key, value: None)
    monkeypatch.setattr(server, "_SEARCH_PAGE_SIZE", 1)
    monkeypatch.setattr(server, "_SEARCH_MAX_PAGES", 4)
    monkeypatch.setattr(server, "_SEARCH_BUDGET_MS", 6000)
    monkeypatch.setattr(server, "_SEARCH_MAX_RESULTS", 50)


def test_run_search_returns_matches_and_scan_metadata(monkeypatch):
    pages = {
        1: {"dataList": [{"project_base_id": "p1", "project_name": "蜀绣"}],
            "totalCount": 2},
        2: {"dataList": [{"project_base_id": "p2", "project_name": "蜀锦织造技艺"}],
            "totalCount": 2},
    }
    _patch_common(monkeypatch, pages)

    out = asyncio.run(server._run_search(
        None, "project_search", "project", "蜀锦", "", "", "", 10))

    assert out["ok"] is True
    assert out["source"] == "scfy"
    assert out["tool"] == "project_search"
    assert [r["project_base_id"] for r in out["data"]["dataList"]] == ["p2"]
    assert out["data"]["scannedCount"] == 2
    assert out["data"]["totalCount"] == 2
    assert out["data"]["pages"] == 2
    assert out["data"]["truncated"] is False


def test_run_search_normalizes_area_alias(monkeypatch):
    fetched: list[dict] = []
    _patch_common(monkeypatch, {1: {"dataList": [], "totalCount": 0}},
                  fetched=fetched)

    asyncio.run(server._run_search(
        None, "project_search", "project", "蜀锦", "泸州", "", "", 10))

    assert fetched[0]["area"] == "泸州市"


def test_run_search_requires_keyword(monkeypatch):
    fetched: list[dict] = []
    _patch_common(monkeypatch, {}, fetched=fetched)

    out = asyncio.run(server._run_search(
        None, "project_search", "project", "   ", "", "", "", 10))

    assert out["ok"] is False
    assert "keyword" in out["errors"]
    assert fetched == []


def test_run_search_denied_never_fetches_upstream(monkeypatch):
    fetched: list[dict] = []
    _patch_common(monkeypatch, {}, verdict=server._Verdict(False, "机构范围不符"),
                  fetched=fetched)

    out = asyncio.run(server._run_search(
        None, "project_search", "project", "蜀锦", "", "", "", 10))

    assert out["ok"] is False
    assert out["accessDenied"] is True
    assert fetched == []


def test_run_search_marks_truncated_when_max_pages_hit(monkeypatch):
    pages = {
        page: {"dataList": [{"project_base_id": str(page), "project_name": "无关"}],
               "totalCount": 100}
        for page in range(1, 10)
    }
    _patch_common(monkeypatch, pages)
    monkeypatch.setattr(server, "_SEARCH_MAX_PAGES", 2)

    out = asyncio.run(server._run_search(
        None, "project_search", "project", "蜀锦", "", "", "", 10))

    assert out["ok"] is True
    assert out["data"]["dataList"] == []
    assert out["data"]["scannedCount"] == 2
    assert out["data"]["pages"] == 2
    assert out["data"]["truncated"] is True
    assert any("未命中不代表不存在" in w for w in out["warnings"])


def test_run_search_masks_pii_and_adds_category_warning(monkeypatch):
    pages = {1: {"dataList": [{"project_base_id": "p1", "project_name": "蜀锦",
                               "project_type": "传统技艺", "phone": "13800138000"}],
                 "totalCount": 1}}
    _patch_common(monkeypatch, pages)

    out = asyncio.run(server._run_search(
        None, "project_search", "project", "蜀锦", "", "", "传统技艺", 10))

    blob = json.dumps(out, ensure_ascii=False)
    assert "13800138000" not in blob
    assert out["piiMasked"] >= 1
    assert any("门类" in w for w in out["warnings"])


def test_build_server_registers_meta_tools():
    from mcp_hub.scfy import catalog

    srv = server.build_server()
    tools = asyncio.run(srv.list_tools())
    names = {t.name for t in tools}
    assert {"project_search", "inheritor_search"} <= names
    assert len(tools) == catalog.tool_count() == 86


def test_meta_tool_callable_through_fastmcp(monkeypatch):
    _patch_common(monkeypatch, {
        1: {"dataList": [{"project_base_id": "p1", "project_name": "蜀锦"}],
            "totalCount": 1}})
    srv = server.build_server()
    result = asyncio.run(srv.call_tool(
        "project_search", {"keyword": "蜀锦", "area": "四川省"}))
    content = result if isinstance(result, list) else getattr(result, "content", [])
    text = next((getattr(c, "text", "") for c in content if getattr(c, "text", "")), "")
    payload = json.loads(text)
    assert payload["ok"] is True
    assert payload["data"]["dataList"][0]["project_name"] == "蜀锦"


def test_run_search_does_not_cache_truncated_result(monkeypatch):
    pages = {
        page: {"dataList": [{"project_base_id": str(page), "project_name": "无关"}],
               "totalCount": 100}
        for page in range(1, 5)
    }
    _patch_common(monkeypatch, pages)
    monkeypatch.setattr(server, "_SEARCH_MAX_PAGES", 2)
    put_calls: list[dict] = []
    monkeypatch.setattr(server, "_cache_put",
                        lambda key, value: put_calls.append(value))

    out = asyncio.run(server._run_search(
        None, "project_search", "project", "蜀锦", "", "", "", 10))

    assert out["data"]["truncated"] is True
    assert put_calls == []


def test_run_search_cache_hit_skips_fetch(monkeypatch):
    cached = {"ok": True, "serverCode": "scfy", "tool": "project_search",
              "source": "scfy", "data": {"dataList": [], "totalCount": 0}}
    fetched: list[dict] = []
    _patch_common(monkeypatch, {}, fetched=fetched)
    monkeypatch.setattr(server, "_cache_get", lambda key: cached)

    out = asyncio.run(server._run_search(
        None, "project_search", "project", "蜀锦", "", "", "", 10))

    assert out["cacheHit"] is True
    assert fetched == []
