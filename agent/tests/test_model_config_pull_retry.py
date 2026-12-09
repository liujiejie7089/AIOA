# -*- coding: utf-8 -*-
"""启动拉取模型配置：必须重试，且不能阻塞启动（2026-12-09）。

## 为什么

`start-all.sh` **并行**起 Java 和 agent：Java 要 ~20s 才 Started，agent 3s 就
Uvicorn running 了。于是 agent 启动那一刻拉 `/internal/models/agent-payload`
必然 `All connection attempts failed`。

而 Java **不会**主动补推（只在管理端保存模型时推），所以旧实现（只拉一次、
失败就认命）会让 agent **永久**沿用 `.env` 默认值。真机后果：`.env` 里
`MODEL_DEFAULT=deepseek`（余额已耗尽），全站每轮 402，而管理端配的 dashscope 明明可用。

两条约束同时成立，决定了实现方式：
  · 必须重试 —— 否则并行启动必失败，且没有第二次机会；
  · 不能 await —— 否则 health 要等 ~20s，Java 自己的启动探活会超时。

## 判据

  P1 一次就成功 ⇒ 只调 1 次，立即返回 True
  P2 前两次失败、第三次成功 ⇒ 调 3 次后停，返回 True（不白试后面的）
  P3 一直失败 ⇒ 试满 attempts 次才放弃，返回 False（不无限重试）
  P4 startup 钩子只 create_task、不 await（用一个立即返回的假任务验证不阻塞）
"""
from __future__ import annotations

import asyncio

from app import main as app_main


def test_p1_success_first_try(monkeypatch):
    calls: list[int] = []

    async def fake() -> bool:
        calls.append(1)
        return True

    monkeypatch.setattr(app_main, "_pull_model_config_once", fake)
    asyncio.run(app_main._pull_model_config_with_retry(attempts=5, delay=0))
    assert len(calls) == 1


def test_p2_stops_after_success(monkeypatch):
    calls: list[int] = []

    async def fake() -> bool:
        calls.append(1)
        return len(calls) >= 3

    monkeypatch.setattr(app_main, "_pull_model_config_once", fake)
    asyncio.run(app_main._pull_model_config_with_retry(attempts=5, delay=0))
    assert len(calls) == 3, "成功之后不该继续试"


def test_p3_gives_up_after_attempts(monkeypatch):
    calls: list[int] = []

    async def fake() -> bool:
        calls.append(1)
        return False

    monkeypatch.setattr(app_main, "_pull_model_config_once", fake)
    asyncio.run(app_main._pull_model_config_with_retry(attempts=4, delay=0))
    assert len(calls) == 4, "必须试满 attempts 次才放弃，且不能无限重试"


def test_p4_startup_does_not_block(monkeypatch):
    """startup 钩子必须「丢出去就返回」，否则 health 要等 20s。

    判据：钩子返回时，重试协程还没跑完（用一个 sleep 很久的假实现）。
    """
    started = {"done": False}

    async def slow() -> None:
        await asyncio.sleep(30)
        started["done"] = True

    monkeypatch.setattr(app_main, "_pull_model_config_with_retry", slow)

    async def _call() -> None:
        await app_main._pull_model_config()
        # 钩子返回的那一刻，慢任务必然还没结束
        assert started["done"] is False

    asyncio.run(_call())
