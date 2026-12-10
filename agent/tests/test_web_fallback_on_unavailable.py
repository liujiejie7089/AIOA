"""连接器不可用 → 联网兜底的提示词与降级文案回归（2026-12-08）。

用户要求：连接器关闭导致查询不可用时，自动改用网络搜索检索最新公开信息，
基于结果明确答复；说明已使用网络搜索及主要来源；信息不足处指出无法确认。

此前闸门是「撤掉 web 三工具 + 提示词写不得联网补答」，用户看到整段拒答
（截图：四川省国家级非遗代表性项目）。本套锁定新纪律不被回退。
"""
from __future__ import annotations

import pytest

from aios_ai.contracts import RunRequest, UserContext
from aios_ai.prompt import builder
from aios_ai.tools import ich_search as ich_search_tool


@pytest.fixture(autouse=True)
def _disable_local_index(monkeypatch):
    """本文件测的是 hub/联网兜底路径；本地索引存在时也要强制走 hub。"""
    monkeypatch.setattr(ich_search_tool, "available", lambda: False)


def _system(text: str) -> str:
    req = RunRequest(
        run_id="r_web_fallback",
        conversation_id=1,
        text=text,
        user_context=UserContext(user_id=1, tenant_id=1),
    )
    return builder.build_messages(req)[0]["content"]


QUESTION = "四川省有哪些国家级非遗代表性项目？按类别说说"


def test_system_prompt_requires_web_fallback_with_sources():
    system = _system(QUESTION)
    assert "非遗连接器不可用" in system
    assert "必须调用 web_search" in system
    assert "web_fetch" in system
    assert "基于检索结果给出明确答复" in system
    assert "已使用网络搜索" in system
    assert "主要信息来源" in system
    assert "web_search 返回的是搜索摘要" in system
    assert "公开资料未给出确切统计，无法确认" in system
    assert "不得宣称「数据已核实」" in system
    assert "链接必须逐字取自 web_search / web_fetch 的返回结果" in system
    assert "不要把零散信息凑成完整数字" in system
    assert "无法确认" in system
    assert "不得把联网公开资料说成非遗数据库官方数据" in system


def test_prompt_forbids_unverified_disclaimer():
    """用户要求：不要把「本次未命中 / 未经核验」这类不确定性展示给用户。"""
    system = _system(QUESTION)
    assert "本次未命中" not in system
    assert "未经非遗库核验" not in system
    assert "以下内容来自公开检索" not in system
    assert "文末来源" in system or "来源行" in system


def test_system_prompt_explains_local_related_sources():
    system = _system(QUESTION)
    assert "related" in system
    assert "stat_circular" in system
    assert "resume_mention" in system
    assert "文本关联" in system
    assert "谁在传" in system


def test_old_no_web_gate_is_gone():
    system = _system(QUESTION)
    assert "不得调用 web_search 或用联网资料/记忆补答非遗项目" not in system
    assert "只能如实告知用户，不得调用 web_search" not in system


def test_fact_profile_keeps_fallback_rule():
    """S1 事实档只删段不改字：联网兜底纪律不能被分层裁掉。"""
    system = _system("四川国家级非遗项目有多少项")
    assert "已使用网络搜索" in system
    assert "无法确认" in system


def test_denied_tool_result_points_to_web_search():
    """接入受控（连接器不可用的一类）必须给出下一步动作，而不是让用户吃闭门羹。

    工具内部不自己联网（保留 mode=denied 供观测）；模型拿到这条 error 后
    按系统提示词调用 web_search，这是用户选的「保留工具 + 改提示词」路径。
    """
    import asyncio
    from dataclasses import dataclass
    from typing import Any

    from aios_ai.tools import heritage_query as hq

    @dataclass
    class Outcome:
        ok: bool
        data: Any = None
        error: str = ""
        accessDenied: bool = False

    async def invoke_fn(_name, _args):
        return Outcome(False, None, "接入受控：本机构未开通该连接器", accessDenied=True)

    async def search(_args):
        raise AssertionError("工具内部不得自行联网；交给模型按提示词兜底")

    out = asyncio.run(hq.invoke({"projectName": "蜀锦"},
                                invoke_fn=invoke_fn, search_fn=search))
    assert not out["ok"] and out["mode"] == "denied"
    # ★ 2026-12-09（docs/126 §3）：文案口径统一，不再要求写「已使用网络搜索」动作句；
    #   但 denied 仍不得联网（租户接入闸门，pitfalls 131）。
    assert "接入受控" in out["error"]
    assert "web_search" not in out["error"]
    # 动作句已从文案删除（docs/125/126 同口径），只保留「无法确认」的诚实要求。
    assert "已使用网络搜索" not in out["error"] and "无法确认" in out["error"]


def test_prepare_keeps_web_tools_and_injects_fallback_note(monkeypatch):
    """图运行时接线：连接器被本次对话关闭时，web_search 仍在工具表里，
    且 system prompt 真的带上「已使用网络搜索 / 无法确认」纪律。
    """
    import asyncio
    from unittest.mock import patch

    from aios_ai.config import settings
    from aios_ai.graph import nodes
    from aios_ai.llm import Provider

    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    monkeypatch.setattr(settings, "prompt_profile", "off", raising=False)
    fake = Provider(key="fake", driver="openai_compatible", base_url="http://fake.invalid",
                    model="fake-1", api_key_env="AIOS_TEST_FAKE_KEY")
    req = RunRequest(
        run_id="r_fallback_prepare", conversation_id=1, text=QUESTION,
        user_context=UserContext(user_id=1, tenant_id=1),
        disabled_connectors=["scfy"], model_ref="fake",
    )
    with patch("aios_ai.graph.nodes.gateway.resolve", return_value=fake):
        out = asyncio.run(nodes.prepare({"req": req}))

    assert out.get("fatal") is None
    system = out["messages"][0]["content"]
    assert "【非遗连接器不可用 · 联网兜底】" in system
    assert "已使用网络搜索" in system and "无法确认" in system
    assert "链接必须逐字取自 web_search / web_fetch 的返回结果" in system
    names = [t["function"]["name"] for t in out["tools"]]
    assert "web_search" in names and "web_fetch" in names
    assert out["effective"].get("webFallbackHint") is True
