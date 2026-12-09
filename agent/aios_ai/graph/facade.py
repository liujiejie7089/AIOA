"""对外唯一入口：`run(req)` / `resume(run_id, answer)` → `AsyncIterator[SseEvent]`。

这是整个 aios_ai 包与「服务接入层」（`app/`）之间的唯一契约点：
  - 入参是 `RunRequest`，出参是 `SseEvent` 流，**与重建前完全一致**；
  - 图内部的实现（LangGraph、节点、状态）对外不可见；
  - `seq` 在这里按事件到达顺序统一编号 —— 事件顺序即图执行顺序，
    因此 `message.delta` 与 `tool.*` 的先后关系与重建前一致（契约要求 seq 从 1 单调递增）。

HITL 澄清（`ask_user`）
----------------------
模型调用内置工具 ``ask_user`` 时，图在 `clarify` 节点 ``interrupt()`` 暂停。本门面在
**流跑完之后**观察图状态：若停在 interrupt，就发一条 ``need_clarification``
（载荷 ``{question, suggested_options}``，见契约第 133 行）并结束本轮 —— 暂停态已由
checkpointer 落盘，等 ``resume(run_id, answer)`` 取回后继续。
（事件在 facade 统一发、而不是在节点里发，是为了避免 ``interrupt`` 恢复重跑节点时重复发事件。）

错误语义（2026-11-07 debug 后）：
  - `GuardError`：**向上抛**，由 `app/main.py` 的 event_stream 统一转成 error + run.failed；
  - 上游模型非 200：产出 error(MODEL_*) + run.failed（402 余额不足单独成码）；
  - **已经吐过正文后**断流：error(MODEL_STREAM_ERROR)，「内容可能不完整」才名副其实；
  - 其余异常（超时 / 连接失败 / 代码 bug）：由 `errors.exception_payload()` 按类型分类，
    不再一律伪装成「生成过程中断」，且每条载荷都带可报障的错误编号。
"""
from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from typing import Any

from langgraph.types import Command

from aios_ai import cancellation
from aios_ai import errors
from aios_ai.contracts import RunRequest, SseEvent
from aios_ai.guard import GuardError
from aios_ai.graph.builder import graph
from aios_ai.llm.upstream import UpstreamError

logger = logging.getLogger("aios.ai.graph.facade")

# 首个事件的 seq（契约要求 seq 从 1 单调递增）
FIRST_SEQ = 1

# 「用户没有作答」（关掉澄清卡 / 关掉表单卡不提交）时送给图的 resume 值。
# 必须是非 None 的 JSON 可序列化值：None 会触发 LangGraph 的 UnboundLocalError（见 resume()）。
_RESUME_NO_ANSWER: dict[str, Any] = {"cancelled": True}


async def run(req: RunRequest, seq_start: int = FIRST_SEQ) -> AsyncIterator[SseEvent]:
    """执行一次 agent 运行，返回事件流（可能在 ask_user 处暂停并发出 need_clarification）。"""
    compiled = graph()
    config = _config(compiled, req.run_id)
    # 状态里存 dict 而非 pydantic 实例（挂 checkpointer 后整份状态要可序列化，见 state.py）
    async for event in _stream(compiled, {"req": req.model_dump()}, config, seq_start, req.run_id):
        yield event


async def resume(run_id: str, answer: Any, seq_start: int = FIRST_SEQ) -> AsyncIterator[SseEvent]:
    """把用户在澄清卡上的选择塞回图里，从断点继续跑。

    暂停态按 ``thread_id=run_id`` 从 checkpointer 取回；**已完成的工具调用不会重跑**
    （状态里已有它们的结果，图从 interrupt 点继续）。
    """
    compiled = graph()
    if not compiled.checkpointer:
        yield SseEvent(seq=seq_start, type="error",
                       data={"code": "NEED_CHECKPOINTER",
                             "message": "HITL 未启用（AIOS_HITL=false）：无挂起态可恢复",
                             "retryable": False})
        yield SseEvent(seq=seq_start + 1, type="run.failed",
                       data={"reason": "no checkpointer", "error_code": "NEED_CHECKPOINTER"})
        return
    config = _config(compiled, run_id)
    # resume 值不能是 None：LangGraph 的 pregel/_loop.py 用 `if resume_is_map := (...)` 做 walrus
    # 赋值，传 None 时该赋值不执行，紧接着的 `if not writes and not resume_is_map` 抛
    # UnboundLocalError（MODEL_STREAM_ERROR，run 直接失败）。用户「关掉表单卡/不选」时
    # Java 侧透传的就是 null ⇒ 必须在此归一，否则一次放弃澄清就把整轮对话打成失败。
    #
    # ★ 墙钟起点必须重置（2026-12-08 真机 run_20261208150511_609711）：
    #   nodes._clock() 从 state["started_at"] 重建 WallClock，而 checkpointer 恢复的是
    #   **首轮**的 started_at。于是「首轮推理耗时 + 用户看澄清卡思考的几十秒」全被计入同一
    #   120s 预算，resume 可用的时间所剩无几，多跑两轮就撞 WALL_TIME_EXCEEDED。
    #   墙钟护栏的语义应是「单次连续执行的机器时间」，不该把人类等待写进预算。
    #   用 Command.update 把 started_at 覆盖成当前时刻，让续跑重新拿到完整预算。
    resume_value = _RESUME_NO_ANSWER if answer is None else answer
    resume_cmd = Command(resume=resume_value, update={"started_at": time.monotonic()})
    async for event in _stream(compiled, resume_cmd, config, seq_start, run_id):
        yield event


