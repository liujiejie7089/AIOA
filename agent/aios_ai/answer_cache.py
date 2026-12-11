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

# 允许随答案一起固化的引用来源：只有**库内稳定数据源**。
# 联网（web）/ 知识库（knowledge_base）/ 审批 / 邮件 / 会话一律不放行 —— 前两者
# 时效性强，后几者含个人数据，固化后会跨时间、跨人串味。
_CACHEABLE_CITATION_SOURCES = frozenset({"scfy"})

# 碎片判据：短不等于坏（「共 6 项」是合法短答案），但**半句话**一定是坏的。
# 真机教训（2026-12-08）：模型连查 5 轮都在说「我需要更全面的数据」，正文被过程独白
# 规则剔空后，finalize 回退到 14 字碎片「特别是按十大类别的详细统计。」——这种碎片
# 一旦进缓存，10 分钟内所有同问句的用户都会拿到同一句废话，且比「没缓存」更糟。
# 故按「悬空连词开头」+「极短且无数字」两条判碎片，而不设统一长度线。
_FRAGMENT_HEAD_RE = re.compile(
    r"^\s*(?:特别是|尤其是|另外|此外|同时|并且|而且|但是|不过|因此|所以|其中|综上|"
    r"总之|也就是说|换句话说|这样|然后|接着|其次|最后|以及|还有)")
_MIN_CONTENT_CHARS = 12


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
    return enabled() and is_fact_question(req, ignore_forms=True)


def ineligible_reason(req: Any) -> str:
    """为什么本请求不进入缓存（观测用，不改变 eligible 判定）。"""
    if not enabled():
        return "cache_disabled"
    if getattr(req, "scope", None):
        return "has_scope"
    if getattr(req, "expert", None):
        return "has_expert"
    if getattr(req, "attachments", None) or getattr(req, "attachment_docs", None):
        return "has_attachments"
    if getattr(req, "history", None):
        return "has_history"
    if getattr(req, "form_hint", None):
        return "has_form_hint"
    if getattr(req, "handoff", None):
        return "has_handoff"
    if not is_fact_question(req, ignore_forms=True):
        return "not_fact_question"
    return ""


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
    # 思考模式必须进键（2026-12-08 真机）：同一句「传统技艺类有多少项」，
    # 关闭思考给的是 48 字结论、开启思考给的是带口径与局限的完整分析 ——
    # 不进键就会出现「开了思考却拿到快速模式的短答案」（回放命中）。
    think_mode = getattr(req, "thinking", None)
    think_marker = "deep" if think_mode is True else "fast" if think_mode is False else "auto"
    forms = getattr(req, "available_forms", None) or []
    forms_marker = hashlib.sha256(
        json.dumps(forms, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()[:16] if forms else ""
    payload = {
        "tenant": tenant,
        "q": _normalize(text),
        "model": model,
        "cred": cred_marker,
        "forms": forms_marker,
        "disabled": disabled,
        "think": think_marker,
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
    """后置判据：只有「成功收口 + 非空正文 + 全部工具成功 + 引用来自稳定库」才写缓存。

    缓存的是答案数据而非 SSE 事件；拒答、失败、兜底状态说明、带时效/个性化引用
    （联网、知识库、审批、邮件…）的回答都不写 —— 宁可少命中，也不把半成品或
    个性化内容固化。

    **非遗数据源（``scfy``）的引用必须放行**（2026-12-08 真机修复）：非遗工具每次
    成功调用都会产出条目级引用（项目名/传承人名），若把 citations 一律拦掉，则
    「纯非遗事实问句」这个**唯一被允许缓存的题类**永远写不进缓存，缓存形同虚设。
    安全性由三重约束保证：缓存键含租户 + 数据版本 + TTL（默认 10 分钟），
    且下面的工具白名单已限定「全部调用都是只读非遗查询」。
    """
    if not isinstance(completed, dict):
        return False
    content = str(completed.get("content") or "").strip()
    if not content or "本轮回答不完整" in content:
        return False
    # 工具清单兜底（finalize 在「工具轮跑满仍无正文」时产出）不是答案，绝不能固化。
    if content.startswith("已完成的工具查询结果"):
        return False
    # 碎片（半句话）绝不固化：回退兜底产出的「特别是按十大类别的详细统计。」就是这类。
    if _FRAGMENT_HEAD_RE.match(content):
        return False
    if len(content) < _MIN_CONTENT_CHARS and not re.search(r"\d", content):
        return False
    if isinstance(run_completed, dict) and run_completed.get("delivery_complete") is False:
        return False
    for cite in (completed.get("citations") or []):
        src = str((cite or {}).get("source") or "") if isinstance(cite, dict) else ""
        if src not in _CACHEABLE_CITATION_SOURCES:
            return False
    calls = completed.get("tool_calls") or []
    if not calls:
        return False
    for call in calls:
        if not isinstance(call, dict) or not call.get("ok"):
            return False
        name = str(call.get("name") or "")
        if not (name.startswith("mcp__scfy__")
                or name in ("heritage_query", "heritage_workshop_query", "heritage_eco_query")):
            return False
    return True


def clear() -> None:
    """清空缓存（单测/配置热更新用）。"""
    with _lock:
        _cache.clear()


def stats() -> dict[str, Any]:
    return {"enabled": enabled(), "ttl": ttl(), "size": len(_cache), "max": _MAX}
