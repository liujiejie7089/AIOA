"""模型 API Key 的 HTTP 头编码校验（2026-11-29 生产事故回归）。

事故：用户把含中文的描述填进「模型账号 → API Key」，`Authorization: Bearer <key>`
在 httpx `_normalize_header_value` 里 `value.encode("ascii")` 抛 UnicodeEncodeError，
被 facade 兜底成 MODEL_STREAM_ERROR（「生成过程中断」），管理员无从下手。

修复：发请求前 `_assert_ascii_key()` 拦下，映射 MODEL_AUTH_FAILED（401，不可重试），
文案指向「我的 → 模型账号」，且原始 Key 只进日志的形态统计、不进日志正文。
"""
from __future__ import annotations

import asyncio
import logging

import pytest

from aios_ai.llm import upstream


class _Provider:
    """只带 _max_attempts 用到的字段，避免依赖真实注册表。"""
    retry_attempts = 3


def test_ascii_key_passes():
    # 常见形态：sk- / 十六进制 / 含 ._-/= 都应放行
    for key in ("sk-proj-abcd1234", "abcdef0123456789", "a.b-c_d=e", ""):
        upstream._assert_ascii_key(key)


def test_chinese_key_raises_auth_failed():
    with pytest.raises(upstream.UpstreamError) as ei:
        upstream._assert_ascii_key("sk-中文密钥-abcd")
    exc = ei.value
    assert exc.status == 401
    assert exc.retryable is False
    assert exc.error_code == "MODEL_AUTH_FAILED"


def test_chinese_key_payload_has_actionable_suggestion():
    with pytest.raises(upstream.UpstreamError) as ei:
        upstream._assert_ascii_key("ab四川非遗abcd")
    payload = ei.value.payload
    assert payload["code"] == "MODEL_AUTH_FAILED"
    assert payload["retryable"] is False
    assert "模型账号" in payload["suggestion"]
    # 原始 Key 绝不能出现在可外发载荷里
    assert "四川非遗" not in str(payload)


def test_chinese_key_log_never_contains_plaintext(caplog):
    with caplog.at_level(logging.WARNING, logger="aios.ai.llm"):
        with pytest.raises(upstream.UpstreamError):
            upstream._assert_ascii_key("sk-超级密钥-1234")
    text = caplog.text
    assert "超级密钥" not in text
    assert "非 ASCII" in text
    assert "len=" in text


def test_stream_path_rejects_before_any_http_call(monkeypatch):
    """校验在重试循环之外：中文 Key 时不得触碰 httpx，也不得重试。"""
    calls = []

    async def _should_not_be_called(*args, **kwargs):
        calls.append(1)
        raise AssertionError("不应发起上游请求")

    monkeypatch.setattr(upstream, "_post_stream_once", _should_not_be_called)
    provider = _Provider()

    async def _drain():
        async for _ in upstream._post_stream(None, provider, "sk-中文-abcd", [], None):
            pass

    with pytest.raises(upstream.UpstreamError) as ei:
        asyncio.run(_drain())
    assert ei.value.error_code == "MODEL_AUTH_FAILED"
    assert calls == []


def test_non_stream_path_rejects_before_any_http_call(monkeypatch):
    calls = []

    async def _should_not_be_called(*args, **kwargs):
        calls.append(1)
        raise AssertionError("不应发起上游请求")

    monkeypatch.setattr(upstream, "_post_non_stream_once", _should_not_be_called)
    provider = _Provider()
    with pytest.raises(upstream.UpstreamError) as ei:
        asyncio.run(upstream._post_non_stream(None, provider, "sk-中文-abcd", [], None))
    assert ei.value.error_code == "MODEL_AUTH_FAILED"
    assert calls == []