def _config(compiled, run_id: str) -> dict | None:
    """有 checkpointer 才传 thread_id（= run_id）；没有续跑语义时传了只会误导。"""
    return {"configurable": {"thread_id": run_id}} if compiled.checkpointer else None


async def _stream(compiled, stream_input, config: dict | None, seq_start: int,
                  run_id: str) -> AsyncIterator[SseEvent]:
    """抽干一次图执行的事件，处理错误语义，并在「停在 interrupt」时补发 need_clarification。"""
    seq = seq_start
    try:
        async for chunk in compiled.astream(stream_input, config, stream_mode="custom"):
            if not isinstance(chunk, dict) or "type" not in chunk:
                continue
            yield SseEvent(seq=seq, type=chunk["type"], data=chunk.get("data") or {})
            seq += 1
        # 流正常结束：若图停在 interrupt（等用户输入），补发 need_clarification 后结束本轮
        async for event in _pause_events(compiled, config, seq):
            yield event
            seq = event.seq + 1
    except cancellation.RunCancelled as exc:
        # ★ docs/126 §1：用户点「停止生成」不是错误 —— 不发 error / run.failed，
        #   只发一个 run.cancelled 让前端收口（Java 侧已把 DB 状态置 CANCELLED）。
        logger.info("run %s: 用户取消，图执行已停止", exc.run_id or run_id)
        yield SseEvent(seq=seq, type="run.cancelled",
                       data={"run_id": exc.run_id or run_id, "reason": "user_cancelled"})
    except GuardError:
        raise  # 交由 app/main.py 的 event_stream 统一转成 error + run.failed
    except UpstreamError as exc:  # 上游非 200：统一映射成 MODEL_* 载荷
        # 原始 JSON（含 request_id、密钥片段、供应商内部措辞）**只进日志**；
        # 对外只给「一句人话 + 一句建议 + 错误编号」（docs/73 §5）。
        # 2026-10-31 与 2026-11-04 两次用户截图都是这条泄漏：
        # 「生成失败：{"code":"MODEL_UPSTREAM_ERROR",...,"detail":"status=404 {...}"}」。
        logger.warning("run %s 上游模型失败（重试已耗尽）：status=%s model=%s body=%s",
                       run_id, exc.status, exc.model, exc.text[:500])
        payload = exc.payload
        yield SseEvent(seq=seq, type="error", data=payload)
        seq += 1
        yield SseEvent(seq=seq, type="run.failed",
                       data={"reason": "upstream error", "error_code": payload["code"]})
    except Exception as exc:  # 流内异常按 error + run.failed 上报，不中断服务
        # 只对「已经吐过正文」的断流说「内容可能不完整」；其余按异常类型给准确的码。
        # 日志里带上编号本身：用户报「错误编号 xxx」时可直接 grep 到这次 run 的堆栈。
        emitted = seq > seq_start
        logger.exception("graph run %s failed (error_id=%s, emitted=%s, exc=%s)",
                         run_id, run_id, emitted, type(exc).__name__)
        payload = (errors.stream_payload(run_id) if emitted
                   else errors.exception_payload(exc, run_id))
        yield SseEvent(seq=seq, type="error", data=payload)
        seq += 1
        yield SseEvent(seq=seq, type="run.failed",
                       data={"reason": "stream error", "error_code": payload["code"]})


def _frame_type(payload: dict) -> str:
    """根据暂停载荷判定补发哪一帧（**纯函数**，便于单测）。

    判定（三条 HITL 控制链共用 interrupt 底座，靠 payload 形状区分帧类型）：
      - request_form    归一化产物带 ``kind="form"``              ⇒ ``need_form``；
      - request_confirm 归一化产物带 ``kind="confirm"``           ⇒ ``need_confirm``；
      - ask_user        归一化产物只有 ``question`` / ``suggested_options``（无 kind）⇒ ``need_clarification``。

    三条判定互为兜底：显式 ``kind`` 优先于按形状猜测；表单额外兼容「含 form_code 且无 question」，
    避免把表单误判成澄清；其余一律澄清帧 —— 既能兼容未来 ask_user 误带额外键，也不会把确认
    帧降级成澄清卡（确认卡必须带两个按钮，澄清卡是单选 + 一个「确认」提交按钮，两者 UI 语义不同）。
    """
    if not isinstance(payload, dict):
        return "need_clarification"
    if payload.get("kind") == "form":
        return "need_form"
    if payload.get("kind") == "confirm":
        return "need_confirm"
    if "form_code" in payload and "question" not in payload:
        return "need_form"
    return "need_clarification"


async def _pause_events(compiled, config: dict | None, seq: int) -> AsyncIterator[SseEvent]:
    """图停在 interrupt 时补发暂停帧（每个中断点一条）：need_form 或 need_clarification。"""
    if not config:
        return
    try:
        snapshot = await compiled.aget_state(config)
    except Exception as exc:  # 取状态失败不应把正常结束搞成错误
        logger.warning("get_state failed: %s", exc)
        return
    # 这个地方极容易漏：`_frame_type` 是唯一的帧类型判定点，新增控制链时不改它，
    # 新帧会被当成澄清帧发出去 —— 前端渲染成单选卡，用户无法完成决策。
    for task in getattr(snapshot, "tasks", ()) or ():
        for itr in getattr(task, "interrupts", ()) or ():
            payload = getattr(itr, "value", itr)
            data = payload if isinstance(payload, dict) else {"question": str(payload)}
            # 按 payload 区分帧类型：request_form → need_form；
            # request_confirm → need_confirm；ask_user → need_clarification。
            yield SseEvent(seq=seq, type=_frame_type(data), data=data)
            seq += 1
