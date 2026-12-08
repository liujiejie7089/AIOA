# -*- coding: utf-8 -*-
"""S2（docs/113）问题级答案缓存：默认关闭、租户/模型/数据源隔离、可回退。

设计纪律（务必遵守，否则会变成跨租户泄露或答案串味的源头）：

1. **默认关闭**。必须显式设 ``AIOS_ANSWER_CACHE_TTL>0`` 才启用；不设置时
   :func:`get` 恒返回 None，行为与改造前逐字一致。
2. **缓存键必须包含租户 + 用户可见身份无关项 + 模型 + 数据源版本 + 规范化问题**。
   刻意**不含** userId：答案必须对所有同租户用户一致；若答案与用户身份相关（权限、
   待办、额度），调用方必须用 ``scope_key`` 把身份/数据范围显式纳入键，或干脆不要缓存。
3. **只缓存显式标记为可缓存的答案**（调用方传 ``cacheable=True``）。工具失败、拒答、
   带附件、HITL 暂停、聚合类问题一律不缓存 —— 这类答案要么时效性太强，要么含个人数据。
4. **回放的是「答案数据」，不是 SSE 事件流**。本模块只提供 get/put，事件序列由调用方
   按其 SSE 契约生成，避免把 run_id/trace_id 等不可回放字段固化进缓存。

用法（调用方）：
    key = cache_key(req, data_version="scfy-2026")
    hit = get(key)                      # None = 未命中/未启用
    if hit is None:
        ... 正常跑图，拿到 answer ...
        put(key, {"content": answer, "citations": [...]}, cacheable=is_deterministic)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict
from typing import Any

from aios_ai.prompt.routing import is_fact_question

_cache: "OrderedDict[str, tuple[float, dict]]" = OrderedDict()
_lock = threading.Lock()
_MAX = int(os.environ.get("AIOS_ANSWER_CACHE_MAX", "512") or 512)


def ttl() -> float:
    """缓存 TTL（秒）；<=0 表示关闭。默认 0（关闭）。"""
    try:
        return float(os.environ.get("AIOS_ANSWER_CACHE_TTL", "0") or 0)
    except ValueError:
        return 0.0


def enabled() -> bool:
    return ttl() > 0


def eligible(req: Any) -> bool:
    """是否允许为本请求做答案级缓存（调用前判据，S1/S2 同源）。

    只有默认关闭时恒 False；开启后也只放「自包含非遗事实问句」进来。个人额度、
    审批、待办、附件、历史上下文、图片类问句全部排除，避免把个性化答案当公共答案。
    """
    return enabled() and is_fact_question(req)


def current_data_version() -> str:
    """人工失效开关：上游口径变更后改这个值，旧缓存立即整体失配。"""
    return str(os.environ.get("AIOS_ANSWER_CACHE_VERSION", "") or "")


def _normalize(text: str) -> str:
    """问题规范化：去空白、统一大小写、折叠重复标点。不改字，只做键对齐。"""
    s = (text or "").strip().lower()
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[，,。.!！？?、；;：:]+", "", s)
    return s


def cache_key(req: Any, *, data_version: str | None = None, scope_key: str = "") -> str:
    """构造缓存键。字段缺失时用空串，不抛异常（缓存是加强项，不能拖垮主链路）。

    ``data_version`` 传 None 时取 ``AIOS_ANSWER_CACHE_VERSION``，便于运维一键失效。
    连接器开关与模型账号（providerKey/model）也必须进键：否则「关掉连接器」或
    「换用户自己的 Key/模型」后仍命中旧答案，属于跨场景串数据。
    """
    uc = getattr(req, "user_context", None)
    tenant = getattr(uc, "tenant_id", 0) or 0
    text = getattr(req, "text", "") or ""
    model = getattr(req, "model_ref", "") or ""
    # scope/expert 改变答案口径，必须进键；kb_on 同理。
    scope = getattr(req, "scope", None) or {}
    expert = getattr(req, "expert", None) or {}
    kb_on = getattr(req, "kb_on", None)
    cred = getattr(req, "model_credential", None)
    cred_marker = {
        "provider": str(getattr(cred, "providerKey", "") or ""),
        "model": str(getattr(cred, "model", "") or ""),
        "id": str(getattr(cred, "credentialId", "") or ""),
    }
    disabled = sorted(str(c).strip() for c in (getattr(req, "disabled_connectors", None) or [])
                      if str(c).strip())
    payload = {
        "tenant": tenant,
        "q": _normalize(text),
        "model": model,
        "cred": cred_marker,
        "disabled": disabled,
        "data": current_data_version() if data_version is None else data_version,
        "scope": json.dumps(scope, sort_keys=True, ensure_ascii=False, default=str),
        "expert": json.dumps(expert, sort_keys=True, ensure_ascii=False, default=str),
        "kb": bool(kb_on),
        "extra": scope_key,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def get(key: str) -> dict | None:
    if not enabled():
        return None
    now = time.time()
    with _lock:
        item = _cache.get(key)
        if item is None:
            return None
        ts, value = item
        if now - ts > ttl():
            _cache.pop(key, None)
            return None
        _cache.move_to_end(key)
        return dict(value)  # 副本，防调用方改到缓存内容


def put(key: str, value: dict, *, cacheable: bool = True) -> bool:
    if not enabled() or not cacheable:
        return False
    with _lock:
        _cache[key] = (time.time(), dict(value))
        _cache.move_to_end(key)
        while len(_cache) > _MAX:
            _cache.popitem(last=False)
    return True


def storeable(completed: dict | None, run_completed: dict | None) -> bool:
    """后置判据：只有「成功收口 + 非空正文 + 全部工具成功 + 无非遗来源」才写缓存。

    缓存的是答案数据而非 SSE 事件；拒答、失败、兜底状态说明、带引用（可能来自
    时效知识库）的回答都不写 —— 宁可少命中，也不把半成品或个性化内容固化。
    """
    if not isinstance(completed, dict):
        return False
    content = str(completed.get("content") or "").strip()
    if not content or "本轮回答不完整" in content:
        return False
    if isinstance(run_completed, dict) and run_completed.get("delivery_complete") is False:
        return False
    if completed.get("citations"):
        return False
    calls = completed.get("tool_calls") or []
    if not calls:
        return False
    for call in calls:
        if not isinstance(call, dict) or not call.get("ok"):
            return False
        name = str(call.get("name") or "")
        if not (name.startswith("mcp__scfy__")
                or name in ("heritage_query", "heritage_workshop_query")):
            return False
    return True


def clear() -> None:
    """清空缓存（单测/配置热更新用）。"""
    with _lock:
        _cache.clear()


def stats() -> dict[str, Any]:
    return {"enabled": enabled(), "ttl": ttl(), "size": len(_cache), "max": _MAX}
