# -*- coding: utf-8 -*-
"""本地非遗索引检索工具（Phase 1，2026-12-10）。

索引存在时：项目名/传承人姓名/简历关键词/工坊名检索走本地 SQLite，毫秒级返回，
不访问上游；索引缺失或开关关闭时返回 ``fallback="hub"``，由 heritage_query 退回
hub 的服务端分页搜索（docs/127）。
"""
from __future__ import annotations

from aios_ai.config import settings
from aios_ai.knowledge import ich_index

TOOL_NAME = "ich_search"

ICH_SEARCH_TOOL: dict = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "本地四川非遗索引：按项目名、传承人姓名、简历关键词、工坊名检索，"
            "支持地区与级别过滤；毫秒级返回，不访问上游。"
            "索引不可用时返回 fallback=hub，由 heritage_query 回退上游检索。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "名称/关键词，如 蜀锦、樊德然、糖画"},
                "kind": {"type": "string",
                         "enum": ["auto", "project", "inheritor", "shop"],
                         "description": "检索类型，默认 auto"},
                "area": {"type": "string",
                         "description": "市州正式名或简称，如 成都市 / 泸州；不传为全省"},
                "level": {"type": "string",
                          "enum": ["un", "country", "province", "city", "county"],
                          "description": "级别；按 level_name 本地过滤"},
                "limit": {"type": "integer",
                          "description": "最多返回条数，默认 20，上限 50"},
            },
            "required": ["query"],
        },
    },
}


def _path() -> str | None:
    return getattr(settings, "ich_index_path", "") or None


def available() -> bool:
    if not bool(getattr(settings, "ich_index_enabled", True)):
        return False
    return ich_index.available(_path())


async def invoke(arguments: dict | None = None) -> dict:
    args = arguments or {}
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "tool": TOOL_NAME,
                "error": "缺少 query：请提供项目名/传承人姓名/工坊名关键词",
                "fallback": "hub"}
    if not available():
        return {"ok": False, "tool": TOOL_NAME,
                "error": "本地非遗索引未构建，已回退上游检索",
                "fallback": "hub"}

    kind = str(args.get("kind") or "auto").lower()
    if kind not in ("auto", "project", "inheritor", "shop"):
        kind = "auto"
    area = str(args.get("area") or "")
    level = str(args.get("level") or "")
    try:
        limit = max(1, min(int(args.get("limit") or 20), 50))
    except (TypeError, ValueError):
        limit = 20

    path = _path()
    meta = ich_index.load_meta(path)
    try:
        rows = ich_index.search(path, query, kind=kind, area=area,
                                level=level, limit=limit)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "tool": TOOL_NAME,
                "error": f"本地索引查询失败：{exc}", "fallback": "hub"}

    scanned = meta.get(f"{kind}_count") if kind in ("project", "inheritor", "shop") else None
    data = {
        "dataList": rows,
        "totalCount": len(rows),
        "scannedCount": scanned if isinstance(scanned, int) else len(rows),
        "pages": 1,
        "complete": True,
        "truncated": False,
    }
    return {
        "ok": True,
        "tool": TOOL_NAME,
        "mode": "local",
        "source": "scfy",
        "query": {"query": query, "kind": kind, "area": area, "level": level},
        "data": data,
        "index": meta,
        "warnings": [],
    }
