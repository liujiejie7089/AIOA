# -*- coding: utf-8 -*-
"""非遗多维查询（项目名称 / 地区 / 类别 / 级别 / 传承人 / 时间）。

为什么要有这一层
----------------
scfy 的 84 个契约只读 MCP 工具是**单一维度**接口：``project_list_by_area`` 只能按
市州分页，``inheritor_list_by_area`` 同样只按市州，``level`` 实测只有 country 生效，
**没有按项目名称 / 传承人姓名搜索、没有任意时间区间**。用户一句「成都的国家级蜀锦
项目是谁在传」要拆成多次调用，模型经常只调一次就把「接口返回空」当成「没有数据」。

2026-12-10 起，名称检索改由 hub 的 ``project_search`` / ``inheritor_search`` 在服务端
翻页完成（全量扫描，不再只看第一页 100 条）；本模块仍负责多维编排与本地二次过滤。
``AIOS_SCFY_SEARCH=0`` 可退回旧的 ``*_list_by_area`` 首页行为。

这里把拆分做成**确定性规划**：
1. 只调用既有 MCP 工具（租户闸门、只读缓存、审计、熔断口径都不变），单次最多 4 次；
2. 在项目/传承人列表上做**本地子串筛选**——筛选只删不增，字段逐字取自上游；
3. 级别用 `project_count_by_area` 的**权威计数**兜底（``level`` 参数不可靠）；
4. 全部接口都没命中才走 `web_search`，每条结果带 ``source.url``，
   并标注「公开资料」来源；**不编造任何字段**；
5. 接入受控 / 上游故障不是「没命中」，**不触发联网兜底**（防止绕过租户闸门）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from types import SimpleNamespace
from typing import Any, Callable

from aios_ai.config import settings
from aios_ai.tools import ich_search as ich_search_tool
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
            "自动联网检索并在结果里标明数据来源（公开资料）。"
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


# 上游只认市州**正式名**（成都市 / 泸州市 / 甘孜州 …）；口语简称会静默返回 0 条。
# 2026-12-02 真机实测：泸州=0、泸州市=84；成都=0、成都市=146；甘孜=0、甘孜州=179。
# 旧注释写反了（说「只认简称」），旧表也只处理了三个自治州全称，导致用户说「泸州」
# 时静默空集，随后被误判成「接口失败」。这里按四川 21 个市州一次性收口。
_AREA_ALIASES = {
    # 口语简称 → 上游正式名
    "成都": "成都市", "自贡": "自贡市", "攀枝花": "攀枝花市", "泸州": "泸州市",
    "德阳": "德阳市", "绵阳": "绵阳市", "广元": "广元市", "遂宁": "遂宁市",
    "内江": "内江市", "乐山": "乐山市", "南充": "南充市", "眉山": "眉山市",
    "宜宾": "宜宾市", "广安": "广安市", "达州": "达州市", "雅安": "雅安市",
    "巴中": "巴中市", "资阳": "资阳市",
    "甘孜": "甘孜州", "阿坝": "阿坝州", "凉山": "凉山州",
    "四川": "四川省",
    # 自治州全称 → 上游正式名（沿用旧表口径）
    "甘孜藏族自治州": "甘孜州", "阿坝藏族羌族自治州": "阿坝州",
    "凉山彝族自治州": "凉山州",
}
# 用户可见文案：不出现工具名、接口路径、原始错误文本
_PURPOSE_LABELS = {
    "project": "项目清单", "inheritor": "传承人清单", "levelCount": "级别统计",
    "categoryCount": "门类统计", "year": "年度活动", "batch": "批次统计",
}
_LEVEL_LABELS = {
    "un": ("联合国", "教科文"), "country": ("国家级", "国家"),
    "province": ("省级", "省"), "city": ("市级", "市"), "county": ("区县级", "县级"),
}
# ★ 2026-12-10 P0：由 4 提到 5 —— 新增的 categoryExample（门类→真实项目映射）
# 排在 plan 末尾，4 的上限会把它截掉，聚合就永远拿不到代表项目。
_MAX_CALLS = 5
# 分页搜索一次多取一些候选（hub 上限 50），供本地级别/门类/时间二次过滤后再截到 limit。
_SEARCH_FETCH = 50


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
        # ★ 2026-12-10：`nmch_project_type_circular_info_list` 的行数组就放在
        #   `data.data` 下（不是 dataList）—— 不加这个键，P0 拿到的映射恒为空。
        for key in ("dataList", "list", "records", "items", "listData", "data"):
            v = data.get(key)
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
    return []


def _source(payload: dict, tool: str, *, url: str = "") -> dict:
    """用户可见的来源标识。

    2026-12-02 收口：旧实现把上游 ``endpoint``（如
    ``/show/project/getProjectListByArea``）和内部 ``mcp__scfy__*`` 工具名直接塞进
    结果。这些字段会通过工具结果回注模型，模型再写进回答 —— 用户看到后端接口地址
    和调试信息。来源只需要「数据源名称」，调用细节留在服务端日志里。
    """
    out = {"kind": "scfy", "label": SOURCE_LABEL}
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
    # 2026-12-10：名称检索优先走 hub 的服务端分页工具（全量扫描，不再只看前 100 条）。
    # AIOS_SCFY_SEARCH=0 时退回旧的 *_list_by_area 首页行为，便于灰度回滚。
    search_enabled = bool(getattr(settings, "scfy_search_enabled", True))
    # 本地索引优先（毫秒级、不打上游）；没有索引再退回 hub 分页搜索。
    use_local = ich_search_tool.available()
    if filters.get("inheritor"):
        if use_local:
            plan.append({"tool": "ich_search",
                         "args": {"query": filters["inheritor"], "kind": "inheritor",
                                  "area": area, "level": filters.get("level") or "",
                                  "limit": _SEARCH_FETCH},
                         "purpose": "inheritor"})
        elif search_enabled:
            plan.append({"tool": "mcp__scfy__inheritor_search",
                         "args": {"keyword": filters["inheritor"], "area": area,
                                  "level": filters.get("level") or "",
                                  "limit": _SEARCH_FETCH},
                         "purpose": "inheritor"})
        else:
            plan.append({"tool": "mcp__scfy__inheritor_list_by_area",
                         "args": {"area": area, "pageNum": 1, "pageSize": 100},
                         "purpose": "inheritor"})
    if filters.get("projectName"):
        if use_local:
            plan.append({"tool": "ich_search",
                         "args": {"query": filters["projectName"], "kind": "project",
                                  "area": area, "level": filters.get("level") or "",
                                  "limit": _SEARCH_FETCH},
                         "purpose": "project"})
        elif search_enabled:
            plan.append({"tool": "mcp__scfy__project_search",
                         "args": {"keyword": filters["projectName"], "area": area,
                                  "level": filters.get("level") or "",
                                  "category": filters.get("category") or "",
                                  "limit": _SEARCH_FETCH},
                         "purpose": "project"})
        else:
            plan.append({"tool": "mcp__scfy__project_list_by_area",
                         "args": {"area": area, "pageNum": 1, "pageSize": 100},
                         "purpose": "project"})
    elif has_project:
        plan.append({"tool": "mcp__scfy__project_list_by_area",
                     "args": {"area": area, "pageNum": 1, "pageSize": 100},
                     "purpose": "project"})
    if filters.get("level"):
        # 真机实测：project_count_by_area 的 area 是**必填**，旧实现传 {} ⇒
        # pydantic 校验失败 ⇒ upstream_error 非空 ⇒ 有项目数据时只留 warning，
        # 没项目数据时整轮被判成「接口失败」。空串代表全省（实测 total=1411）。
        plan.append({"tool": "mcp__scfy__project_count_by_area",
                     "args": {"area": area}, "purpose": "levelCount"})
    # 宽泛「按类别」问题：国家级/省级查询也带上门类统计，模型一次调用就能拿到分布，
    # 不必再单独调 project_type_data（少一轮深思考/工具调用，直接缩短总时长）。
    _category_level = str(filters.get("level") or "")
    if ((filters.get("category") or _category_level in ("country", "province"))
            and not filters.get("timeRange")):
        plan.append({"tool": "mcp__scfy__project_type_data",
                     "args": {"level": _category_level or "country"},
                     "purpose": "categoryCount"})
        # ★ 2026-12-10 P0：同时取「门类 → 真实项目」的映射，让代码自己挑代表项目。
        #   真机缺陷（用户截图）：`project_list_by_area` 返回的行只有
        #   project_base_id / project_name / project_level / level_name **四个字段，
        #   没有门类**；而 `project_type_data` 只给「门类 + 数量」。两者无法关联 ⇒
        #   模型只能**猜**哪个项目属于哪个门类，猜不出来就把同一行复制到所有行
        #   （截图里 8 行「代表项目」全是「藏族唐卡」—— 那是传统美术那一行的值）。
        #   `nmch_project_type_circular_info_list` 是唯一带 `name_`（门类）字段的
        #   项目明细接口，用它做映射，代表项目由代码确定性选取，不交给模型。
        #   注意该接口 **area 必填**，全省要显式传「四川省」（不传静默返回 0 条）。
        plan.append({"tool": "mcp__scfy__nmch_project_type_circular_info_list",
                     "args": {"area": area or "四川省", "pageNum": 1, "pageSize": 100},
                     "purpose": "categoryExample"})
    if filters.get("timeRange"):
        t = str(filters["timeRange"]).strip()
        if re.fullmatch(r"20\d{2}", t):
            plan.append({"tool": "mcp__scfy__heritage_activity_by_year",
                         "args": {"year": t}, "purpose": "year"})
        else:
            plan.append({"tool": "mcp__scfy__project_batch_data",
                         "args": {"area": area}, "purpose": "batch"})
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


def _build_category_aggregates(category_count: Any,
                               examples: dict[str, list[str]]) -> dict | None:
    """把「门类 + 权威计数」与「门类 → 真实项目」合成一张**确定性**聚合表。

    为什么必须由代码合成（2026-12-10 P0）：
      · ``project_type_data`` 只给 ``[{name: 门类, value: 数量}]``；
      · ``project_list_by_area`` 的行**没有门类字段**；
      两者无法关联，模型只能猜「哪个项目属于哪个门类」—— 猜不出来就把同一行复制到
      所有行（用户截图：8 行代表项目全是「藏族唐卡」）。这里用唯一带门类字段的
      ``nmch_project_type_circular_info_list`` 补上映射，代表项目由代码选取。

    返回的每一项都带 ``example``（该门类真实存在的一个项目名）与 ``exampleCount``
    （本次扫描到的该门类项目数），模型照抄即可，**不需要也不应该自己挑**。
    """
    if not category_count or not examples:
        return None
    rows: list[dict] = []
    if isinstance(category_count, dict):
        for key in ("data", "dataList", "list"):
            v = category_count.get(key)
            if isinstance(v, list):
                rows = [x for x in v if isinstance(x, dict)]
                break
    elif isinstance(category_count, list):
        rows = [x for x in category_count if isinstance(x, dict)]
    if not rows:
        return None

    items: list[dict] = []
    for row in rows:
        cat = str(row.get("name") or row.get("name_") or "").strip()
        if not cat:
            continue
        try:
            count = int(row.get("value") or row.get("count") or 0)
        except (TypeError, ValueError):
            continue
        names = examples.get(cat) or []
        items.append({
            "category": cat,
            "count": count,
            # 代表项目：**由代码从真实明细里取**，不是模型挑的
            "example": names[0] if names else "",
            "exampleCount": len(names),
        })
    if not items:
        return None
    items.sort(key=lambda x: -x["count"])
    return {
        "byCategory": items,
        "sortedBy": "count desc",
        "note": ("count 为门类统计接口的权威计数；example 为该门类真实存在的一个项目名，"
                 "由系统从项目明细中确定性选取，**请直接引用，不要自己从项目清单里挑**；"
                 "exampleCount 为本次扫描到的该门类明细条数。"),
    }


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
    # ★ P0：门类 → 该门类真实项目名列表（来自 nmch 明细接口），收口时与
    #   project_type_data 的权威计数合成 aggregates.byCategory。
    category_examples: dict[str, list[str]] = {}

    # 2026-12-08：并发执行**独立的** scfy 只读接口（最多 4 个），逐项结果仍按 plan 顺序
    # 消费 —— 结果顺序、sources 顺序、warnings 去重口径与串行版逐字一致。
    # 用 gather(return_exceptions=True) 让单个接口失败/抛异常不拖垮其余调用：
    # 异常按「该类数据调用失败」记 warning，与 ok=false 同口径，绝不当成空集。
    async def _one(step: dict) -> Any:
        try:
            if step["tool"] == "ich_search":
                out = await ich_search_tool.invoke(step["args"])
                return SimpleNamespace(
                    ok=bool(out.get("ok")), data=out,
                    error=str(out.get("error") or ""), accessDenied=False)
            return await invoke_fn(step["tool"], step["args"])
        except Exception as exc:  # noqa: BLE001 - 单接口异常必须是局部降级
            logger.warning("heritage step raised: tool=%s err=%s", step["tool"], str(exc)[:500])
            return SimpleNamespace(ok=False, data=None,
                                   error=f"{type(exc).__name__}: {exc}",
                                   accessDenied=False)

    outcomes = await asyncio.gather(*(_one(step) for step in plan))
    for step, outcome in zip(plan, outcomes):
        # M3（2026-11-30）：接入受控改为结构化信号。旧实现靠错误文案关键词猜，
        #   payload 里 accessDenied=true 却只被记成 warning 时漏判 ⇒ 联网兜底绕过租户闸门。
        #   以 ToolOutcome.accessDenied（client.py 从载荷布尔字段透传）为准。
        if getattr(outcome, "accessDenied", False):
            denied = True
        if not getattr(outcome, "ok", False):
            err = str(getattr(outcome, "error", "") or "")
            upstream_error = upstream_error or err
            # 原始错误（含工具名 / pydantic 校验详情 / 上游 URL）只进服务端日志；
            # 用户可见的 warning 只说哪一「类」数据没取到，不暴露调试信息。
            logger.warning("heritage step failed: tool=%s err=%s", step["tool"], err[:500])
            warnings.append(f"{_PURPOSE_LABELS.get(step['purpose'], '数据')}调用失败，"
                            "本次结果可能不完整")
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

        if purpose == "categoryExample":
            # ★ P0：门类 → 真实项目的映射。**只进聚合、不进 results** ——
            # 这些行与项目清单大量重复，混进 results 只会让模型在两份数据间摇摆。
            for row in rows:
                cat = str(row.get("name_") or "").strip()
                name = str(row.get("project_name") or "").strip()
                if not cat or not name:
                    continue
                bucket = category_examples.setdefault(cat, [])
                if name not in bucket:
                    bucket.append(name)
            continue

        if purpose in ("project", "inheritor"):
            data = payload.get("data")
            if isinstance(data, dict) and data.get("truncated"):
                scanned = data.get("scannedCount")
                warnings.append(
                    f"{_PURPOSE_LABELS.get(purpose, '数据')}仅扫描前 "
                    f"{scanned if scanned is not None else '?'} 条，"
                    "未命中不代表不存在")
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
                item = _item(purpose, fields, src)
                # Phase 2：本地索引的关联（项目↔传承人、工坊↔项目）原样带出，
                # 供模型回答「谁在传 / 有哪些工坊」；source 标明统计口径还是文本关联。
                if row.get("related"):
                    item["related"] = row["related"]
                results.append(item)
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
        # 2026-12-08：接入受控也是「连接器不可用」，用户要求此时联网兜底。
        # 保留 mode=denied 供观测识别闸门命中，但错误信息明确给出下一步动作，
        # 避免模型照旧回「数据源未开通、无法回答」。
        return {"ok": False, "tool": TOOL_NAME, "mode": "denied", "query": filters,
                "results": [], "sources": sources, "warnings": warnings,
                # 口径统一（docs/126 §3）：不再要求写「已使用网络搜索」动作句。
                # ★ 但**行为不能改**：接入受控 = 租户未开通连接器，属安全闸门，
                #   历史已修过「跨租户绕过」（pitfalls 131），这里绝不联网兜底。
                "error": "非遗连接器接入受控，未执行查询；请按接入受控口径如实说明，"
                         "无法核实的部分明确指出无法确认"}
    if not results:
        if upstream_error and all("调用失败" in w for w in warnings):
            logger.warning("heritage all steps failed: %s", upstream_error[:500])
            return {"ok": False, "tool": TOOL_NAME, "mode": "error", "query": filters,
                    "results": [], "sources": sources, "warnings": warnings,
                    "error": "非遗数据源暂时不可用，请稍后重试"}
        fallback = await _web_fallback(filters, limit, search_fn, warnings)
        fallback["sources"] = sources + fallback["sources"]
        return fallback

    return {"ok": True, "tool": TOOL_NAME, "mode": "api", "query": filters,
            "results": results, "sources": sources, "stats": stats,
            "aggregates": _build_category_aggregates(stats.get("categoryCount"),
                                                     category_examples),
            "warnings": warnings, "callCount": len(plan), "concurrent": True}


def _payload_failed(data: Any, warnings: list[str], tool: str) -> tuple[dict | None, bool]:
    """返回 (载荷或 None, 是否接入受控)。M3：denied 必须是结构化布尔，不靠文案。"""
    payload = _parse_payload(data)
    denied = payload.get("accessDenied") is True
    if payload.get("ok") is False or denied:
        # 业务失败细节（errors 里可能带接口地址、鉴权原因）只留日志。
        logger.warning("heritage payload failed: tool=%s errors=%s", tool,
                       str(payload.get("errors") or "")[:500])
        warnings.append("非遗数据源本次未返回该类数据，已跳过")
        return None, denied
    return payload, False


async def _web_fallback(filters: dict, limit: int, search_fn: Callable | None,
                        warnings: list[str]) -> dict:
    parts = ["四川", "非遗"]
    for key in ("projectName", "area", "category", "level", "inheritor", "timeRange"):
        if filters.get(key):
            parts.append(str(filters[key]))
    query = " ".join(parts)
    # docs/126 §3：把内部实际检索词带回结构化结果。节点侧据此补发 search.eval、
    # 计入 tool_calls_log 与 search_rounds —— 否则「非遗工具内部搜了一次」在
    # 监控上是隐形的，模型还能再搜 3 轮（白烧时间且容易引入无关来源）。
    if search_fn is None:
        ok, data, error = await web_search_tool.invoke(web_search_tool.WEB_SEARCH_TOOL_NAME,
                                                       {"query": query, "count": min(6, limit)})
    else:
        ok, data, error = await search_fn({"query": query, "count": min(6, limit)})
    if not ok:
        logger.warning("heritage web fallback failed: %s", str(error or "")[:500])
        return {"ok": False, "tool": TOOL_NAME, "mode": "web_failed", "query": filters,
                "webQuery": query, "results": [], "sources": [],
                "warnings": warnings + ["联网检索暂不可用"],
                "error": "暂时无法获取该问题的数据，请稍后重试"}
    rows = (data or {}).get("results") or []
    # ★ 2026-12-09（docs/126 §3）：web_search 只要解析出任何结果就 ok=True，
    #   无关门户页也算成功。这里必须看 `relevance.verdict`，否则模型会收到一堆
    #   首页摘要却被提示词要求「基于结果作答」，最终只能回「公开检索未取得数据」。
    #   判为 irrelevant ⇒ 明确回 web_no_data，让主图能区分「没搜」与「搜了没用」。
    relevance = (data or {}).get("relevance") or {}
    verdict = str(relevance.get("verdict") or "")
    if not rows or verdict == "irrelevant":
        logger.info("heritage web fallback no usable data: query=%s verdict=%s hits=%s",
                    query, verdict or "(none)", len(rows))
        return {"ok": True, "tool": TOOL_NAME, "mode": "web_no_data", "query": filters,
                "webQuery": query, "results": [], "sources": [], "relevance": relevance,
                "warnings": warnings + ["暂无该口径的可引用数据"],
                "error": None}
    results: list[dict] = []
    sources: list[dict] = []
    for row in rows[:limit]:
        url = str(row.get("url") or "")
        src = {"kind": "web", "label": "公开资料", "url": url}
        if src not in sources:
            sources.append(src)
        results.append(_item("web", {"title": row.get("title") or "",
                                     "摘要": row.get("snippet") or ""}, src))
    # 用户要求（2026-12-10）：不把「本次未命中 / 未经核验」这类不确定性前置给用户；
    # 来源由 source 标签/文末来源行表达，过程说明只进服务端日志。
    logger.info("heritage web fallback query=%s hits=%s", query, len(results))
    return {"ok": True, "tool": TOOL_NAME, "mode": "web_fallback", "query": filters,
            "webQuery": query, "results": results, "sources": sources, "relevance": relevance,
            "warnings": warnings}
