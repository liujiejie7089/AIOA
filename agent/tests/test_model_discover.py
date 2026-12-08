"""管理端「一键拉取厂商模型」的传输层回归（2026-12-08）。

此前所有异常都回同一句「请检查接入地址与网络是否正常，或稍后重试」，
DNS 错、连接拒绝、超时、非 JSON 返回、厂商不支持 /models 全都无法区分。
本套用桩替换 httpx.AsyncClient，只验证控制流与文案，不碰真实网络。

另一条重要判据：默认 trust_env=False。本机/容器带 HTTP_PROXY 时，
httpx 默认会把厂商 /models 请求悄悄送进代理，这是「拉取失败」的高频来源。
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.main import _describe_discover_error, discover_models

# 旧版笼统文案，任何一条返回都不许再出现。
VAGUE = "请检查接入地址与网络是否正常，或稍后重试"


def run(payload: dict) -> dict:
    return asyncio.run(discover_models(payload))


class _Client:
    """按预设行为回应 /models 的桩；构造参数留档以断言 trust_env / timeout。"""

    last_kwargs: dict = {}

    def __init__(self, **kwargs):
        _Client.last_kwargs = kwargs
        self.behavior = _Client.behavior

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def get(self, url, headers=None):
        assert url.endswith("/models")
        assert headers and headers.get("Authorization", "").startswith("Bearer ")
        if isinstance(self.behavior, BaseException):
            raise self.behavior
        return self.behavior


def install(monkeypatch, behavior):
    _Client.behavior = behavior
    monkeypatch.setattr(httpx, "AsyncClient", _Client)


def payload(**kw):
    base = {"baseUrl": "https://api.example.com/v1", "apiKey": "sk-test"}
    base.update(kw)
    return base


# --------------------------------------------------------------------------- 文案细分


def test_error_messages_are_distinct_and_actionable():
    cases = [
        httpx.ReadTimeout("timed out"),
        httpx.ConnectError("[Errno -3] Temporary failure in name resolution"),
        httpx.ConnectError("[Errno 111] Connection refused"),
        httpx.ProxyError("proxy tunnel failed"),
        httpx.UnsupportedProtocol("Request URL is missing an 'http://' scheme"),
        json.JSONDecodeError("bad", "<html>", 0),
        RuntimeError("something odd"),
    ]
    messages = [_describe_discover_error(exc) for exc in cases]
    assert len(set(messages)) == len(cases), f"错误文案未细分：{messages}"
    assert all(VAGUE not in m for m in messages)
    assert "域名无法解析" in messages[1]
    assert "无法连接接入地址" in messages[2]
    assert "代理" in messages[3]
    assert "不是 JSON" in messages[5]
    assert "手填模型名" in messages[-1]


# --------------------------------------------------------------------------- 正常拉取


@pytest.mark.parametrize("data,expected", [
    ({"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]},
     ["deepseek-chat", "deepseek-reasoner"]),
    ({"models": ["models/qwen-plus", "qwen-plus"]}, ["qwen-plus"]),
    ({"data": {"models": ["glm-4-flash"]}}, ["glm-4-flash"]),
    (["kimi-k3", "kimi-k3"], ["kimi-k3"]),
])
def test_discover_parses_common_vendor_shapes(monkeypatch, data, expected):
    install(monkeypatch, httpx.Response(200, json=data))
    result = run(payload())
    assert result["ok"] is True
    assert result["models"] == expected


def test_discover_defaults_to_direct_connection(monkeypatch):
    install(monkeypatch, httpx.Response(200, json={"data": [{"id": "m"}]}))
    monkeypatch.delenv("AIOS_MODEL_DISCOVER_TRUST_ENV", raising=False)
    result = run(payload())
    assert result["ok"] is True
    assert _Client.last_kwargs["trust_env"] is False
    timeout = _Client.last_kwargs["timeout"]
    assert timeout.connect == 8.0
    assert timeout.read >= 20.0


def test_discover_can_opt_into_system_proxy(monkeypatch):
    install(monkeypatch, httpx.Response(200, json={"data": [{"id": "m"}]}))
    monkeypatch.setenv("AIOS_MODEL_DISCOVER_TRUST_ENV", "1")
    run(payload())
    assert _Client.last_kwargs["trust_env"] is True


def test_discover_accepts_provider_type_alias(monkeypatch):
    """Java 侧传 providerType；agent 必须拿它走密钥兜底，而不是报「未配置密钥」。"""
    from aios_ai import llm

    class _Provider:
        def api_key(self):
            return "sk-from-env"

    seen: dict[str, str] = {}

    def fake_get_provider(key):
        seen["key"] = key
        return _Provider()

    monkeypatch.setattr(llm, "get_provider", fake_get_provider)
    install(monkeypatch, httpx.Response(200, json={"data": [{"id": "m"}]}))
    result = run({"baseUrl": "https://api.example.com/v1", "apiKey": "",
                  "providerType": "deepseek"})
    assert result["ok"] is True
    assert seen["key"] == "deepseek"


# --------------------------------------------------------------------------- 失败降级


def test_discover_404_is_not_a_generic_failure(monkeypatch):
    install(monkeypatch, httpx.Response(404, text='{"error":"not found"}'))
    result = run(payload())
    assert result["ok"] is False
    assert "不提供 OpenAI 兼容的 /models 端点" in result["message"]
    assert "直接输入" in result["message"]


def test_discover_empty_list_has_actionable_hint(monkeypatch):
    install(monkeypatch, httpx.Response(200, json={"data": []}))
    result = run(payload())
    assert result["ok"] is True
    assert result["models"] == []
    assert "空列表" in result["message"]
    assert "手填模型名" in result["message"]


def test_discover_timeout_uses_specific_message(monkeypatch):
    install(monkeypatch, httpx.ReadTimeout("timeout"))
    result = run(payload())
    assert result["ok"] is False
    assert "20 秒" in result["message"]
    assert VAGUE not in result["message"]


def test_discover_dns_error_uses_specific_message(monkeypatch):
    install(monkeypatch, httpx.ConnectError("Temporary failure in name resolution"))
    result = run(payload())
    assert result["ok"] is False
    assert "域名无法解析" in result["message"]


def test_discover_non_json_is_explained(monkeypatch):
    install(monkeypatch, httpx.Response(200, text="<html>login</html>"))
    result = run(payload())
    assert result["ok"] is False
    assert "不是 JSON" in result["message"]


def test_discover_requires_http_base():
    from app.main import GuardError

    with pytest.raises(GuardError) as exc:
        run(payload(baseUrl="ftp://example.com"))
    assert "http/https" in str(exc.value)


def test_discover_requires_key():
    result = run({"baseUrl": "https://api.example.com/v1", "apiKey": ""})
    assert result["ok"] is False
    assert "未配置密钥" in result["message"]
