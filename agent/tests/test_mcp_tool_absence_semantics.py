# -*- coding: utf-8 -*-
"""MCP 工具查不到时，三种原因的区分（2026-12-10 真机）。

背景：租户被停用/未接入后，该连接器整块不出现 manifest 里，工具自然查不到。
旧实现只有一句「MCP 工具不存在或服务器未就绪」，`heritage_query` 再把它收敛成
「非遗数据源暂时不可用，请稍后重试」—— 用户和模型都以为是上游挂了，
于是继续重试/降级，而真实原因是「本租户没开这个能力」，属安全闸门，不能重试也不能联网绕。

本文件锁四件事（判据全部取 `ToolClient.invoke` 的返回，不另写预期）：
  1. 清单拉成功但没有该连接器 ⇒ accessDenied=True + 文案指向「接入受控」；
  2. 有该连接器但没这个工具 ⇒ 仍是「工具不存在」，**不得**误报接入受控；
  3. 清单拉失败 ⇒ 「MCP 网关不可用」，也不是接入受控；
  4. 从没拉过清单 ⇒ 无从判断，保持旧文案且 accessDenied=False（不猜）。
外加一条端到端：heritage_query 拿到 accessDenied 时必须回 mode=denied。
"""
from __future__ import annotations

import asyncio
from unittest.mock import patch

from aios_ai.config import settings
from aios_ai.tools import heritage_query as heritage_tool
from aios_ai.tools.client import ToolClient


def _client(token: str, manifest=None) -> ToolClient:
    return ToolClient("http://x", token, mcp_manifest=manifest)


def _list(client: ToolClient, manifest=None) -> None:
    """真正跑一次 list_mcp_tools，让「清单里有哪些 server」被记下来。"""
    class _FakeMCPClient:
        def __init__(self, connections, **kwargs):
            self._connections = connections

        async def get_tools(self):
            return []

    client._mcp_manifest = manifest if manifest is not None else []
    with patch.object(settings, "mcp_hub_enabled", True), \
            patch("aios_ai.tools.client.MultiServerMCPClient", _FakeMCPClient):
        asyncio.run(client.list_mcp_tools())


def test_server_absent_from_manifest_reports_access_denied():
    """租户没接入 scfy ⇒ 清单里根本没有 scfy ⇒ 必须是「接入受控」结构化信号。"""
    c = _client("tok-absent")
    _list(c, manifest=[{"code": "wecom_cli", "url": "http://h/mcp"}])
    out = asyncio.run(c.invoke("mcp__scfy__project_count_by_area", {}))
    assert out.ok is False
    assert out.accessDenied is True, "未接入必须给结构化 accessDenied，否则会被当上游故障重试"
    assert "接入受控" in (out.error or "")


def test_empty_manifest_also_reports_access_denied():
    """清单为空（一个连接器都没有）同样是接入受控，不能被 ``not servers`` 早返回吞掉。"""
    c = _client("tok-empty")
    _list(c, manifest=[])
    out = asyncio.run(c.invoke("mcp__scfy__project_count_by_area", {}))
    assert out.accessDenied is True
    assert "接入受控" in (out.error or "")


def test_tool_missing_but_server_present_is_not_access_denied():
    """有 scfy 但没这个工具 ⇒ 是「工具名不对」，不能误报成接入受控。"""
    c = _client("tok-present")
    _list(c, manifest=[{"code": "scfy", "url": "http://h/mcp"}])
    out = asyncio.run(c.invoke("mcp__scfy__no_such_tool", {}))
    assert out.ok is False
    assert out.accessDenied is False
    assert "工具不存在" in (out.error or "")


def test_gateway_error_is_reported_as_gateway_not_access_denied():
    """清单拉取失败（hub 挂了）⇒ 「网关不可用」，同样不能报接入受控。"""
    c = _client("tok-gateway")
    c.mcp_error = "ConnectError: refused"
    out = asyncio.run(c.invoke("mcp__scfy__project_count_by_area", {}))
    assert out.accessDenied is False
    assert "网关不可用" in (out.error or "")


def test_never_listed_keeps_legacy_message():
    """没拉过清单就无从判断，保持旧文案且不猜 accessDenied。"""
    c = _client("tok-never-listed")
    out = asyncio.run(c.invoke("mcp__scfy__project_count_by_area", {}))
    assert out.ok is False
    assert out.accessDenied is False
    assert "未就绪" in (out.error or "")


def test_heritage_query_turns_access_denied_into_mode_denied():
    """端到端：heritage_query 必须把接入受控回成 mode=denied，而不是「数据源不可用」。"""
    from aios_ai.tools.client import ToolOutcome

    async def _deny(name, args):
        return ToolOutcome(name=name, arguments=args, ok=False, accessDenied=True,
                           error="接入受控：「scfy」未对当前租户开放")

    data = asyncio.run(heritage_tool.invoke(
        {"area": "泸州市", "level": "country", "limit": 2}, invoke_fn=_deny))
    assert data["ok"] is False
    assert data["mode"] == "denied", f"期望 mode=denied，实际 {data.get('mode')}"
    assert "接入受控" in (data.get("error") or "")
