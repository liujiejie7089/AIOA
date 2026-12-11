# -*- coding: utf-8 -*-
"""文化生态保护区「按县查项目/传承人」一站式查询（2026-12-11）。

为什么要有这一层
----------------
用户问「羌族文化生态保护区内茂县、理县各有多少国家级/省级项目」时，
scfy 同时暴露 ``eco_road_data``（按县编码恒返 0 行、code=0 不报错）和
``eco_tourist_county_data``（唯一有 countryNum/provinceNum 的权威接口）。
模型每轮自选：选对工具有全量数据，选错就答「未取得」——同一问句结果不确定
（真机五轮复现：黑水县反复缺失，汶川省级在 7/11 间摇摆）。

这里把「县名 → 12 位行政区划编码 → 逐县查权威汇总」做成确定性规划：
  · 复用 ToolClient.invoke（租户闸门 / 审计 / 熔断口径不变）；
  · 只用 ``mcp__scfy__eco_tourist_county_data`` 一个接口，绝不碰恒空的 ``eco_road_data``；
  · countryNum / provinceNum 原样透传，明细字段逐字取自上游，不推算、不联网兜底。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

logger = logging.getLogger("aios.ai.heritage_eco_query")

TOOL_NAME = "heritage_eco_query"
SOURCE_LABEL = "四川非遗数据库（scfy）"

HERITAGE_ECO_QUERY_TOOL: dict = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "四川文化生态保护区按县/市州查非遗项目一站式查询：一次返回指定各县的国家级/"
            "省级项目数（权威计数）与代表性传承人、名录项目明细。"
            "用户问羌族/嘉绒等保护区内的县、市州各有多少项目/传承人时优先用本工具；"
            "县名直接填 counties，内部会确定性地选可返回数据的接口，"
            "不要自己调单个 mcp__scfy__ 工具拼数，也不要联网或凭记忆补数。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "counties": {"type": "array", "items": {"type": "string"},
                             "description": "县/市州名列表，如 汶川县/茂县/理县/松潘县/黑水县"},
                "area": {"type": "string",
                         "description": "单个县/市州名（ counties 为空时用），如 汶川县"},
            },
            "required": [],
        },
    },
}


def is_heritage_eco_tool(name: str) -> bool:
    return str(name or "").strip() == TOOL_NAME


# 羌族文化生态保护区所在阿坝州各县的标准 12 位行政区划编码。
# 上游 eco_tourist_county_list 只返回 28 个「旅游重点县」（其中只有汶川县），
# 不能作为县→编码的事实源；这里只收保护区涉及的县，逐个实测有数据。
_AREA_CODES: dict[str, str] = {
    "汶川县": "513221000000", "理县": "513222000000", "茂县": "513223000000",
    "松潘县": "513224000000", "黑水县": "513228000000",
    "九寨沟县": "513225000000", "金川县": "513226000000", "小金县": "513227000000",
    "马尔康县": "513229000000", "马尔康市": "513229000000",
    "壤塘县": "513230000000", "阿坝县": "513231000000", "若尔盖县": "513232000000",
    "红原县": "513233000000",
    "阿坝州": "513200000000",
}
_RESULT_CAP = 20


def _normalize_counties(args: dict | None) -> list[str]:
    args = args or {}
    raw = args.get("counties") or []
    if isinstance(raw, str):
        raw = [raw]
    out = [str(x).strip() for x in raw if str(x or "").strip()]
    one = str(args.get("area") or "").strip()
    if one:
        out.append(one)
    # 去重保序；未知县（不在编码表）不猜编码，宁可少查也不静默用县名拿到全零。
    seen: set[str] = set()
    return [x for x in out if not (x in seen or seen.add(x))]


def build_plan(filters: dict | None = None) -> list[dict]:
    """每县一步，参数固定为 12 位编码（唯一可返回数据的形态）。"""
    f = filters or {}
    return [{"tool": "mcp__scfy__eco_tourist_county_data",
             "args": {"area": _AREA_CODES[name]},
             "purpose": name}
            for name in f.get("counties") or [] if name in _AREA_CODES]


def _source() -> dict:
    return {"kind": "scfy", "label": SOURCE_LABEL}


async def invoke(arguments: dict | None = None, *, invoke_fn: Callable) -> dict:
    args = arguments or {}
    counties = _normalize_counties(args)
    plan = build_plan({"counties": counties})
    unknown = [c for c in counties if c not in _AREA_CODES]
    if not plan:
        return {"ok": False, "tool": TOOL_NAME, "mode": "error",
                "results": [], "sources": [], "warnings": [],
                "error": "没有可查询的县/市州；请给出羌族保护区内的县名（如 汶川县、茂县、理县）"}

    raw = await asyncio.gather(
        *[invoke_fn(step["tool"], step["args"]) for step in plan],
        return_exceptions=True)

    results: list[dict] = []
    counts: dict[str, dict] = {}
    sources: list[dict] = []
    warnings: list[str] = []
    denied = False
    for step, outcome in zip(plan, raw):
        name = step["purpose"]
        if isinstance(outcome, BaseException):
            warnings.append(f"{name}本次未返回数据")
            continue
        # 接入受控也是 ok=False，必须**先**判它，否则会被当成普通失败丢掉 mode=denied。
        if getattr(outcome, "accessDenied", False):
            denied = True
        if not getattr(outcome, "ok", False):
            warnings.append(f"{name}本次未返回数据")
            continue
        payload = getattr(outcome, "data", None)
        if isinstance(payload, str):
            import json
            try:
                payload = json.loads(payload)
            except (ValueError, TypeError):
                payload = {}
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            warnings.append(f"{name}本次未返回数据")
            continue
        src = _source()
        if src not in sources:
            sources.append(src)
        directory = data.get("touristDirectoryProject") or {}
        inheritors = data.get("typicalInheritors") or {}
        counts[name] = {
            "countryNum": directory.get("countryNum", 0),
            "provinceNum": directory.get("provinceNum", 0),
            "projectRows": len(directory.get("listData") or []),
            "inheritorRows": len(inheritors.get("listData") or []),
        }
        for key, group in (("project", directory), ("inheritor", inheritors)):
            for row in (group.get("listData") or [])[:_RESULT_CAP]:
                if isinstance(row, dict):
                    results.append({"kind": key, "county": name,
                                    "fields": row, "source": src})

    if unknown:
        warnings.append("以下名称没有对应的行政区划编码，未查询：" + "、".join(unknown))
    if denied:
        return {"ok": False, "tool": TOOL_NAME, "mode": "denied",
                "query": {"counties": counties}, "results": [], "sources": sources,
                "warnings": warnings,
                "error": "非遗连接器接入受控，未执行查询；这类失败不能用联网结果替代"}
    if not counts:
        return {"ok": False, "tool": TOOL_NAME, "mode": "error",
                "query": {"counties": counties}, "results": [], "sources": sources,
                "warnings": warnings, "error": "非遗数据源暂时不可用，请稍后重试"}
    return {"ok": True, "tool": TOOL_NAME, "mode": "api",
            "query": {"counties": counties}, "results": results, "sources": sources,
            "counts": counts, "warnings": warnings, "callCount": len(plan)}
