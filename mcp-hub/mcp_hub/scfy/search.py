# -*- coding: utf-8 -*-
"""scfy 服务端分页搜索（2026-12-10）。

背景：``heritage_query`` 原来固定 ``pageNum=1,pageSize=100``，目标在第 101 条之后
会被静默漏掉。这里把 CLI ``scfy_client._iter_pages`` 的停止条件移植到 hub：

  · 空页 → 停；
  · ``page * page_size >= totalCount`` → 停；
  · 达到 ``max_pages`` / ``budget_s`` → 停，并如实标 ``truncated``；
  · 已收集足够候选 → 可提前停。

本模块只做纯逻辑：``fetch_page(page, size)`` 由调用方注入（真实实现走 httpx，
测试里用内存页），因此不依赖 FastMCP / 网络，便于单测。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Awaitable, Callable

# 上游只认市州正式名；口语简称会静默返回 0 条（与 heritage_query 同口径）。
_AREA_ALIASES = {
    "成都": "成都市", "自贡": "自贡市", "攀枝花": "攀枝花市", "泸州": "泸州市",
    "德阳": "德阳市", "绵阳": "绵阳市", "广元": "广元市", "遂宁": "遂宁市",
    "内江": "内江市", "乐山": "乐山市", "南充": "南充市", "眉山": "眉山市",
    "宜宾": "宜宾市", "广安": "广安市", "达州": "达州市", "雅安": "雅安市",
    "巴中": "巴中市", "资阳": "资阳市",
    "甘孜": "甘孜州", "阿坝": "阿坝州", "凉山": "凉山州",
    "四川": "四川省",
    "甘孜藏族自治州": "甘孜州", "阿坝藏族羌族自治州": "阿坝州",
    "凉山彝族自治州": "凉山州",
}

_LEVEL_LABELS = {
    "un": ("联合国", "教科文"), "country": ("国家级", "国家"),
    "province": ("省级", "省"), "city": ("市级", "市"), "county": ("区县级", "县级"),
}

_LIST_KEYS = ("dataList", "list", "records", "items", "listData")
_DEDUPE_KEYS = ("project_base_id", "inheritor_base_id", "id")


def _norm(value: Any) -> str:
    return re.sub(r"\s+", "", str(value if value is not None else "")).lower()


def normalize_area(value: Any) -> str:
    raw = str(value or "").strip()
    return _AREA_ALIASES.get(raw, raw)


def _match_level(row: dict, level: str) -> bool:
    if not level:
        return True
    text = _norm(" ".join(str(row.get(k) or "") for k in
                          ("project_level", "inheritor_level", "level_name")))
    if text == _norm(level):
        return True
    return any(_norm(label) in text for label in _LEVEL_LABELS.get(level, ()))


def project_matcher(keyword: Any, *, level: str = "", category: str = ""):
    """项目行匹配：名称/编号子串 + 级别 + 门类。

    门类字段在列表接口里可能缺失；缺失时**不假装筛过**（保留该行），
    由调用方在 warnings 里说明。
    """
    kw = _norm(keyword)
    cat = _norm(category)

    def match(row: dict) -> bool:
        if kw:
            blob = _norm(" ".join(str(row.get(k) or "") for k in
                                  ("project_name", "project_base_id")))
            if kw not in blob:
                return False
        if not _match_level(row, level):
            return False
        if cat:
            fields = [row.get(k) for k in
                      ("project_type", "type_name", "category", "project_category")
                      if row.get(k)]
            if fields and cat not in _norm(" ".join(map(str, fields))):
                return False
        return True

    return match


def inheritor_matcher(keyword: Any, *, level: str = ""):
    """传承人行匹配：姓名子串 + 级别。"""
    kw = _norm(keyword)

    def match(row: dict) -> bool:
        if kw and kw not in _norm(row.get("name")):
            return False
        return _match_level(row, level)

    return match


def _dedupe_key(row: dict) -> str:
    for key in _DEDUPE_KEYS:
        value = row.get(key)
        if value not in (None, ""):
            return f"{key}:{value}"
    return json.dumps(row, sort_keys=True, ensure_ascii=False)


def _items_of(data: Any) -> list:
    if not isinstance(data, dict):
        return []
    for key in _LIST_KEYS:
        value = data.get(key)
        if isinstance(value, list):
            return value
    return []


def _int_or_zero(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


async def paged_search(
    fetch_page: Callable[[int, int], Awaitable[dict]],
    match: Callable[[dict], bool],
    *,
    limit: int = 20,
    page_size: int = 500,
    max_pages: int = 4,
    budget_s: float = 6.0,
    clock: Callable[[], float] = time.monotonic,
) -> dict:
    """翻页扫描并按 ``match`` 过滤。

    返回 ``{rows, total, scanned, pages, complete, truncated}``：
      · ``scanned`` 是实际看过的原始行数（含未命中的）；
      · ``complete`` 表示是否扫到了数据末尾；
      · ``truncated`` 表示因 limit / max_pages / 预算提前停止。
    """
    limit = max(1, int(limit or 1))
    page_size = max(1, int(page_size or 1))
    max_pages = max(1, int(max_pages or 1))

    rows: list[dict] = []
    seen: set[str] = set()
    scanned = 0
    total = 0
    pages = 0
    complete = False
    truncated = False
    started = clock()

    for page in range(1, max_pages + 1):
        if clock() - started > budget_s:
            truncated = True
            break

        data = await fetch_page(page, page_size) or {}
        items = _items_of(data)
        if total <= 0:
            total = _int_or_zero(data.get("totalCount") if isinstance(data, dict) else 0)
        pages = page

        if not items:
            complete = True
            break

        scanned += len(items)
        for row in items:
            if not isinstance(row, dict) or not match(row):
                continue
            key = _dedupe_key(row)
            if key in seen:
                continue
            seen.add(key)
            rows.append(row)

        if len(rows) >= limit:
            break
        if total and page * page_size >= total:
            complete = True
            break

    if not complete:
        # 扫完了总数（例如最后一页刚好命中 limit）也算完整，避免误报截断。
        complete = bool(total and scanned >= total)
        truncated = not complete

    return {
        "rows": rows[:limit],
        "total": total,
        "scanned": scanned,
        "pages": pages,
        "complete": complete,
        "truncated": truncated,
    }
