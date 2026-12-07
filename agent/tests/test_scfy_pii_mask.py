# -*- coding: utf-8 -*-
"""非遗 MCP 脱敏闸门：数值型敏感字段也必须掩码（full-audit-2026-12-07 M7）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MCP_HUB = ROOT / "mcp-hub"
if str(MCP_HUB) not in sys.path:
    sys.path.insert(0, str(MCP_HUB))

from mcp_hub.scfy import server  # noqa: E402


def test_numeric_pii_values_are_masked():
    """上游把 phone/postcode/id_card 序列化为 JSON number 时不能原样透传。"""
    # 注意：字段名不能含 address —— _PII_KEY_RE 命中 address 是刻意设计（个人住址），
    # 用 shop_location 这类业务字段验证「非敏感字段不被误伤」。
    raw = {"phone": 13800001234, "postcode": 610072,
           "name": "张三", "shop_location": "成都市青羊区浣花南路1号"}
    out = server._mask_pii(raw)
    assert out["phone"] != raw["phone"], "数值型手机号漏脱敏"
    assert out["phone"].endswith("34") and "*" in out["phone"]
    assert out["postcode"] != raw["postcode"]
    assert out["postcode"].endswith("72") and "*" in out["postcode"]
    # 非敏感业务字段必须原样保留（防止为脱敏而误伤）
    assert out["name"] == "张三"
    assert out["shop_location"] == raw["shop_location"]


def test_string_pii_still_masked_and_empty_unchanged():
    out = server._mask_pii({"id_card": "510103194303203010", "phone": ""})
    assert "*" in out["id_card"] and out["id_card"].endswith("10")
    assert out["phone"] == ""
