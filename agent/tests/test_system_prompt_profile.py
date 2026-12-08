"""系统提示按需注入的回归（2026-12-08）。

裁的是 builder.py 里常驻的超长规则段（联网检索 / 非遗编排 / 数据分析），
纪律是**默认全量、判不准不裁**；非遗单一域问句由非遗段自带联网兜底纪律，
可以安全裁掉长联网段；寒暄/算术/明说不用联网的问句三段全裁。

注意：直接调 build_messages（不传 system_profile）仍逐字等价旧行为，
既有哨兵不受影响；只有 nodes.prepare 会计算并传入档位。
"""
from __future__ import annotations

from aios_ai.contracts import RunRequest, UserContext
from aios_ai.prompt import builder
from aios_ai.prompt.routing import (
    FULL_SYSTEM,
    LEAN_LOCAL,
    LEAN_SCFY,
    choose_system_profile,
)


def _req(text: str) -> RunRequest:
    return RunRequest(
        run_id="r_sys_profile",
        conversation_id=1,
        text=text,
        user_context=UserContext(user_id=1, tenant_id=5),
    )


def _system(text: str, profile=None) -> str:
    return builder.build_messages(_req(text), system_profile=profile)[0]["content"]


def test_default_build_messages_stays_full():
    """既有调用方不传档位 ⇒ 三段全在，逐字等价改造前。"""
    system = _system("1+1 等于几？")
    assert "【联网检索】" in system
    assert "【四川非遗查询】" in system
    assert "【数据分析纪律 · 严谨口径】" in system


def test_local_questions_get_lean_profile_and_keep_identity():
    for text in ("1+1等于几？", "你好", "不用联网，帮我算一下 2+3"):
        assert choose_system_profile(_req(text)) is LEAN_LOCAL, text
        system = _system(text, LEAN_LOCAL)
        assert "【联网检索】" not in system
        assert "【四川非遗查询】" not in system
        assert "【数据分析纪律 · 严谨口径】" not in system
        # 身份与基础纪律仍在
        assert "你是 AIOS 智能办公基座" in system
        assert "不要编造" in system


def test_scfy_question_drops_only_long_web_section():
    text = "四川省有哪些国家级非遗代表性项目？按类别说说"
    assert choose_system_profile(_req(text)) is LEAN_SCFY
    system = _system(text, LEAN_SCFY)
    assert "【联网检索】" not in system
    # 非遗段自带兜底与数据分析段必须保留
    assert "【四川非遗查询】" in system
    assert "如果本轮工具表里既没有 heritage_query" in system
    assert "【数据分析纪律 · 严谨口径】" in system
    assert "已使用网络搜索" in system
    assert "无法确认" in system


def test_web_cue_forces_full_profile():
    for text in (
        "四川非遗最新政策有哪些变化",
        "对比一下四川非遗和云南非遗",
        "在网上查四川非遗工坊",
    ):
        assert choose_system_profile(_req(text)) is FULL_SYSTEM, text


def test_generic_verbs_are_not_web_cues():
    """「查一下 / 介绍」是通用动词，不是联网诉求（2026-12-08 修正）。

    早先算作线索时，「帮我查一下成都的非遗工坊」这类**最常见**问句永远回落 FULL，
    按需注入的收益等于零。
    """
    for text in (
        "帮我查一下成都的非遗工坊",
        "介绍一下四川非遗的蜀锦",
        "查一下绵阳有哪些非遗传承人",
    ):
        assert choose_system_profile(_req(text)) is LEAN_SCFY, text


def test_ambiguous_and_long_questions_fall_back_to_full():
    assert choose_system_profile(_req("帮我写一份本周工作周报")) is FULL_SYSTEM
    assert choose_system_profile(_req("你好" * 200)) is FULL_SYSTEM


def test_lean_profile_actually_reduces_system_size():
    text = "1+1等于几？"
    full = _system(text)
    lean = _system(text, LEAN_LOCAL)
    assert len(lean) < len(full) * 0.65, (len(full), len(lean))


def test_prepare_records_system_prompt_profile(monkeypatch):
    """图运行时：算档在工具清单之后，并写进 effective_params 便于观测。"""
    import asyncio
    from unittest.mock import patch

    from aios_ai.config import settings
    from aios_ai.graph import nodes
    from aios_ai.llm import Provider

    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    monkeypatch.setattr(settings, "prompt_profile", "off", raising=False)
    fake = Provider(key="fake", driver="openai_compatible", base_url="http://fake.invalid",
                    model="fake-1", api_key_env="AIOS_TEST_FAKE_KEY")
    req = _req("1+1等于几？")
    req.model_ref = "fake"
    with patch("aios_ai.graph.nodes.gateway.resolve", return_value=fake):
        out = asyncio.run(nodes.prepare({"req": req}))

    assert out.get("fatal") is None
    assert out["effective"]["systemPromptProfile"] == "lean_local"
    system = out["messages"][0]["content"]
    assert "【联网检索】" not in system
