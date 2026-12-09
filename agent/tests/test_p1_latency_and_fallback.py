# -*- coding: utf-8 -*-
"""docs/126 P1 回归：并行提速 + 内部联网兜底可观测。

这些用例锁的是「行为」不是「源码长得像」：
  · 并发用 Event 卡住第一批调用，若实现退回串行则第二个调用根本不会启动；
  · 内部兜底的检索词必须出现在结构化结果与 search.eval 事件里，
    否则监控上仍是一个「看不见的搜索」。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from aios_ai.graph import nodes
from aios_ai.knowledge import retrieval
from aios_ai.tools import heritage_query as hq
from aios_ai.tools import heritage_workshop_query as hwq


@dataclass
class Outcome:
    ok: bool
    data: Any = None
    error: str = ""
    accessDenied: bool = False


def test_kb_pre_retrieval_variants_run_concurrently(monkeypatch):
    """多路 KB 串行时第二路要等第一路 10s；并发后应同时发起。"""
    monkeypatch.setattr(retrieval, "query_variants", lambda q: ["原句变体", "清洗变体"])

    async def run():
        release = asyncio.Event()
        started: list[str] = []

        async def invoke(name: str, args: dict) -> Outcome:
            started.append(args["keyword"])
            await release.wait()
            return Outcome(ok=False, data=None)

        from types import SimpleNamespace
        task = asyncio.create_task(
            retrieval.pre_retrieve(SimpleNamespace(invoke=invoke),
                                   "问题", 5, 0.5, "hybrid", "ALL"))
        # 让 gather 的子任务全部跑到 await release.wait() 再断言
        for _ in range(3):
            await asyncio.sleep(0)
        assert len(started) == 2, f"两路预检索未并发启动：{started}"
        release.set()
        block, cites = await task
        assert block == "" and cites == []

    asyncio.run(run())


def test_workshop_four_steps_run_concurrently(monkeypatch):
    """工坊四步串行实测 1.24s；并发后四步必须同时进入 invoke_fn。"""
    plan = [{"tool": f"mcp__scfy__shop_{i}", "args": {}, "purpose": p}
            for i, p in enumerate(("countAndCategory", "areaDistribution",
                                   "categorySummary", "list"))]
    monkeypatch.setattr(hwq, "build_plan", lambda filters: plan)

    async def run():
        release = asyncio.Event()
        started: list[str] = []

        async def invoke_fn(name: str, args: dict) -> Outcome:
            started.append(name)
            await release.wait()
            return Outcome(ok=False, error="调用失败")

        task = asyncio.create_task(hwq.invoke({}, invoke_fn=invoke_fn))
        for _ in range(6):
            await asyncio.sleep(0)
        assert len(started) == 4, f"工坊四步未并发启动：{started}"
        release.set()
        result = await task
        assert result["mode"] == "error"

    asyncio.run(run())


def test_heritage_fallback_exposes_actual_web_query():
    """内部兜底要把真实检索词带回结果，节点侧才能补发评估事件。"""
    async def run():
        seen: list[dict] = []

        async def search_fn(args: dict):
            seen.append(args)
            return True, {"results": [], "relevance": {"verdict": "irrelevant"}}, None

        result = await hq._web_fallback(
            {"projectName": "蜀锦", "area": "成都市"}, 10, search_fn, [])
        assert result["mode"] == "web_no_data"
        assert "四川" in result["webQuery"]
        assert "非遗" in result["webQuery"]
        assert "蜀锦" in result["webQuery"]
        assert "成都市" in result["webQuery"]
        assert len(seen) == 1

    asyncio.run(run())


def test_internal_web_eval_emits_query_and_verdict(monkeypatch):
    """内部联网补记必须走与 web_search 相同的 search.eval 事件结构。"""
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(nodes, "_emit", lambda t, d: events.append((t, d)))
    nodes._emit_internal_web_eval({
        "mode": "web_no_data", "webQuery": "四川 非遗 蜀锦",
        "results": [], "relevance": {"verdict": "irrelevant", "max": 0.12},
    })
    stages = [d.get("stage") for t, d in events if t == "search.eval"]
    assert stages == ["query", "verdict"]
    query_evt = events[0][1]
    verdict_evt = events[-1][1]
    assert query_evt["query"] == "四川 非遗 蜀锦"
    assert query_evt["via"] == "heritage_query"
    assert verdict_evt["verdict"] == "irrelevant"
    assert verdict_evt["mode"] == "web_no_data"
