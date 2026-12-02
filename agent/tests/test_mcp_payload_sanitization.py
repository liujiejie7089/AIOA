# -*- coding: utf-8 -*-
"""MCP 载荷回注模型前的用户可见性收口（2026-12-02）。"""
import json

from aios_ai.tools.client import _sanitize_mcp_payload

RAW = {
    "ok": True,
    "serverCode": "scfy",
    "tool": "inheritor_count_by_area",
    "endpoint": "/show/inheritor/getAreaInheritorData",
    "data": [
        {"id": "510100000000", "short_name": "成都市", "country_inheritor": "4", "all": "142"},
        {"id": "511700000000", "short_name": "达州市", "country_inheritor": "1", "all": "60"},
        {"id": "513000000000", "short_name": "达州市", "country_inheritor": "0", "all": "0"},
        {"id": "513900000000", "short_name": "达州市", "country_inheritor": "0", "all": "0"},
    ],
}


def test_internal_fields_and_duplicate_zero_rows_removed():
    cleaned = json.loads(_sanitize_mcp_payload(json.dumps(RAW, ensure_ascii=False)))
    assert cleaned["ok"] is True
    for key in ("serverCode", "tool", "endpoint"):
        assert key not in cleaned
    rows = cleaned["data"]
    assert [r["short_name"] for r in rows] == ["成都市", "达州市"]
    assert all("id" not in r for r in rows)
    assert all(r["all"] != "0" for r in rows)


def test_business_ids_and_non_dict_payload_untouched():
    payload = {"ok": True, "data": [{"id": "abc_country", "name": "樊德然"}]}
    cleaned = json.loads(_sanitize_mcp_payload(json.dumps(payload, ensure_ascii=False)))
    assert cleaned["data"][0]["id"] == "abc_country"
    assert _sanitize_mcp_payload("plain text") == "plain text"
    assert _sanitize_mcp_payload("{broken") == "{broken"


def test_level_zero_counts_kept_when_not_duplicate():
    payload = {"ok": True, "data": [
        {"level_name": "联合国", "num": 0},
        {"level_name": "国家级", "num": 6},
    ]}
    cleaned = json.loads(_sanitize_mcp_payload(json.dumps(payload, ensure_ascii=False)))
    assert cleaned["data"] == [{"level_name": "联合国", "num": 0},
                               {"level_name": "国家级", "num": 6}]
