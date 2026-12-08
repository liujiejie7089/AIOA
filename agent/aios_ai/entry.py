"""AIOS AI 层顶层门面：一次 run 的分派（回声 / LangGraph 图）。

这是「服务接入层（``agent/app``）」调用 AI 能力的**唯一入口**，也是整个 ``aios_ai``
包对外的收口点：

  - ``provider.driver == "echo"`` → ``aios_ai.runtimes.echo.run``（离线兜底）
  - 其它（openai_compatible）      → ``aios_ai.graph.facade.run``（LangGraph 图运行时）

另有 ``resume(run_id, answer)``：HITL 澄清回填（模型调 ``ask_user`` 暂停后，用户选择
经此塞回图里继续），恒定走图门面。

两条路径产出的 SSE 事件序列完全一致（``run.started`` → … → ``run.completed``），
``seq`` 从 1 单调递增 —— 契约与重建前一致，Java / H5 零改动。

设计约定：
  - 分派逻辑只在这里判定一次（守卫单一判定点）；图内不再判定 echo；
  - 对 ``aios_ai.graph`` 采用**延迟导入**：echo 路径不加载 langgraph，
    离线/最小部署不必拉起图运行时依赖。
"""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from aios_ai import answer_cache
from aios_ai.contracts import RunRequest, SseEvent
from aios_ai.llm import resolve
from aios_ai.runtimes import echo

logger = logging.getLogger("aios.ai.entry")

# 首个事件的 seq（契约要求 seq 从 1 单调递增）
FIRST_SEQ = 1

# 命中缓存时的正文切片大小：保留打字机观感，又不至于每字一帧把 DOM 打爆。
_REPLAY_CHUNK = 48

_ZERO_USAGE = {"prompt_tokens": 0, "completion_tokens": 0,
               "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 0}


async def _replay_cached(req: RunRequest, hit: dict, provider: Any,
                         seq_start: int) -> AsyncIterator[SseEvent]:
    """把缓存答案按原 SSE 契约回放（不跑模型、不重放工具调用与思考过程）。

    刻意不发 tool.* / think.delta：它们是本次真实执行的审计与过程数据，回放旧帧
    会伪造工具调用记录。usage 归零，反映「本次没有花词元」；Java 侧据此计费也为 0。
    """
    seq = seq_start
    yield SseEvent(seq=seq, type="run.started",
                   data={"run_id": req.run_id, "conversation_id": req.conversation_id,
                         "model": provider.model, "gateway_key": provider.key})
    seq += 1
    content = str(hit.get("content") or "")
    for idx in range(0, len(content), _REPLAY_CHUNK):
        yield SseEvent(seq=seq, type="message.delta",
                       data={"text": content[idx:idx + _REPLAY_CHUNK]})
        seq += 1
    yield SseEvent(seq=seq, type="message.completed",
                   data={"content": content, "citations": hit.get("citations") or [],
                         "tool_calls": [], "usage": dict(_ZERO_USAGE),
                         "effective_params": {}})
    seq += 1
    yield SseEvent(seq=seq, type="run.completed",
                   data={"status": "SUCCEEDED", "usage": dict(_ZERO_USAGE),
                         "delivery_complete": True, "answer_cache_hit": True})


async def run(req: RunRequest, seq_start: int = FIRST_SEQ) -> AsyncIterator[SseEvent]:
    """执行一次 agent 运行，返回事件流（回声 / 图运行时按 provider 自动分派）。"""
    provider = resolve(req.model_ref, credential=req.model_credential)
    if provider.driver == "echo":
        async for event in echo.run(req, seq_start=seq_start):
            yield event
        return

    # S2（docs/113）：默认关闭；开启后也只让确定性非遗事实问句进入。
    # 命中直接按契约回放，跳过整条图（这是答案级缓存相对工具级缓存的收益来源）。
    key = answer_cache.cache_key(req) if answer_cache.eligible(req) else None
    if key:
        hit = answer_cache.get(key)
        if hit is not None:
            logger.info("run %s answer cache HIT key=%s", req.run_id, key[:12])
            async for event in _replay_cached(req, hit, provider, seq_start):
                yield event
            return
    else:
        reason = answer_cache.ineligible_reason(req)
        if reason != "cache_disabled":
            logger.info("run %s answer cache SKIP reason=%s", req.run_id, reason)

    # 延迟导入：把 langgraph 的加载推迟到真正走图运行时的那一刻
    from aios_ai.graph import facade

    completed_payload: dict | None = None
    run_payload: dict | None = None
    async for event in facade.run(req, seq_start=seq_start):
        if key and event.type == "message.completed":
            completed_payload = dict(event.data or {})
        elif key and event.type == "run.completed":
            run_payload = dict(event.data or {})
        yield event

    # 后置写入：只在成功收口、全部工具成功、引用来自稳定库时固化。
    # 放流末而非流首，保证失败/中断的回答永远不会污染缓存。
    # 引用要原样存下来：非遗答案的「来源区」就是这些条目，命中时若清空，
    # 用户会看到一个没有依据的答案（2026-12-08 真机修复）。
    if key and answer_cache.storeable(completed_payload, run_payload):
        payload = {"content": str((completed_payload or {}).get("content") or ""),
                   "citations": list((completed_payload or {}).get("citations") or [])}
        if answer_cache.put(key, payload):
            logger.info("run %s answer cache PUT key=%s", req.run_id, key[:12])


async def resume(run_id: str, answer: Any, seq_start: int = FIRST_SEQ) -> AsyncIterator[SseEvent]:
    """HITL 澄清回填：把用户选择塞回暂停中的 run，从断点继续（仅图运行时支持）。

    回声路径无暂停语义，因此这里恒定走图门面 —— 不在本处再判定 provider（
    「是否真能恢复」由挂起态是否存在决定，见 facade.resume）。
    """
    from aios_ai.graph import facade

    async for event in facade.resume(run_id, answer, seq_start=seq_start):
        yield event
