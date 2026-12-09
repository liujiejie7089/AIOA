# -*- coding: utf-8 -*-
"""运行级协作式取消注册表（docs/126 §1）。

为什么需要它：2026-12-09 真机确认「停止生成」是假取消 —— Java 的 `RunService.cancel()`
只把 DB 状态改成 CANCELLED，agent 侧既没有 cancel 端点也没有取消标志，模型流和工具轮
照跑不误，`think.delta` 继续产生（用户看到「还在思考」）。

设计纪律：
1. **协作式**，不是强杀：在模型流式分片、工具调用边界检查 Event；正在进行的单次
   HTTP 请求会读完当前分片。这是 `P95 ≤ 300ms` 的达成路径，不做内核级线程终止。
2. **按 run_id 索引**：并发多 run 互不干扰；取消只影响目标 run。
3. **只增不减的 Event 生命周期**：`set` 后不删除，避免「取消后再 subscribe 拿到新 Event」
   的竞态。代价是进程内条目随 run 数增长 —— 由 `prune()` 定期清理已结束的 run。
4. **不碰 HITL**：`graph/nodes.py` 的 `interrupt()` 是澄清卡/表单的暂停语义，
   resume 后节点从头重跑；取消态绝不走 `resume`，由调用方另起新 run。
"""
from __future__ import annotations

import asyncio
import threading
from typing import Dict

_lock = threading.Lock()
_events: Dict[str, asyncio.Event] = {}
_done: set[str] = set()


def ensure(run_id: str) -> asyncio.Event:
    """取（或建）该 run 的取消 Event。"""
    with _lock:
        return _events.setdefault(run_id, asyncio.Event())


def cancel(run_id: str) -> bool:
    """标记取消。返回 True 表示确实从「未取消」变成「已取消」。"""
    if not run_id:
        return False
    ev = ensure(run_id)
    if ev.is_set():
        return False
    ev.set()
    return True


def is_cancelled(run_id: str | None) -> bool:
    if not run_id:
        return False
    ev = _events.get(run_id)
    return bool(ev and ev.is_set())


def mark_done(run_id: str | None) -> None:
    """run 正常结束（SUCCEEDED/FAILED）后调用，供 prune 回收。"""
    if run_id:
        with _lock:
            _done.add(run_id)


def prune(keep_recent: int = 0) -> int:
    """清掉已结束的 Event。

    ``keep_recent`` 保留参数仅为兼容早期调用：结束态 run 不会再被 cancel，
    重连走 Java 的 replay 缓存（不经过本注册表），所以默认全清最安全。
    """
    with _lock:
        stale = [rid for rid in _done if rid in _events]
        keep = max(0, min(keep_recent, len(stale)))
        to_remove = stale[:len(stale) - keep]
        for rid in to_remove:
            _events.pop(rid, None)
        _done.difference_update(to_remove)
        return len(to_remove)


def clear() -> None:
    """仅供单测隔离。"""
    with _lock:
        _events.clear()
        _done.clear()


class RunCancelled(Exception):
    """取消信号在图内部的载体。facade 捕获后转成 `run.cancelled` 事件（非错误）。"""

    def __init__(self, run_id: str = ""):
        super().__init__(f"run {run_id} cancelled by user")
        self.run_id = run_id


def check(run_id: str | None) -> None:
    """检查点：已取消则抛 `RunCancelled`，在流分片/工具边界调用。"""
    if is_cancelled(run_id):
        raise RunCancelled(run_id or "")
