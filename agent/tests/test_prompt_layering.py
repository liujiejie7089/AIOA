# -*- coding: utf-8 -*-
"""S1（docs/113）提示词分层回归：默认全量零回归、分层只删段不改字、安全段必留。"""
from __future__ import annotations

import asyncio
from unittest.mock import patch

from aios_ai.contracts import RunRequest, UserContext
from aios_ai.prompt.answer import (
    FACT_PROFILE,
    FULL_PROFILE,
    PromptProfile,
    format_rules,
    format_rules_subset,
    rules,
    rules_subset,
)
from aios_ai.prompt.routing import choose_profile


def _req(text: str, **kw) -> RunRequest:
    return RunRequest(run_id="r1", conversation_id=1, text=text,
                      user_context=UserContext(user_id=1, tenant_id=1), **kw)


def test_full_profile_is_byte_identical_to_legacy():
    """默认/full 必须与既有函数逐字一致 —— 这是零回归的硬判据。"""
    assert rules_subset(None, None) == rules(None)
    assert rules_subset(FULL_PROFILE, None) == rules(None)
    assert format_rules_subset(None) == format_rules()
    assert format_rules_subset(FULL_PROFILE) == format_rules()


def test_scope_rules_still_appended_in_full_mode():
    scoped = rules({"name": "审批助手"})
    assert any("越界" in r for r in scoped)
    assert rules_subset(FULL_PROFILE, {"name": "审批助手"}) == scoped


def test_subset_only_drops_segments_never_edits_them():
    """分层只能删整段，不能改写任何保留段的文字。"""
    full = rules(None) + format_rules()
    sub = rules_subset(FACT_PROFILE, None) + format_rules_subset(FACT_PROFILE)
    full_set = set(full)
    assert sub, "不能把所有规则都裁掉"
    assert all(r in full_set for r in sub), "出现了原提示词里不存在的段 —— 分层改写了文字"
    assert len(sub) < len(full), "分层必须真的省词元"


def test_safety_segments_survive_aggressive_drop():
    """即使 drop 写满，安全底线段也必须保留（防为了省词元裁掉安全闸）。"""
    aggressive = PromptProfile(name="aggressive", drop=tuple(full := rules(None) + format_rules()))
    kept = rules_subset(aggressive, None) + format_rules_subset(aggressive)
    joined = "\n".join(kept)
    assert "事实来源白名单" in joined
    assert "输出禁止清单" in joined
    assert "来源" in joined and "L1" in joined


def test_fact_profile_drops_image_rules():
    """事实档裁掉图片/web_image_search 长段（词元大头）。"""
    joined = "\n".join(rules_subset(FACT_PROFILE, None) + format_rules_subset(FACT_PROFILE))
    assert "web_image_search" not in joined
    assert "图片必须真的放出来" not in joined


def test_auto_routing_only_narrow_scfy_fact_questions():
    """auto 判据必须窄：拿不准一律全量，避免为了省词元漏规则。"""
    assert choose_profile(_req("四川非遗项目一共有多少个？"), mode="auto").name == "fact"
    assert choose_profile(_req("非遗工坊数量有多少？"), mode="auto").name == "fact"
    # 图片、个人数据、跨源汇总、其它连接器域都回全量。
    assert choose_profile(_req("非遗项目有哪些图片？"), mode="auto").name == "full"
    assert choose_profile(_req("我的额度和非遗项目数"), mode="auto").name == "full"
    assert choose_profile(_req("总结本周非遗工作"), mode="auto").name == "full"
    assert choose_profile(_req("查一下我的邮件和非遗项目"), mode="auto").name == "full"


def test_auto_routing_excludes_contextual_requests():
    """有历史/附件/专家/职责范围时答案口径会变，必须保留全量规则。"""
    base = "四川非遗项目有多少个？"
    assert choose_profile(_req(base, history=[{"role": "user", "content": "上一个问题"}]),
                          mode="auto").name == "full"
    assert choose_profile(_req(base, scope={"name": "非遗助手"}), mode="auto").name == "full"
    assert choose_profile(_req(base, expert={"name": "非遗专家"}), mode="auto").name == "full"
    assert choose_profile(_req(base, attachments=[7]), mode="auto").name == "full"


def test_profile_mode_override():
    """排障开关必须能一键回到全量，或强制事实档做受控评测。"""
    req = _req("四川非遗项目有多少个？")
    assert choose_profile(req, mode="off").name == "full"
    assert choose_profile(req, mode="full").name == "full"
    assert choose_profile(req, mode="fact").name == "fact"
    assert choose_profile(req, mode="typo").name == "full"


def test_prepare_passes_selected_profile_to_builder(monkeypatch):
    """接线校验：图运行时真的把 profile 传给 build_messages，而不只是有接口。"""
    from aios_ai.config import settings
    from aios_ai.graph import nodes
    from aios_ai.llm import Provider

    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    monkeypatch.setattr(settings, "prompt_profile", "auto", raising=False)
    fake = Provider(key="fake", driver="openai_compatible", base_url="http://fake.invalid",
                    model="fake-1", api_key_env="AIOS_TEST_FAKE_KEY")
    seen: dict = {}
    original = nodes.build_messages

    def spy(req, max_context=0, profile=None, system_profile=None):
        seen["profile"] = profile
        seen["system_profile"] = system_profile
        return original(req, max_context, profile, system_profile)

    async def fake_stream(http, provider, api_key, messages, tools, temperature=0.3):
        yield ("delta", "好")
        yield ("done", {"role": "assistant", "content": "好"},
               {"prompt_tokens": 3, "completion_tokens": 1})

    req = _req("四川非遗项目有多少个？", model_ref="fake")

    async def collect():
        from aios_ai import entry

        return [ev async for ev in entry.run(req)]

    ctx = [
        patch("aios_ai.entry.resolve", return_value=fake),
        patch("aios_ai.graph.nodes.gateway.resolve", return_value=fake),
        patch("aios_ai.graph.nodes._post_stream", fake_stream),
        patch("aios_ai.graph.nodes.build_messages", spy),
    ]
    for c in ctx:
        c.start()
    try:
        events = asyncio.run(collect())
    finally:
        for c in ctx:
            c.stop()
    assert seen["profile"].name == "fact"
    assert any(ev.type == "run.started" for ev in events)
