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


def test_thinking_off_payload_covers_deepseek_and_ark():
    """`thinking: {"type":"disabled"}` 对 DeepSeek 与火山方舟下发，对其它网关不下发。

    实测（2026-12-10，deepseek-flash，同一问句）：
      · 下发 → 首字 0.71s、总 1.02s、零 reasoning 片；
      · 不下发 → 首字 7.65s、总 7.66s、1251 片思维链，且思维链**计入 max_tokens**，
        正文只剩 15 字（真机表现就是「表格只剩表头 + 回答已简化」）。

    ★ 2026-12-11 生产事故：方舟原先被漏掉 —— 它默认 `thinking={"type":"enabled"}`，
    不显式关就是没关，生产豆包 `chunks=377 visible=0`、27.8s 只写 2 字正文。
    """
    from dataclasses import replace

    from aios_ai.llm import Provider
    from aios_ai.llm.upstream import _forget_thinking_unsupported, _thinking_off_params

    _forget_thinking_unsupported()
    ds = Provider(key="deepseek", driver="openai_compatible",
                  base_url="https://api.deepseek.com", model="deepseek-flash",
                  api_key_env="DEEPSEEK_API_KEY", thinking_off=True)
    assert _thinking_off_params(ds) == {"thinking": {"type": "disabled"}}
    assert _thinking_off_params(replace(ds, thinking_off=False)) == {}

    # 火山方舟：base_url 命中 + model 名命中，两条判据都要能触发
    ark = Provider(key="ark", driver="openai_compatible",
                   base_url="https://ark.cn-beijing.volces.com/api/v3",
                   model="doubao-seed-2-1-lite-260915",
                   api_key_env="ARK_API_KEY", thinking_off=True)
    assert _thinking_off_params(ark) == {"thinking": {"type": "disabled"}}

    # 中转网关：base_url 看不出后端，但 model 名露馅 ⇒ 仍下发
    relay = replace(ark, key="relay", base_url="https://my-oneapi.example.com/v1")
    assert _thinking_off_params(relay) == {"thinking": {"type": "disabled"}}

    # 确实不认这个字段的网关不下发（Moonshot / 讯飞星火 spark 含 "ark" 不能误伤）。
    # 注意要连 model 名一起换：只换 base_url 而 model 仍是 deepseek-flash 时，
    # 新判据会按模型名正确地命中（那意味着后端确实是 DeepSeek）。
    assert _thinking_off_params(replace(ds, base_url="https://api.moonshot.cn/v1",
                                        model="moonshot-v1-8k")) == {}
    assert _thinking_off_params(
        replace(ds, base_url="https://spark-api-open.xfyun.cn/v1",
                model="spark-max")) == {}
    # 聚合网关（SiliconFlow）的 org/name 写法不算：它用的是 enable_thinking 布尔
    assert _thinking_off_params(
        replace(ds, base_url="https://api.siliconflow.cn/v1",
                model="deepseek-ai/DeepSeek-V3")) == {}


def test_thinking_off_skipped_after_gateway_rejected_it():
    """被 400 拒过一次的网关，后续轮次不再白吃一次 400（快速模式只有 12s 时限）。"""
    from dataclasses import replace

    from aios_ai.llm import Provider
    from aios_ai.llm.upstream import (
        _forget_thinking_unsupported,
        _remember_thinking_unsupported,
        _thinking_off_params,
    )

    _forget_thinking_unsupported()
    ark = Provider(key="ark", driver="openai_compatible",
                   base_url="https://ark.cn-beijing.volces.com/api/v3",
                   model="doubao-seed-2-1-lite-260915",
                   api_key_env="ARK_API_KEY", thinking_off=True)
    assert _thinking_off_params(ark) == {"thinking": {"type": "disabled"}}

    _remember_thinking_unsupported(ark, '{"error":{"message":"unknown field thinking"}}')
    assert _thinking_off_params(ark) == {}

    # 换个模型不算同一条记忆
    assert _thinking_off_params(replace(ark, model="doubao-pro-32k")) == {
        "thinking": {"type": "disabled"}}

    # 400 与 thinking 无关时不登记（否则会把别的原因误记成「不支持」）
    _forget_thinking_unsupported()
    _remember_thinking_unsupported(ark, '{"error":{"message":"messages is invalid"}}')
    assert _thinking_off_params(ark) == {"thinking": {"type": "disabled"}}
    _forget_thinking_unsupported()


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


def test_reasoning_effort_covers_ark_and_falls_back_when_rejected():
    """★ 2026-12-11（上轮遗留）：生产配的 AIOS_DEEP_REASONING_EFFORT=low 在方舟上恒空转。

    原先 `_supports_reasoning_effort` 只认 deepseek。扩到方舟的前提是**先补 400 兜底**
    （reasoning_effort 原本没有兜底，网关不认就是整轮失败）。
    """
    from dataclasses import replace

    from aios_ai.llm import Provider
    from aios_ai.llm.upstream import (
        _EFFORT_UNSUPPORTED,
        _effort_known_unsupported,
        _forget_thinking_unsupported,
        _remember_effort_unsupported,
        _sampling_params,
        _supports_reasoning_effort,
    )

    _forget_thinking_unsupported()
    _EFFORT_UNSUPPORTED.clear()

    ark = Provider(key="ark", driver="openai_compatible",
                   base_url="https://ark.cn-beijing.volces.com/api/v3",
                   model="doubao-seed-2-1-lite-260915",
                   api_key_env="ARK_API_KEY", reasoning_effort="low")
    assert _supports_reasoning_effort(ark) is True
    assert _sampling_params(ark, 0.3, 1536).get("reasoning_effort") == "low"

    # 被网关拒过一次 ⇒ 后续轮次不再下发（白吃一次 400 在 12s 时限下是实打实的损失）
    _remember_effort_unsupported(ark, '{"error":{"message":"unknown field reasoning_effort"}}')
    assert _effort_known_unsupported(ark) is True
    assert "reasoning_effort" not in _sampling_params(ark, 0.3, 1536)

    # 400 与该字段无关时不登记
    _EFFORT_UNSUPPORTED.clear()
    _remember_effort_unsupported(ark, '{"error":{"message":"messages is invalid"}}')
    assert _effort_known_unsupported(ark) is False
    assert _sampling_params(ark, 0.3, 1536).get("reasoning_effort") == "low"

    # 不认这个字段的网关仍然不下发
    assert _supports_reasoning_effort(
        replace(ark, base_url="https://api.moonshot.cn/v1",
                model="moonshot-v1-8k", reasoning_effort="")) is False
    _EFFORT_UNSUPPORTED.clear()


