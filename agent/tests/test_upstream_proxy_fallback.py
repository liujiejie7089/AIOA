# -*- coding: utf-8 -*-
"""模型请求代理故障 → 直连兜底（2026-12-09 真机 run_20261209211346_830420）。

本机代理端口变化后 httpx 持有旧端口，三次重试全是 ProxyError 502；
不能只靠「重试同一 client」。本套锁住两条纪律：
  · 未吐任何内容 ⇒ 立刻换 trust_env=False 的直连 client 重试；
  · 已吐出 delta ⇒ 绝不重试（否则同一段回答出现两次）。
"""
from __future__ import annotations

import asyncio

import httpx

from aios_ai.llm import upstream


class Provider:
    key = "test"
    model = "test-model"
    base_url = "https://example.invalid/v1"

    def api_key(self) -> str:
        return "sk-test"


def test_proxy_error_retries_directly_without_pre_content(monkeypatch):
    clients: list[httpx.AsyncClient] = []

    async def fake_once(client, provider, key, messages, tools,
                        temperature, max_tokens=None):
        clients.append(client)
        if len(clients) == 1:
            raise httpx.ProxyError("502 Bad Gateway")
        yield ("delta", "直连成功")
        yield ("done", {"role": "assistant", "content": "直连成功"}, {})

    monkeypatch.setattr(upstream, "_post_stream_once", fake_once)
    monkeypatch.setattr(upstream, "_proxy_env_present", lambda: True)

    async def run():
        async with httpx.AsyncClient() as client:
            return [item async for item in upstream._stream_primary(
                client, Provider(), "sk-test", [], None)]

    items = asyncio.run(run())
    assert len(clients) == 2, "代理失败后必须换一个直连 client 重试"
    assert any(i[0] == "delta" and i[1] == "直连成功" for i in items)


def test_proxy_error_after_delta_never_retries(monkeypatch):
    calls = 0

    async def fake_once(client, provider, key, messages, tools,
                        temperature, max_tokens=None):
        nonlocal calls
        calls += 1
        yield ("delta", "第一段")
        raise httpx.ProxyError("502 Bad Gateway")

    monkeypatch.setattr(upstream, "_post_stream_once", fake_once)
    monkeypatch.setattr(upstream, "_proxy_env_present", lambda: True)

    async def run():
        async with httpx.AsyncClient() as client:
            return [item async for item in upstream._stream_primary(
                client, Provider(), "sk-test", [], None)]

    try:
        asyncio.run(run())
    except httpx.ProxyError:
        pass
    else:
        raise AssertionError("已吐出正文后应当原样抛出，不能吞掉")
    assert calls == 1, "已吐出正文 ⇒ 绝不能重试（会造成回答重复）"


def test_no_proxy_env_keeps_original_behavior(monkeypatch):
    calls = 0

    async def fake_once(client, provider, key, messages, tools,
                        temperature, max_tokens=None):
        nonlocal calls
        calls += 1
        raise httpx.ProxyError("502 Bad Gateway")
        yield  # pragma: no cover - 保持 async generator 形态

    monkeypatch.setattr(upstream, "_post_stream_once", fake_once)
    monkeypatch.setattr(upstream, "_proxy_env_present", lambda: False)

    async def run():
        async with httpx.AsyncClient() as client:
            return [item async for item in upstream._stream_primary(
                client, Provider(), "sk-test", [], None)]

    try:
        asyncio.run(run())
    except httpx.ProxyError:
        pass
    else:
        raise AssertionError("无代理环境应维持原行为")
    assert calls >= 1
