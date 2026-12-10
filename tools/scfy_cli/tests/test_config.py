# -*- coding: utf-8 -*-
"""入库客户端的配置口径：默认域名 + AIOS_SCFY_BASE_URL / SCFY_HTTP_TIMEOUT。"""
from scfy_cli.client import DEFAULT_BASE_URL, ScfyClient


def test_none_base_url_uses_default():
    assert ScfyClient(base_url=None).base_url == DEFAULT_BASE_URL


def test_env_base_url_overrides_default(monkeypatch):
    monkeypatch.setenv("AIOS_SCFY_BASE_URL", "http://example.test/scfy/")
    assert ScfyClient(base_url=None).base_url == "http://example.test/scfy"


def test_env_timeout_overrides_default(monkeypatch):
    monkeypatch.setenv("SCFY_HTTP_TIMEOUT", "7.5")
    assert ScfyClient(base_url=None).timeout == 7.5
