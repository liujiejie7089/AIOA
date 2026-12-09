"""关闭思考时的模型选择：不允许继续跑推理模型。

2026-12-09 真机两条证据：
  1. 「四川有哪些国家级非遗代表性项目？按类别说说」关掉思考后 15.7s 被时限截断，
     正文只剩标题 + 一行表头；
  2. 「四川非遗工坊的分布和类别情况怎么样？」开思考时单轮思维链 6269 片、7226 字，整轮 71s。

根因是默认模型 deepseek-reasoner（provider_key=deepseek-reasoner / model=deepseek-v4-pro）：
关掉思考只是**不外发**思维链，模型照样在后台推理，时间一分不少。
注册表里本来就有同厂非推理模型（deepseek），关思考就该用它。
"""
from __future__ import annotations

import copy

import pytest

from aios_ai.config import settings
from aios_ai.llm import (
    _DEFAULT_OVERRIDE,
    _DISABLED_KEYS,
    _MODEL_SORT,
    _REGISTRY_SPEC,
    _VERIFIED_KEYS,
    apply_overrides,
    fast_provider,
    get_provider,
    is_reasoning_provider,
)


@pytest.fixture
def registry(monkeypatch):
    """快照/还原全局注册表，避免测试之间互相污染。"""
    spec = copy.deepcopy(_REGISTRY_SPEC)
    disabled = set(_DISABLED_KEYS)
    verified = set(_VERIFIED_KEYS)
    sort = dict(_MODEL_SORT)
    default = _DEFAULT_OVERRIDE
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    yield
    _REGISTRY_SPEC.clear()
    _REGISTRY_SPEC.update(spec)
    _DISABLED_KEYS.clear()
    _DISABLED_KEYS.update(disabled)
    _VERIFIED_KEYS.clear()
    _VERIFIED_KEYS.update(verified)
    _MODEL_SORT.clear()
    _MODEL_SORT.update(sort)
    import aios_ai.llm as _llm
    _llm._DEFAULT_OVERRIDE = default


def _setup_reasoner_plus_flash():
    apply_overrides([
        {"key": "deepseek-reasoner", "baseUrl": "https://api.deepseek.com",
         "model": "deepseek-v4-pro", "apiKeyEnv": "DEEPSEEK_API_KEY",
         "enabled": True, "isDefault": True, "sort": 100, "verified": True},
        {"key": "deepseek", "baseUrl": "https://api.deepseek.com",
         "model": "deepseek-flash", "apiKeyEnv": "DEEPSEEK_API_KEY",
         "enabled": True, "sort": 90, "verified": True},
        {"key": "dashscope", "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
         "model": "qwen-plus", "apiKeyEnv": "DASHSCOPE_API_KEY",
         "enabled": False, "sort": 80},
    ], default_key="deepseek-reasoner")


def test_reasoning_detected_by_provider_key(registry):
    """标识带 reasoner、模型名不带（deepseek-v4-pro）也必须认出来。

    只按模型名匹配会把它当普通模型 —— 这正是本项目线上的配法。
    """
    _setup_reasoner_plus_flash()
    assert is_reasoning_provider(get_provider("deepseek-reasoner")) is True
    assert is_reasoning_provider(get_provider("deepseek")) is False


def test_fast_mode_switches_to_same_vendor_non_reasoning(registry, monkeypatch):
    """关思考：推理模型 → 同厂非推理模型（base_url 相同）。"""
    monkeypatch.setattr(settings, "agent_fast_model_ref", "")
    _setup_reasoner_plus_flash()
    picked = fast_provider(get_provider("deepseek-reasoner"))
    assert picked.key == "deepseek", picked
    assert picked.model == "deepseek-flash"
    assert is_reasoning_provider(picked) is False


def test_fast_mode_keeps_non_reasoning_untouched(registry, monkeypatch):
    """本来就选了非推理模型 ⇒ 不做任何替换（避免每次挑来挑去）。"""
    monkeypatch.setattr(settings, "agent_fast_model_ref", "")
    _setup_reasoner_plus_flash()
    current = get_provider("deepseek")
    assert fast_provider(current) is current


def test_fast_mode_returns_original_when_no_alternative(registry, monkeypatch):
    """没有可用替代时宁可慢，也不能把回答弄失败。"""
    monkeypatch.setattr(settings, "agent_fast_model_ref", "")
    apply_overrides([
        {"key": "deepseek-reasoner", "baseUrl": "https://api.deepseek.com",
         "model": "deepseek-v4-pro", "apiKeyEnv": "DEEPSEEK_API_KEY",
         "enabled": True, "isDefault": True, "verified": True},
        {"key": "deepseek", "baseUrl": "https://api.deepseek.com",
         "model": "deepseek-flash", "apiKeyEnv": "DEEPSEEK_API_KEY", "enabled": False},
        {"key": "dashscope", "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
         "model": "qwen-plus", "apiKeyEnv": "DASHSCOPE_API_KEY", "enabled": False},
        {"key": "ark", "baseUrl": "https://ark.cn-beijing.volces.com/api/v3",
         "model": "doubao-pro-32k", "apiKeyEnv": "ARK_API_KEY", "enabled": False},
    ], default_key="deepseek-reasoner")
    current = get_provider("deepseek-reasoner")
    assert fast_provider(current).key == "deepseek-reasoner"


def test_thinking_off_payload_only_sent_to_deepseek():
    """`thinking: {"type":"disabled"}` 只对 DeepSeek 下发。

    实测（2026-12-10，deepseek-flash，同一问句）：
      · 下发 → 首字 0.71s、总 1.02s、零 reasoning 片；
      · 不下发 → 首字 7.65s、总 7.66s、1251 片思维链，且思维链**计入 max_tokens**，
        正文只剩 15 字（真机表现就是「表格只剩表头 + 回答已简化」）。
    其它厂商不认这个字段，发了会 400，故按 base_url 收窄。
    """
    from dataclasses import replace

    from aios_ai.llm import Provider
    from aios_ai.llm.upstream import _thinking_off_params

    ds = Provider(key="deepseek", driver="openai_compatible",
                  base_url="https://api.deepseek.com", model="deepseek-flash",
                  api_key_env="DEEPSEEK_API_KEY", thinking_off=True)
    assert _thinking_off_params(ds) == {"thinking": {"type": "disabled"}}
    assert _thinking_off_params(replace(ds, thinking_off=False)) == {}
    assert _thinking_off_params(replace(ds, base_url="https://api.moonshot.cn/v1")) == {}


def test_fast_model_ref_override_wins(registry, monkeypatch):
    """AIOS_FAST_MODEL_REF 显式指定时优先（管理端想固定某个快模型）。"""
    _setup_reasoner_plus_flash()
    apply_overrides([
        {"key": "deepseek-reasoner", "baseUrl": "https://api.deepseek.com",
         "model": "deepseek-v4-pro", "apiKeyEnv": "DEEPSEEK_API_KEY", "enabled": True},
        {"key": "deepseek", "baseUrl": "https://api.deepseek.com",
         "model": "deepseek-flash", "apiKeyEnv": "DEEPSEEK_API_KEY", "enabled": True},
        {"key": "dashscope", "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
         "model": "qwen-plus", "apiKeyEnv": "DASHSCOPE_API_KEY", "enabled": True, "verified": True},
    ], default_key="deepseek-reasoner")
    monkeypatch.setattr(settings, "agent_fast_model_ref", "dashscope")
    picked = fast_provider(get_provider("deepseek-reasoner"))
    assert picked.key == "dashscope", picked
