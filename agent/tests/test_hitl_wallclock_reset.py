# -*- coding: utf-8 -*-
"""HITL 续跑墙钟重置回归（2026-12-08 run_20261208150511_609711）。

真机事故：首轮 deepseek-reasoner 推理 28s + 用户看澄清卡思考 28s 后 resume，
resume 复用 checkpointer 里**首轮**的 started_at ⇒ 120s 预算只剩 ~64s，
多跑两轮深度思考后撞 WALL_TIME_EXCEEDED，用户看到「本轮生成中断」。

判据：resume 必须把墙钟起点重置到续跑时刻；即便首轮起点已远超 120s，
resume 后仍应正常完成（不出现 WALL_TIME_EXCEEDED / run.failed）。
"""
from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, patch

from aios_ai.contracts import RunRequest, UserContext
from aios_ai.llm import Provider
from aios_ai.tools.client import ToolClient

FAKE = Provider(key="fake", driver="openai_compatible", base_url="http://fake.invalid",
                model="fake-1", api_key_env="AIOS_TEST_FAKE_KEY")


def _req() -> RunRequest:
    return RunRequest(run_id="run_wallclock_hitl_0001", conversation_id=1,
                      text="帮我处理一下", model_ref="fake", user_token="tok",
                      user_context=UserContext(user_id=1, tenant_id=1))


def test_resume_resets_wall_clock_started_at(monkeypatch):
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    from aios_ai.config import settings
    from aios_ai.graph import builder, checkpoint

    calls = {"n": 0}

    async def fake_stream(http, provider, api_key, messages, tools, temperature=0.3):
        calls["n"] += 1
        if calls["n"] == 1:
            yield ("done", {"role": "assistant", "content": None, "tool_calls": [
                {"id": "a1", "type": "function",
                 "function": {"name": "ask_user", "arguments":
                              '{"question":"你要处理哪一类？","options":['
                              '{"value":"contract","label":"合同"}]}'}}]},
                {"prompt_tokens": 5, "completion_tokens": 2})
        else:
            yield ("delta", "好")
            yield ("done", {"role": "assistant", "content": "好"},
                   {"prompt_tokens": 6, "completion_tokens": 1})

    async def scenario():
        from aios_ai import entry

        ctx = [
            patch("aios_ai.entry.resolve", return_value=FAKE),
            patch("aios_ai.graph.nodes.gateway.resolve", return_value=FAKE),
            patch("aios_ai.graph.nodes._post_stream", fake_stream),
            patch.object(ToolClient, "list_tools", AsyncMock(return_value=[])),
        ]
        settings.agent_hitl = True
        settings.checkpoint_url = ""
        await checkpoint.setup()
        builder.reset()
        for c in ctx:
            c.start()
        try:
            first = [(e.type, e.data) async for e in entry.run(_req())]
            # 模拟「首轮推理 + 用户思考」耗时：把 checkpointer 里的 started_at 回溯到 130s 前。
            # 旧实现 resume 不重置 ⇒ _clock 重建出的 WallClock 已超时 ⇒ resume 直接失败。
            compiled = builder.graph()
            config = {"configurable": {"thread_id": _req().run_id}}
            compiled.update_state(config, {"started_at": time.monotonic() - 130})
            second = [(e.type, e.data) async for e in entry.resume(_req().run_id, "contract")]
            return first, second
        finally:
            for c in ctx:
                c.stop()
            settings.agent_hitl = False
            await checkpoint.aclose()
            builder.reset()

    first, second = asyncio.run(scenario())
    assert "need_clarification" in [t for t, _ in first], f"应先暂停：{first}"
    types = [t for t, _ in second]
    assert "run.completed" in types, f"墙钟重置后 resume 应正常完成：{second}"
    assert "error" not in types and "run.failed" not in types, \
        f"不得撞 WALL_TIME_EXCEEDED：{second}"
    done = next(d for t, d in second if t == "message.completed")
    assert done["content"] == "好"