# —— 2026-12-11 生产事故：非流式 400/422 重发漏传 api_key ——

def test_non_stream_resend_after_400_passes_api_key():
    """★ 生产真机（run_20261211001529_269157，深度时限兜底零产出）：

        深度时限后的快速兜底失败：
        _post_non_stream_once() missing 1 required positional argument: 'max_tokens'

    根因：`_post_non_stream_once` 的 400/422 重发分支漏传 `api_key`
    （签名要 7 个位置参数，那里只传了 6 个）⇒ 只要非流式请求被网关以
    `thinking` / `reasoning_effort` 拒过一次，重发**必然** TypeError。
    深度时限的快模型兜底走的正是非流式 ⇒ 兜底 100% 失败 ⇒ 用户等 74s
    只拿到「没有产出可用内容」。

    旧测试只断言参数组装（`_thinking_off_params`），**没有真正走过重发分支**，
    所以这个笔误没被抓到。本条用假 http client 真跑一次重发。
    """
    import asyncio

    from aios_ai.llm import Provider
    from aios_ai.llm.upstream import (
        _forget_thinking_unsupported,
        _post_non_stream_once,
    )

    class _Resp:
        def __init__(self, status, text="", payload=None):
            self.status_code = status
            self.text = text
            self._payload = payload or {}

        def json(self):
            return self._payload

    class _HTTP:
        def __init__(self, resps):
            self.resps = list(resps)
            self.bodies = []

        async def post(self, url, json=None, headers=None, timeout=None):
            self.bodies.append(json)
            return self.resps.pop(0)

    _forget_thinking_unsupported()
    p = Provider(key="ark", driver="openai_compatible",
                 base_url="https://ark.cn-beijing.volces.com/api/v3",
                 model="doubao-seed-2-1-lite-260915",
                 api_key_env="ARK_API_KEY", thinking_off=True)
    http = _HTTP([
        _Resp(400, '{"error":{"message":"unknown field thinking"}}'),
        _Resp(200, payload={"choices": [{"message": {"content": "ok"}}], "usage": {}}),
    ])

    msg, _usage = asyncio.run(_post_non_stream_once(
        http, p, "sk-test-key", [{"role": "user", "content": "hi"}],
        None, 0.3, 512))

    assert msg.get("content") == "ok"
    assert len(http.bodies) == 2, http.bodies
    # 第一次带 thinking，第二次必须去掉
    assert "thinking" in http.bodies[0]
    assert "thinking" not in http.bodies[1]
    _forget_thinking_unsupported()


def test_stream_resend_after_400_passes_api_key():
    """流式那条重发分支同样要真跑一次 —— 两个分支是分别写的，笔误只可能出现在一处。"""
    import asyncio

    from aios_ai.llm import Provider
    from aios_ai.llm.upstream import _forget_thinking_unsupported, _post_stream_once

    class _Resp:
        def __init__(self, status, text=""):
            self.status_code = status
            self.text = text

        async def aread(self):
            return self.text.encode("utf-8")

        async def aiter_lines(self):
            if False:                      # pragma: no cover - 占位，保证是 async gen
                yield ""

    class _CM:
        def __init__(self, resp):
            self.resp = resp

        async def __aenter__(self):
            return self.resp

        async def __aexit__(self, *a):
            return False

    class _HTTP:
        def __init__(self, resps):
            self.resps = list(resps)
            self.bodies = []

        def stream(self, method, url, json=None, headers=None, timeout=None):
            self.bodies.append(json)
            return _CM(self.resps.pop(0))

    _forget_thinking_unsupported()
    p = Provider(key="ark", driver="openai_compatible",
                 base_url="https://ark.cn-beijing.volces.com/api/v3",
                 model="doubao-seed-2-1-lite-260915",
                 api_key_env="ARK_API_KEY", thinking_off=True)
    http = _HTTP([
        _Resp(400, '{"error":{"message":"unknown field thinking"}}'),
        _Resp(200),
    ])

    async def _drain():
        out = []
        async for item in _post_stream_once(http, p, "sk-test-key",
                                            [{"role": "user", "content": "hi"}],
                                            None, 0.3, 512):
            out.append(item)
        return out

    # 只关心「不因漏参抛 TypeError」；第二次响应是空流也无所谓
    asyncio.run(_drain())
    assert len(http.bodies) == 2, http.bodies
    assert "thinking" in http.bodies[0]
    assert "thinking" not in http.bodies[1]
    _forget_thinking_unsupported()
