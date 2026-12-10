# -*- coding: utf-8 -*-
"""四川非遗工坊 / 店铺一站式查询（2026-12-07）。

为什么要有这一层
----------------
用户问「四川非遗工坊的分布和类别情况怎么样？」时，豆包能一次给出数量、分布和类别，
而自研系统慢且差。排查结论不是数据源问题：scfy 目录里 ``shop_*`` 工坊工具齐全，
真实接口 50–130ms 全部 PASS。问题在编排层：

1. ``intent_filter`` 的 shop 族正则不含「工坊」，导致 84 个工具全量塞给模型；
2. 生成侧提示词只指向 ``heritage_query``（项目/传承人维度），没有工坊分支；
3. 模型在 84 个 schema 里自行挑工具，常见结果是只调一个、漏掉分布或类别。

这里把「数量 + 类别 + 区域分布 + 清单」做成**确定性规划**，一次工具调用完成：
  · 与 ``heritage_query`` 一样复用 ``ToolClient.invoke``，租户闸门 / 审计 / 熔断不绕开；
  · 只调用既有 ``mcp__scfy__shop_*`` 工具，字段逐字取自上游，不拼接、不推算；
  · **绝不联网兜底**：工坊数据属于非遗库受控数据，联网结果会绕过租户闸门；
  · 接入受控 / 上游失败是结构化状态，不是「没有工坊」，更不是可以编数据的理由。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Callable

logger = logging.getLogger("aios.ai.heritage_workshop_query")

TOOL_NAME = "heritage_workshop_query"
SOURCE_LABEL = "四川非遗数据库（scfy）"

HERITAGE_WORKSHOP_QUERY_TOOL: dict = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "四川非遗工坊/店铺一站式查询：一次返回工坊数量、项目类型类别分布、"
            "区域分布、经营类别汇总和工坊清单。内部调用非遗连接器只读接口，"
            "只取数据源真实字段，不联网、不推算、不编造。"
            "用户问非遗工坊的分布/数量/类别/列表/销售额时优先用本工具。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "area": {"type": "string",
                         "description": "市州名称，如 成都市 / 甘孜州；不传为全省"},
                "limit": {"type": "integer",
                          "description": "工坊清单最多返回条数，默认 10，上限 20"},
            },
            "required": [],
        },
    },
}


def is_heritage_workshop_tool(name: str) -> bool:
    return str(name or "").strip() == TOOL_NAME


# 上游 shop_* 的 cityName 枚举只收市州正式名；四川/全省用空串（与项目接口口径一致）。
_AREA_ALIASES = {
    "成都": "成都市", "自贡": "自贡市", "攀枝花": "攀枝花市", "泸州": "泸州市",
    "德阳": "德阳市", "绵阳": "绵阳市", "广元": "广元市", "遂宁": "遂宁市",
    "内江": "内江市", "乐山": "乐山市", "南充": "南充市", "眉山": "眉山市",
    "宜宾": "宜宾市", "广安": "广安市", "达州": "达州市", "雅安": "雅安市",
    "巴中": "巴中市", "资阳": "资阳市",
    "甘孜": "甘孜州", "阿坝": "阿坝州", "凉山": "凉山州",
    "甘孜藏族自治州": "甘孜州", "阿坝藏族羌族自治州": "阿坝州",
    "凉山彝族自治州": "凉山州",
}
_PROVINCE_WORDS = {"", "四川", "四川省", "全省"}
_PURPOSE_LABELS = {
    "countAndCategory": "工坊数量与项目类型",
    "areaDistribution": "工坊区域分布",
    "categorySummary": "工坊经营类别汇总",
    "list": "工坊清单",
}
# 只保留业务字段；接口地址/内部编码不回注模型（沿用 heritage_query 的用户可见口径）。
_DROP_KEYS = {"endpoint", "url", "api", "path", "tool", "code", "areaCode", "cityCode"}
_MAX_CALLS = 4
# limit 只约束「工坊清单」长度；数量/类别/分布是回答的主干，不能被 limit=1 挤掉。
_RESULT_CAP = 30


def _normalize_city(value: Any) -> str:
    raw = str(value or "").strip()
    if raw in _PROVINCE_WORDS:
        return ""
    return _AREA_ALIASES.get(raw, raw)


def build_plan(filters: dict | None = None) -> list[dict]:
    """稳定的四步计划：数量+类别、区域分布、经营汇总、清单。"""
    f = filters or {}
    city = _normalize_city(f.get("area"))
    try:
        limit = max(1, min(int(f.get("limit") or 10), 20))
    except (TypeError, ValueError):
        limit = 10
    return [
        {"tool": "mcp__scfy__shop_pie_and_stores",
         "args": {"cityName": city}, "purpose": "countAndCategory"},
        {"tool": "mcp__scfy__shop_map_chart",
         "args": {"cityName": city}, "purpose": "areaDistribution"},
        {"tool": "mcp__scfy__shop_category_sum",
         "args": {"cityName": city}, "purpose": "categorySummary"},
        # shop_table 的 schema 只声明 cityName，额外 pageSize 会被上游校验拒绝；
        # 条数在下面本地截断，不改上游参数。
        {"tool": "mcp__scfy__shop_table",
         "args": {"cityName": city}, "purpose": "list"},
    ][:_MAX_CALLS]


def _parse_payload(data: Any) -> dict:
    if isinstance(data, dict):
        return data
    if isinstance(data, str):
        try:
            obj = json.loads(data)
            return obj if isinstance(obj, dict) else {}
        except (ValueError, TypeError):
            return {}
    return {}


def _upstream_groups(payload: dict) -> list[tuple[str, list[dict]]]:
    """工坊接口的列表可能落在 data 下，也可能落在多个具名 key 下。

    返回 (分组 key, 行列表) 列表，**所有具名分组都保留**：
    ``shop_map_chart`` 真实回包同时含 type1 / type2 / type3 三档区域分布，
    旧实现命中第一个 list 就 return ⇒ 区县级（type2/type3）被静默丢弃（M4）。
    """
    data = payload.get("data")
    if isinstance(data, list):
        rows = [x for x in data if isinstance(x, dict)]
        return [("", rows)] if rows else []
    if not isinstance(data, dict):
        return []
    groups: list[tuple[str, list[dict]]] = []
    for key in ("dataList", "list", "records", "items", "pieChartList",
                "type1", "type2", "type3"):
        rows = data.get(key)
        if isinstance(rows, list):
            dict_rows = [x for x in rows if isinstance(x, dict)]
            if dict_rows:
                groups.append((key, dict_rows))
    return groups


def _upstream_rows(payload: dict) -> list[dict]:
    """兼容旧调用：把所有分组的行拉平（新代码应优先用 _upstream_groups）。"""
    return [row for _, rows in _upstream_groups(payload) for row in rows]


def _scalar_fields(payload: dict) -> dict:
    """stores / offlineSales / laozihaoZh 这类标量统计，逐字取自上游。"""
    out: dict = {}
    for container in (payload, payload.get("data")):
        if not isinstance(container, dict):
            continue
        for key, value in container.items():
            name = str(key)
            if name in _DROP_KEYS or name.startswith("_"):
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                continue
            out[name] = value
    return out


def _source() -> dict:
    return {"kind": "scfy", "label": SOURCE_LABEL}


def _item(kind: str, fields: dict, source: dict) -> dict:
    return {"kind": kind, "fields": fields, "source": source}


def _payload_failed(data: Any, warnings: list[str]) -> tuple[dict | None, bool]:
    payload = _parse_payload(data)
    denied = payload.get("accessDenied") is True
    if payload.get("ok") is False or denied:
        errors = str(payload.get("errors") or "")[:500]
        logger.warning("workshop payload failed: errors=%s", errors)
        warnings.append("非遗工坊数据源本次未返回该类数据，已跳过")
        return None, denied
    return payload, False


async def invoke(
    arguments: dict | None = None,
    *,
    invoke_fn: Callable,
    search_fn: Callable | None = None,
) -> dict:
    """执行工坊一站式查询。

    ``search_fn`` 只是为测试/调用点留同签名；**刻意不使用**。工坊是受控数据源，
    联网兜底会绕过租户闸门（2026-12-02 已有真机事故），必须在这里确定性挡死。
    """
    del search_fn
    args = arguments or {}
    try:
        limit = max(1, min(int(args.get("limit") or 10), 20))
    except (TypeError, ValueError):
        limit = 10
    filters = {"area": args.get("area"), "limit": limit}
    plan = build_plan(filters)
    # M1：清单与统计明细分桶。旧实现四步 rows 共用 _RESULT_CAP=30，而 list 排在最后，
    # limit=20 时前序 summary+pie+map 已把配额吃光 ⇒ 用户要清单却一条都拿不到。
    stat_results: list[dict] = []
    list_results: list[dict] = []
    stats: dict = {}
    sources: list[dict] = []
    warnings: list[str] = []
    denied = False
    upstream_error = ""

    # docs/126 §2：四步并发（对齐 heritage_query 的 4× 编排）。
    # 四步之间无数据依赖——清单/数量/分布/类别各自独立 GET。旧实现串行 await，
    # 实测 1.24s；并发后约 0.31s。gather 保持 plan 顺序，结果分桶与告警顺序
    # 与串行版一致；异常转成失败 outcome，不让一步抖动作废整轮。
    raw_outcomes = await asyncio.gather(
        *[invoke_fn(step["tool"], step["args"]) for step in plan],
        return_exceptions=True)

    # hub 侧确定性汇总（工坊市州分布）：必须原样透传给模型。
    # ★ 2026-12-10：hub 的 `_hint_workshop_map` 把「用 type1 而不是 type3、合计多少、
    # 按数量降序」都算好放在回包**顶层**，但这里原先只读 `payload["data"]` ⇒ 纠偏字段
    # 被静默丢弃，模型又回到「自己猜哪一档、自己加总、自己排序」的老路
    # （实测答案只列出 5 个市州，还把店铺数 532 与工坊数 338 混用）。
    aggregates: dict = {}

    for step, outcome in zip(plan, raw_outcomes):
        if isinstance(outcome, BaseException):
            logger.warning("workshop step raised: tool=%s err=%s",
                           step["tool"], str(outcome)[:500])
            warnings.append(f"{_PURPOSE_LABELS[step['purpose']]}调用失败，本次结果可能不完整")
            upstream_error = upstream_error or str(outcome)
            continue
        if getattr(outcome, "accessDenied", False):
            denied = True
        if not getattr(outcome, "ok", False):
            err = str(getattr(outcome, "error", "") or "")
            upstream_error = upstream_error or err
            logger.warning("workshop step failed: tool=%s err=%s",
                           step["tool"], err[:500])
            warnings.append(f"{_PURPOSE_LABELS[step['purpose']]}调用失败，本次结果可能不完整")
            continue
        payload, payload_denied = _payload_failed(getattr(outcome, "data", None), warnings)
        if payload_denied:
            denied = True
        if payload is None:
            continue
        src = _source()
        if src not in sources:
            sources.append(src)
        purpose = step["purpose"]
        stats[purpose] = payload.get("data")
        # hub 的确定性汇总只对「区域分布」这一步有意义，原样带出（见上方 aggregates 说明）
        if purpose == "areaDistribution":
            for key in ("workshopByCity", "workshopByLevel", "workshopTotal",
                        "countyLevelCities", "inheritorTotal", "notice"):
                if key in payload:
                    aggregates[key] = payload[key]
        scalars = _scalar_fields(payload)
        if scalars:
            stat_results.append(_item(purpose + "Summary", scalars, src))
        # M4：每个具名分组单独成 item（type1/type2/type3 不再互相覆盖）；
        # 返回值带分组 key 供模型区分「市州级 / 区县级」等口径。
        for group_key, rows in _upstream_groups(payload):
            kind = f"{purpose}/{group_key}" if group_key else purpose
            bucket = list_results if purpose == "list" else stat_results
            for row in rows[:limit]:
                bucket.append(_item(kind, row, src))

    warnings = list(dict.fromkeys(warnings))

    def _dedupe(items: list[dict]) -> list[dict]:
        seen: set[str] = set()
        out: list[dict] = []
        for row in items:
            sig = json.dumps(row, ensure_ascii=False, sort_keys=True)
            if sig not in seen:
                seen.add(sig)
                out.append(row)
        return out

    # 清单先按 limit 截断并优先占位；统计明细用剩余配额，确保两者都不被对方挤掉。
    list_results = _dedupe(list_results)[:limit]
    stat_results = _dedupe(stat_results)[:max(0, _RESULT_CAP - len(list_results))]
    results = stat_results + list_results

    query = {"area": _normalize_city(args.get("area")), "limit": limit}
    if denied:
        return {"ok": False, "tool": TOOL_NAME, "mode": "denied", "query": query,
                "results": [], "sources": sources, "warnings": warnings,
                "error": "非遗连接器接入受控，未执行查询；这类失败不能用联网结果替代"}
    if upstream_error and not results and not any(stats.values()):
        logger.warning("workshop all steps failed: %s", upstream_error[:500])
        return {"ok": False, "tool": TOOL_NAME, "mode": "error", "query": query,
                "results": [], "sources": sources, "warnings": warnings,
                "error": "非遗工坊数据源暂时不可用，请稍后重试"}
    if not results and not any(stats.values()):
        warnings.append("非遗数据源本次未返回工坊数据")
    out = {"ok": True, "tool": TOOL_NAME, "mode": "api", "query": query,
           "results": results, "sources": sources, "stats": stats,
           "warnings": warnings, "callCount": len(plan)}
    if aggregates:
        if aggregates.get("workshopByCity"):
            aggregates["truncatedNote"] = (
                f"results 里的区域分布明细按 limit={limit} 截断，**不完整**；"
                f"回答「工坊分布在哪些市州 / 按数量排序」请只用 aggregates.workshopByCity"
                f"（已按数量降序、覆盖全部市州）与 aggregates.workshopTotal，"
                f"不要从 results 的明细行里挑，也不要自己加总。"
            )
        out["aggregates"] = aggregates
    return out
