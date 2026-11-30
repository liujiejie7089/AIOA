# -*- coding: utf-8 -*-
"""非遗多维查询（项目名称 / 地区 / 类别 / 级别 / 传承人 / 时间）。

为什么要有这一层
----------------
scfy 的 69 个只读 MCP 工具是**单一维度**接口：``project_list_by_area`` 只能按市州
分页，``inheritor_list_by_area`` 同样只按市州，``level`` 实测只有 country 生效，
**没有按项目名称 / 传承人姓名搜索、没有任意时间区间**。用户一句「成都的国家级蜀锦
项目是谁在传」要拆成多次调用，模型经常只调一次就把「接口返回空」当成「没有数据」。

这里把拆分做成**确定性规划**：
1. 只调用既有 MCP 工具（租户闸门、只读缓存、审计、熔断口径都不变），单次最多 4 次；
2. 在项目/传承人列表上做**本地子串筛选**——筛选只删不增，字段逐字取自上游；
3. 级别用 `project_count_by_area` 的**权威计数**兜底（``level`` 参数不可靠）；
4. 全部接口都没命中才走 `web_search`，每条结果带 ``source.url``，
   并显式警告「未经非遗库核验」；**不编造任何字段**；
5. 接入受控 / 上游故障不是「没命中」，**不触发联网兜底**（防止绕过租户闸门）。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable

from aios_ai.tools import web_search as web_search_tool

logger = logging.getLogger("aios.ai.heritage_query")

TOOL_NAME = "heritage_query"
SOURCE_LABEL = "四川非遗数据库（scfy）"

HERITAGE_QUERY_TOOL: dict = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "四川非遗多维查询：按项目名称、地区（市州简称）、类别（门类）、级别、"
            "传承人姓名、时间/批次组合筛选。内部调用非遗连接器只读接口；全部未命中时"
            "自动联网检索并在结果里标明数据来源（联网资料未经非遗库核验）。"
            "返回结构化 results/sources/warnings，字段逐字取自数据源，不编造。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "projectName": {"type": "string", "description": "项目名称关键词，如 蜀锦"},
                "area": {"type": "string", "description": "市州简称，如 成都市 / 甘孜州；不传为全省"},
                "category": {"type": "string", "description": "项目/传承人门类，如 传统技艺"},
                "level": {"type": "string", "enum": ["un", "country", "province", "city", "county"],
                          "description": "级别：un 联合国 / country 国家 / province 省 / city 市 / county 县"},
                "inheritor": {"type": "string", "description": "传承人姓名关键词，如 樊德然"},
                "timeRange": {"type": "string", "description": "年份或批次，如 2023 / 2020-2024 / 第一批"},
                "limit": {"type": "integer", "description": "最多返回条数，默认 10，上限 20"},
            },
            "required": [],
        },
    },
}


def is_heritage_tool(name: str) -> bool:
    return str(name or "").strip() == TOOL_NAME


# 上游只认市州简称；全称会静默返回 0 条（docs/89 §7 实测）
_AREA_ALIASES = {
    "甘孜藏族自治州": "甘孜州", "阿坝藏族羌族自治州": "阿坝州",
    "凉山彝族自治州": "凉山州",
}
_LEVEL_LABELS = {
    "un": ("联合国", "教科文"), "country": ("国家级", "国家"),
    "province": ("省级", "省"), "city": ("市级", "市"), "county": ("区县级", "县级"),
}
_MAX_CALLS = 4


def _text(value: Any) -> str:
    return re.sub(r"\s+", "", str(value if value is not None else "")).lower()


def _normalize_area(value: Any) -> str:
    raw = str(value or "").strip()
    return _AREA_ALIASES.get(raw, raw)


def _parse_payload(data: Any) -> dict:
    """MCP 载荷可能是 dict，也可能是 JSON 字符串（ToolOutcome.data）。"""
    if isinstance(data, dict):
        return data
    if isinstance(data, str):
        try:
            obj = json.loads(data)
            return obj if isinstance(obj, dict) else {}
        except (ValueError, TypeError):
            return {}
    return {}


def _upstream_list(payload: dict) -> list:
    data = payload.get("data")
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("dataList", "list", "records", "items", "listData"):
            v = data.get(key)
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
    return []


def _source(payload: dict, tool: str, *, url: str = "") -> dict:
    out = {
        "kind": "scfy",
        "label": SOURCE_LABEL,
        "tool": tool,
        "endpoint": str(payload.get("endpoint") or ""),
    }
    if url:
        out["url"] = url
    return out


def _item(kind: str, fields: dict, source: dict) -> dict:
    """字段逐字取自上游；标题只从原字段里挑，不拼接、不生成。"""
    title = ""
    for key in ("project_name", "name", "title", "level_name", "keyword_"):
        if fields.get(key):
            title = str(fields[key])
            break
    return {"kind": kind, "title": title, "fields": fields, "source": source}


def build_plan(filters: dict) -> list[dict]:
    """按查询维度生成**有上限**的调用计划。顺序稳定，便于回归断言。"""
    plan: list[dict] = []
    area = _normalize_area(filters.get("area"))
    # 只问传承人姓名时不拉项目全量（area 只是限定范围，不是要项目清单），
    # 避免结果里混进几十条无关项目；有任何项目维度则照常拉。
    has_project = (any(filters.get(k) for k in ("projectName", "category", "level"))
                   or not filters.get("inheritor"))
    if filters.get("inheritor"):
        plan.append({"tool": "mcp__scfy__inheritor_list_by_area",
                     "args": {"area": area, "pageNum": 1, "pageSize": 100},
                     "purpose": "inheritor"})
    if has_project:
        plan.append({"tool": "mcp__scfy__project_list_by_area",
                     "args": {"area": area, "pageNum": 1, "pageSize": 100},
                     "purpose": "project"})
    if filters.get("level"):
        plan.append({"tool": "mcp__scfy__project_count_by_area",
                     "args": {}, "purpose": "levelCount"})
    if filters.get("category") and not filters.get("timeRange"):
        plan.append({"tool": "mcp__scfy__project_type_data",
                     "args": {"level": filters.get("level") or "country"},
                     "purpose": "categoryCount"})
    if filters.get("timeRange"):
        t = str(filters["timeRange"]).strip()
        if re.fullmatch(r"20\d{2}", t):
            plan.append({"tool": "mcp__scfy__heritage_activity_by_year",
                         "args": {"year": t}, "purpose": "year"})
        else:
            plan.append({"tool": "mcp__scfy__project_batch_data",
                         "args": {}, "purpose": "batch"})
    if not plan:
        # 没有任何过滤条件：给一个全省项目清单，避免空工具调用
        plan.append({"tool": "mcp__scfy__project_list_by_area",
                     "args": {"pageNum": 1, "pageSize": 100}, "purpose": "project"})
    return plan[:_MAX_CALLS]


def _match_level(row: dict, level: str) -> bool:
    labels = _LEVEL_LABELS.get(level, ())
    text = _text(" ".join(str(row.get(k) or "") for k in
                          ("project_level", "inheritor_level", "level_name")))
    if text == level:
        return True
    return any(_text(label) in text for label in labels)


def _match_time(row: dict, time_range: str) -> bool:
    text = str(time_range or "").strip()
    blob = " ".join(str(row.get(k) or "") for k in row if k not in ("resume", "remark"))
    years = re.findall(r"20\d{2}", text)
    if len(years) >= 2:
        lo, hi = sorted(map(int, years))[:2]
        found = [int(y) for y in re.findall(r"20\d{2}", blob)]
        return any(lo <= y <= hi for y in found) if found else True
    needle = _text(text)
    return needle in _text(blob) if needle else True


async def invoke(
    arguments: dict | None = None,
    *,
    invoke_fn: Callable,
    search_fn: Callable | None = None,
) -> dict:
    """执行多维查询。

    ``invoke_fn(name, args)`` 必须是 ``ToolClient.invoke``（或测试中同签名桩）——
    这样租户闸门、MCP 熔断、超时都在既有链路上，不会被这里绕过。
    """
    args = arguments or {}
    filters = {k: args.get(k) for k in
               ("projectName", "area", "category", "level", "inheritor", "timeRange")
               if args.get(k) not in (None, "")}
    try:
        limit = max(1, min(int(args.get("limit") or 10), 20))
    except (TypeError, ValueError):
        limit = 10

    plan = build_plan(filters)
    results: list[dict] = []
    sources: list[dict] = []
    warnings: list[str] = []
    denied = False
    upstream_error = ""
    stats: dict = {}

    for step in plan:
        outcome = await invoke_fn(step["tool"], step["args"])
        # M3（2026-11-30）：接入受控改为结构化信号。旧实现靠错误文案关键词猜，
        #   payload 里 accessDenied=true 却只被记成 warning 时漏判 ⇒ 联网兜底绕过租户闸门。
        #   以 ToolOutcome.accessDenied（client.py 从载荷布尔字段透传）为准。
        if getattr(outcome, "accessDenied", False):
            denied = True
        if not getattr(outcome, "ok", False):
            err = str(getattr(outcome, "error", "") or "")
            upstream_error = upstream_error or err
            warnings.append(f"{step['tool']} 调用失败：{err[:120] or '未知原因'}")
            continue
        payload, payload_denied = _payload_failed(getattr(outcome, "data", None), warnings,
                                                  step["tool"])
        if payload_denied:
            denied = True
        if payload is None:
            continue
        src = _source(payload, step["tool"])
        if src not in sources:
            sources.append(src)
        rows = _upstream_list(payload)
        purpose = step["purpose"]

        if purpose in ("project", "inheritor"):
            for row in rows:
                if purpose == "project":
                    if filters.get("projectName") and _text(filters["projectName"]) not in _text(
                            " ".join(str(row.get(k) or "") for k in
                                     ("project_name", "project_base_id"))):
                        continue
                    key_fields = ("project_name", "project_base_id", "project_level", "level_name")
                else:
                    if filters.get("inheritor") and _text(filters["inheritor"]) not in _text(
                            str(row.get("name") or "")):
                        continue
                    # id 必须留下：后续 inheritor_detail 要它，且它来自上游不是本地生成
                    key_fields = ("id", "name", "inheritor_base_id",
                                  "inheritor_level", "level_name")
                if filters.get("level") and not _match_level(row, str(filters["level"])):
                    continue
                if filters.get("timeRange") and not _match_time(row, str(filters["timeRange"])):
                    continue
                fields = {k: row[k] for k in key_fields if k in row}
                # 类别字段只在里层存在时才用来筛；没有就不装作筛过
                if filters.get("category"):
                    cat_fields = {k: row[k] for k in
                                  ("project_type", "type_name", "category", "project_category")
                                  if k in row}
                    if cat_fields:
                        if _text(filters["category"]) not in _text(" ".join(map(str, cat_fields.values()))):
                            continue
                        fields.update(cat_fields)
                    else:
                        # 列表里没有门类字段时**不能装作筛过**：只把门类统计作为旁证，
                        # 并明确告诉调用方这一维没有逐条核验。
                        warnings.append("列表接口未返回门类字段，类别筛选仅依据门类统计")
                results.append(_item(purpose, fields, src))
        elif purpose in ("levelCount", "categoryCount", "year", "batch"):
            data = payload.get("data")
            stats[purpose] = data
            if isinstance(data, dict):
                nested = [v for v in data.values() if isinstance(v, list)]
                if nested:
                    # 统计接口常把列表藏在具名 key 下（如 line_province / dataList）
                    for group in nested:
                        for row in group[:limit]:
                            if isinstance(row, dict):
                                results.append(_item("stat", row, src))
                elif data:
                    # 单条统计（如 {year:"2023", count:3}）整条保留，不拆成两条
                    results.append(_item("stat", data, src))
            elif isinstance(data, list):
                for row in data[:limit]:
                    results.append(_item("stat", row, src))
    warnings = list(dict.fromkeys(warnings))   # 逐行判定会重复写同一句，收口时去重

    # 去重（同一项目同时被列表与统计返回时只留一条）
    seen: set[str] = set()
    unique: list[dict] = []
    for r in results:
        sig = json.dumps(r, ensure_ascii=False, sort_keys=True)
        if sig not in seen:
            seen.add(sig)
            unique.append(r)
    results = unique[:limit]

    if denied:
        # 接入受控是授权问题，不是"没查到"；联网兜底会绕过租户闸门，必须禁止
        return {"ok": False, "tool": TOOL_NAME, "mode": "denied", "query": filters,
                "results": [], "sources": sources, "warnings": warnings,
                "error": "非遗连接器接入受控，未执行查询；这类失败不能用联网结果替代"}
    if not results:
        if upstream_error and all("调用失败" in w for w in warnings):
            return {"ok": False, "tool": TOOL_NAME, "mode": "error", "query": filters,
                    "results": [], "sources": sources, "warnings": warnings,
                    "error": "非遗接口调用失败：" + upstream_error[:200]}
        fallback = await _web_fallback(filters, limit, search_fn, warnings)
        fallback["sources"] = sources + fallback["sources"]
        return fallback

    return {"ok": True, "tool": TOOL_NAME, "mode": "api", "query": filters,
            "results": results, "sources": sources, "stats": stats,
            "warnings": warnings, "callCount": len(plan)}


def _payload_failed(data: Any, warnings: list[str], tool: str) -> tuple[dict | None, bool]:
    """返回 (载荷或 None, 是否接入受控)。M3：denied 必须是结构化布尔，不靠文案。"""
    payload = _parse_payload(data)
    denied = payload.get("accessDenied") is True
    if payload.get("ok") is False or denied:
        warnings.append(f"{tool} 返回业务失败：{str(payload.get('errors') or '')[:120]}")
        return None, denied
    return payload, False


async def _web_fallback(filters: dict, limit: int, search_fn: Callable | None,
                        warnings: list[str]) -> dict:
    parts = ["四川", "非遗"]
    for key in ("projectName", "area", "category", "level", "inheritor", "timeRange"):
        if filters.get(key):
            parts.append(str(filters[key]))
    query = " ".join(parts)
    if search_fn is None:
        ok, data, error = await web_search_tool.invoke(web_search_tool.WEB_SEARCH_TOOL_NAME,
                                                       {"query": query, "count": min(6, limit)})
    else:
        ok, data, error = await search_fn({"query": query, "count": min(6, limit)})
    if not ok:
        return {"ok": False, "tool": TOOL_NAME, "mode": "web_failed", "query": filters,
                "results": [], "sources": [], "warnings": warnings + [str(error or "联网检索失败")],
                "error": "非遗接口未命中，联网兜底也失败：" + str(error or "未知原因")[:200]}
    rows = (data or {}).get("results") or []
    results: list[dict] = []
    sources: list[dict] = []
    for row in rows[:limit]:
        url = str(row.get("url") or "")
        src = {"kind": "web", "label": "联网公开资料", "url": url}
        if src not in sources:
            sources.append(src)
        results.append(_item("web", {"title": row.get("title") or "",
                                     "摘要": row.get("snippet") or ""}, src))
    warnings.append("非遗接口未命中；以下为联网公开资料，未经四川非遗数据库核验，请以官方数据为准")
    return {"ok": True, "tool": TOOL_NAME, "mode": "web_fallback", "query": filters,
            "results": results, "sources": sources, "warnings": warnings,
            "searchQuery": query}
