# -*- coding: utf-8 -*-
"""模型不可用时「自动切到已校验的其他模型」——候选列表单测（2026-12-09）。

## 为什么要有这一层

旧逻辑只有一个降级目标：环境变量 `AIOS_MODEL_FALLBACK_REF`。没配就**完全不降级**，
于是真机上出现过「默认模型余额耗尽 ⇒ 每轮 402 ⇒ 全站不可用，而库里另外两个模型
明明打得通」——要靠运维提前预知并配好环境变量才能救。可用性不该依赖这种预知。

现在的候选顺序：
  1. `AIOS_MODEL_FALLBACK_REF` 显式指定的（运维口径优先，与旧行为逐字兼容）；
  2. 管理端**连通性校验通过**（verified）的其他模型，按 sort 升序。

## 这几个用例守的是什么

  C1 没配环境变量时，仍然能给出候选（这是本次新增能力的核心）
  C2 排除当前模型自己（否则会「降级到自己」，白等一轮超时）
  C3 没有 Key 的模型不进候选（降级到一个同样打不通的，只是把报错从 A 换成 B）
  C4 verified=False 的不进候选（enabled 只代表「管理员没停用」）
  C5 配了 FALLBACK_REF 时它排第一（运维口径优先）
  C6 FALLBACK_REF 指向不可用模型时跳过它、继续用 verified 的（不是直接放弃）
  C7 limit 生效（每多试一个就多等一次上游响应，用户等不起）
  C8 一个候选都没有时返回空列表（调用方据此原样抛出原始错误）
"""
from __future__ import annotations

import pytest

from aios_ai.llm import apply_overrides, fallback_keys, upstream

# 三个模型的「管理端下发」形态：两个已校验、一个有 Key 但没校验、一个没 Key。
ENTRIES = [
    {"key": "deepseek", "baseUrl": "https://api.deepseek.com", "model": "deepseek-chat",
     "apiKey": "sk-deep", "enabled": True, "verified": True, "sort": 1},
    {"key": "dashscope", "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "model": "qwen-plus", "apiKey": "sk-dash", "enabled": True, "verified": True,
     "sort": 2, "isDefault": True},
    {"key": "ark", "baseUrl": "https://ark.cn-beijing.volces.com/api/v3",
     "model": "doubao-pro-32k", "apiKey": "", "enabled": True, "verified": False, "sort": 3},
]


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """每个用例从干净状态出发：apply_overrides 改的是进程级全局注册表。"""
    import aios_ai.llm as L
    saved = (dict(L._REGISTRY_SPEC), set(L._DISABLED_KEYS), dict(L._API_KEY_OVERRIDES),
             L._DEFAULT_OVERRIDE, set(L._VERIFIED_KEYS), dict(L._MODEL_SORT))
    monkeypatch.delenv("AIOS_MODEL_FALLBACK_REF", raising=False)
    for env in ("ARK_API_KEY", "DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    apply_overrides([dict(e) for e in ENTRIES], "dashscope")
    yield
    (L._REGISTRY_SPEC, L._DISABLED_KEYS, L._API_KEY_OVERRIDES,
     L._DEFAULT_OVERRIDE, L._VERIFIED_KEYS, L._MODEL_SORT) = saved


def _p(key: str, model: str = "m"):
    """最小 provider 桩：只需要 key / model 供 _pkey() 用。"""
    class _P:
        pass
    p = _P()
    p.key, p.model = key, model
    return p


def test_verified_keys_are_parsed_from_payload():
    """verified 字段要真的被记下来 —— 否则后面所有候选都算不出来。

    排序规则：平台默认（dashscope）排第一，其余按 sort 升序；未校验的 ark 被排除。
    """
    assert fallback_keys("") == ["dashscope", "deepseek"]


def test_c1_candidates_without_env_ref():
    """C1：没配 FALLBACK_REF 也要给候选（本次新增能力的核心）。"""
    cands = upstream._fallback_candidates(_p("deepseek"))
    assert [c.key for c in cands] == ["dashscope"]


def test_c2_excludes_self():
    """C2：排除当前模型自己。"""
    cands = upstream._fallback_candidates(_p("dashscope"))
    assert [c.key for c in cands] == ["deepseek"]


def test_c3_skips_model_without_key():
    """C3：没有 Key 的模型不进候选（ark 就是这种）。"""
    cands = upstream._fallback_candidates(_p("dashscope"))
    assert "ark" not in [c.key for c in cands]


def test_c4_skips_unverified():
    """C4：verified=False 的不进候选 —— enabled 只代表「管理员没停用」。"""
    assert "ark" not in fallback_keys("")


def test_c5_env_ref_goes_first(monkeypatch):
    """C5：配了 FALLBACK_REF 时它排第一（运维口径优先）。"""
    monkeypatch.setenv("AIOS_MODEL_FALLBACK_REF", "deepseek")
    cands = upstream._fallback_candidates(_p("dashscope"))
    assert [c.key for c in cands] == ["deepseek"]


def test_c6_env_ref_unusable_falls_through(monkeypatch):
    """C6：FALLBACK_REF 指向不可用模型时跳过它、继续用 verified 的，而不是直接放弃。"""
    monkeypatch.setenv("AIOS_MODEL_FALLBACK_REF", "ark")   # ark 没 Key
    cands = upstream._fallback_candidates(_p("dashscope"))
    assert [c.key for c in cands] == ["deepseek"]


def test_c7_limit_applies():
    """C7：limit 生效。用一个「不在候选表里」的视角，才有 2 个候选可截断。"""
    assert len(upstream._fallback_candidates(_p("nonexistent"), limit=1)) == 1
    assert len(upstream._fallback_candidates(_p("nonexistent"), limit=5)) == 2


def test_c8_no_candidate_returns_empty():
    """C8：一个候选都没有时返回空列表（调用方据此原样抛出原始错误）。"""
    import aios_ai.llm as L
    L._VERIFIED_KEYS.clear()
    assert upstream._fallback_candidates(_p("deepseek")) == []


def test_disabled_model_never_a_candidate(monkeypatch):
    """停用的模型即便 verified 过也不能当候选（resolve 会回落，等于没换）。"""
    apply_overrides([dict(e, enabled=False) if e["key"] == "dashscope" else dict(e)
                     for e in ENTRIES], "deepseek")
    cands = upstream._fallback_candidates(_p("deepseek"))
    assert "dashscope" not in [c.key for c in cands]
