"""按用户意图收窄 MCP 工具注入（2026-11-27）。

背景：一次问答把 93 个工具定义全量塞给模型，仅工具 schema 就约 1.1～1.3 万词元；
非遗问答实际只需要 scfy，却同时带着企微 25 个、邮箱 6 个工具，输入词元被虚高放大。

口径（保守，避免误伤）：
  · 命中明确的连接器域（非遗 / 邮件 / 企微）⇒ 只保留该域 MCP 工具，业务内置工具全留；
  · 命中跨源汇总诉求（周报 / 总结 / 本周工作）⇒ 保持全量，交给既有多源聚合链处理；
  · 没有明确信号 ⇒ 保持全量，不改变既有行为。

本函数只作用于「交给模型选工具」的清单；预取（知识库 / 模糊实体 / 聚合）在它之前完成，
不受影响。

2026-12-06：scfy 目录由 69 扩到 84（新增传习设施 / 抢救性记录 / 影像明细 / 项目统计环形），
族映射与前缀表同步补齐 —— 详见 {@link _SCFY_FAMILY_PREFIXES} 上方的说明：
族映射漏了新领域，会让新接口在收窄时被静默丢弃，模型转而联网编数据。
"""
from __future__ import annotations

import re
from typing import Any

_MCP_PREFIX = "mcp__"

# 联网三工具（与 aios_ai.tools.web_search.WEB_TOOL_NAMES 同口径，这里写常量避免循环 import）。
# 2026-12-08 起**不再因非遗连接器不可用而撤掉**：用户明确要求「连接器不可用就改用网络搜索
# 检索公开信息并明确答复」。旧的 no-web 闸门（2026-12-02 防 dsj_admin 租户编数）已由
# 「提示词强制标注联网来源 + 无法核实部分明确说无法确认」取代，而不是靠不给工具。
# 常量保留是为了让 hint 口径与测试可追溯。
_WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch", "web_image_search"})

# 明确到连接器域的关键词。顺序无关，命中多个就都保留。
_RULES: dict[str, re.Pattern[str]] = {
    # 2026-12-07：工坊问题必须命中 scfy，否则 shop 族映射根本不会被调用；
    # 「文化生态保护区」同理（旧版只靠「非遗/文化遗产」兜不住）。
    "scfy": re.compile(
        r"非遗|scfy|文化遗产|四川省非遗|非遗工坊|工坊分布|工坊数量|工坊类别|工坊列表|"
        r"文化生态保护区|生态保护区|"
        # 2026-12-08（run_20261208150511_609711）：本表原先只放「非遗/工坊」这类**域**词，
        # 用户直接问具体非遗实体（如「传承人是照片」「彩灯相关的」「自贡灯会」）时不命中
        # ⇒ 111 个工具全量入模 ⇒ reasoner 在海量工具里自选 web_search ⇒ 多轮深度思考 + 超时。
        # 下面补的是**明确的非遗实体名词**（误命中概率低），命中后先收窄到 scfy 域，
        # 再按 _SCFY_FAMILIES 的族正则做二次收窄（传承人→inheritor、彩灯→project）。
        r"传承人|代表性传承人|传习所|传习基地|"
        r"彩灯|灯会|灯组|自贡灯|"
        r"抢救性记录|口述史|名录项目|国家级项目|省级项目", re.IGNORECASE),
    "qq_mail": re.compile(r"邮件|邮箱|收件箱|发信|写信|qq_mail", re.IGNORECASE),
    "wecom_cli": re.compile(r"企业微信|企微|通讯录|联系人|同事|打卡|wecom", re.IGNORECASE),
}

# 跨源汇总：语义上就是要用多个源，不能收窄。
_AGGREGATE = re.compile(r"总结|汇总|周报|汇报|本周|本月|近几天|最近.{0,6}工作", re.IGNORECASE)

# 非遗 69 个工具按业务族再收窄：问「项目数量」不该把店铺/旅游/舆情等 60+ 个 schema
# 一并塞进上下文。没有命中任何族时保持 scfy 全量，避免误伤边缘问题。
#
# 2026-12-06：目录扩到 84 个后补了 4 个新族（rescue / facility / stats / eco 的图片分页已归 eco）。
# 起因是一次真机回归：问「抢救性记录做了多少？民族和年龄结构？」时命中了 inheritor 族，
# 于是 rescue_* 五个工具被整族过滤掉，模型改用联网编出「首批 10 位」（真实值是省级 211 / 国家级 46），
# 还说「未提供完整民族分布」（rescue_object_data 实际有 58 条民族数据）。
# **族映射漏了新领域 = 新接口等于没接**，比不接更糟：模型会去联网编。
_SCFY_FAMILIES: dict[str, re.Pattern[str]] = {
    # 2026-12-08：补「彩灯/灯会/灯组」——自贡彩灯是非遗项目，用户常直接说「彩灯相关」
    # 而不带「非遗」二字；不加则 scfy 域内 84 个工具仍全量入模。
    "project": re.compile(r"项目|非遗项目|批次|类型|彩灯|灯会|灯组|自贡灯", re.IGNORECASE),
    "inheritor": re.compile(r"传承人|代表性传承人|传承", re.IGNORECASE),
    # 2026-12-07：「非遗工坊」的问题此前既不命中 shop 也不命中 facility，
    # 84 个 scfy 工具全量入模 ⇒ 模型挑错工具/漏维度；工坊店铺数据就在 shop_* 里。
    "shop": re.compile(r"工坊|非遗工坊|店铺|销售|商户|商品|消费", re.IGNORECASE),
    "eco": re.compile(r"经济|生态|产业|企业|道路|保护区", re.IGNORECASE),
    "travel": re.compile(r"旅游|线路|景区|游客", re.IGNORECASE),
    "image": re.compile(r"影像|图片|视频|平台播放|媒体", re.IGNORECASE),
    "heritage": re.compile(r"活动|节庆|展演", re.IGNORECASE),
    "opinion": re.compile(r"舆情|关键词|热度", re.IGNORECASE),
    "health": re.compile(r"健康|体质|中医药|基地", re.IGNORECASE),
    # 抢救性记录（/show/rescue）：数字化抢救高龄传承人，此前完全未覆盖。
    # 「抢救」「记录」都是用户会用的词；不加这条，问句会被 inheritor 族吸走而整族漏掉。
    "rescue": re.compile(r"抢救|抢救性记录|记录工作|口述史|数字化记录", re.IGNORECASE),
    # 传习设施（/show/learningFacilities）：传习所/传习基地/体验基地/非遗工坊等场地。
    "facility": re.compile(r"传习|传习设施|传习所|传习基地|体验基地|场馆|设施|工坊", re.IGNORECASE),
    # 项目统计环形（/nmch/projectStatistics）：工具短名前缀是 inheritor_type_circular /
    # nmch_project_type_circular，与 inheritor / project 族都不匹配，必须单列一族。
    "stats": re.compile(r"统计口径|名录项目|纳统|项目统计|环形", re.IGNORECASE),
}

# 族 → 工具短名前缀的**显式**映射。
#
# 为什么不能继续用「族名 == 短名前缀」这个隐式约定：2026-12-06 扩充后已经不成立 ——
#   · learning_facilities_* 属于「传习设施」族，但前缀是 learning_facilities_ 而非 facility_；
#   · inheritor_type_circular / nmch_project_type_circular_info_list 属于「项目统计」族，
#     前缀既不是 stats_，前者还会被 inheritor 族按前缀误吸走。
# 隐式约定一旦破裂，新接口就会在收窄时被静默丢弃 —— 表现是模型去联网编数据，
# 而不是报「工具不存在」，极难排查。故这里改成查表，不再依赖命名巧合。
_SCFY_FAMILY_PREFIXES: dict[str, tuple[str, ...]] = {
    "project": ("project_",),
    "inheritor": ("inheritor_",),
    "shop": ("shop_",),
    "eco": ("eco_",),
    "travel": ("travel_",),
    "image": ("image_",),
    "heritage": ("heritage_",),
    "opinion": ("opinion_",),
    "health": ("health_",),
    "rescue": ("rescue_",),
    "facility": ("learning_facilities_",),
    # 注意：inheritor_type_circular 必须归 stats 而不是 inheritor ——
    # 它查的是「统计口径下的项目清单」，与传承人统计无关。
    "stats": ("inheritor_type_circular", "nmch_project_type_circular"),
}


def _scfy_tool_families(text: str | None) -> set[str]:
    s = str(text or "")
    return {family for family, pattern in _SCFY_FAMILIES.items() if pattern.search(s)}


def _tool_in_families(short: str, families: set[str]) -> bool:
    """工具短名是否属于任一命中族。优先按显式前缀表匹配，兼容旧的「族名即前缀」约定。"""
    if not short:
        return False
    for family in families:
        prefixes = _SCFY_FAMILY_PREFIXES.get(family, (family + "_",))
        if any(short == p.rstrip("_") or short.startswith(p) for p in prefixes):
            return True
    return False


_BUILTIN_WORKSHOP_TOOL = "heritage_workshop_query"
_BUILTIN_ECO_TOOL = "heritage_eco_query"

# ★ 2026-12-11（用户真机：羌族保护区项目「首次查不到、再查就有」）——
# 这两个接口按县/市州编码实测恒返回 0 行、code=0 不报错；模型自行选中它们时
# 会把有数据的县答成「未取得」（五轮复现：黑水县反复缺失）。
# heritage_eco_query 在场时一律不交给模型（提示词软约束挡不住选错工具）。
_SCFY_ECO_SHADOWED_BY_BUILTIN = frozenset({
    "eco_road_data",        # 五县编码实测全 0 行
    "eco_road_distribute",  # 同源分布统计，同样恒空
})

# ★ 2026-12-11（用户真机：同一个问题两次结果不同）——
# 下面这五个底层工具是内置 {@link _BUILTIN_WORKSHOP_TOOL} 四步计划的**原料**
# （见 heritage_workshop_query.build_plan）。把它们一并暴露给模型，等于给模型留了
# 一条绕过 `aggregates` 确定性纠偏的旁路，实测后果是三个错叠加：
#   ① 口径错：`shop_pie_and_stores` 的 `stores` 是**店铺数**（成都 58），工坊口径只有 32
#      —— 真机第一次答「合计 104」用的就是 stores；
#   ② 档位错：`shop_map_chart` / `shop_area_map_chart` 一次回 type1/type2/type3 三档
#      语义不同的数据（工坊 338 / 经济带无数 / 传承人 502），模型自己挑一档必然挑错；
#   ③ 覆盖不全：catalog 里这些工具的 `cityName` 是 **required**，而描述又写「不传表示全省」
#      —— schema 自相矛盾，模型**无法一次查全省**，只能逐市州枚举，试几个就停
#      （真机第一次只覆盖 4 个市州，正确是 21 个）。
# 提示词早已写「优先调用内置工具」，但那是软约束，模型可以不听；这里改成硬闸：
# 内置工具在本轮工具表里时，这五个底层工具一律不交给模型。
# 只剔内置工具**确实覆盖**的这几个 —— shop_bar_chart / shop_sales_and_amount /
# shop_detail / shop_sales 等单店或平台维度内置工具没有对应步骤，必须留着，
# 否则会重演「族映射漏了新领域 = 新接口等于没接，模型转而联网编数据」。
_SCFY_SHOP_SHADOWED_BY_BUILTIN = frozenset({
    "shop_pie_and_stores",   # 内置 countAndCategory 步的原料
    "shop_map_chart",        # 内置 areaDistribution 步的原料（带 aggregates 纠偏）
    "shop_area_map_chart",   # 同源三档 type1/2/3，同样会被误用
    "shop_category_sum",     # 内置 categorySummary 步的原料
    "shop_table",            # 内置 list 步的原料
})


def _tool_name(tool: dict[str, Any] | None) -> str:
    fn = tool.get("function") if isinstance(tool, dict) else None
    return str(fn.get("name") or "") if isinstance(fn, dict) else ""


def mcp_connector_code(tool: dict[str, Any] | None) -> str | None:
    """从 OpenAI function 形状的工具里取连接器 code；非 MCP 工具返回 None。"""
    if not tool:
        return None
    fn = tool.get("function") if isinstance(tool, dict) else None
    name = str(fn.get("name") or "") if isinstance(fn, dict) else ""
    if not name.startswith(_MCP_PREFIX):
        return None
    parts = name.split("__", 2)
    return parts[1] if len(parts) > 2 and parts[1] else None


def mcp_tool_short_name(tool: dict[str, Any] | None) -> str:
    """取 mcp__server__tool 里的短工具名；非 MCP 返回空串。"""
    if not tool:
        return ""
    fn = tool.get("function") if isinstance(tool, dict) else None
    name = str(fn.get("name") or "") if isinstance(fn, dict) else ""
    parts = name.split("__", 2)
    return parts[2] if name.startswith(_MCP_PREFIX) and len(parts) > 2 else ""


def detect_mcp_intent(text: str | None) -> set[str]:
    s = str(text or "")
    if _AGGREGATE.search(s):
        return set()  # 空集 = 保持全量
    return {code for code, pattern in _RULES.items() if pattern.search(s)}


def filter_mcp_tools_by_intent(tools: list[dict[str, Any]] | None,
                               text: str | None,
                               *,
                               scfy_available: bool | None = None,
                               ) -> tuple[list[dict[str, Any]], str]:
    """返回 (过滤后的工具, 口径标记)。口径标记用于运行日志与 effective_params。

    ``scfy_available=False`` 表示本轮工具表里没有 scfy MCP 工具（未授权 / 未启用 /
    本次对话已关闭）。2026-12-08 起**保留联网三工具**：hallucination 的防线是提示词
    要求标注联网来源、区分公开资料与非遗库官方数据、无法核实的明确说无法确认，
    而不是撤掉工具后让用户拿到「什么都不能答」。hint 尾部标记 ``web-fallback``
    供运行日志/观测识别这一降级路径。
    ``None``（默认）保持旧行为，兼容所有未传该参数的调用点。
    """
    items = list(tools or [])
    wanted = detect_mcp_intent(text)
    if not wanted:
        return items, "ALL"
    families = _scfy_tool_families(text) if "scfy" in wanted else set()
    # 内置工坊聚合工具在场时，屏蔽它自己的原料工具（见 _SCFY_SHOP_SHADOWED_BY_BUILTIN）。
    # 只在问句确实命中 shop 族时才生效：问传承人/项目时 shop 工具本来就会被族收窄丢掉。
    shadow_shop = ("scfy" in wanted and "shop" in families
                   and any(_tool_name(t) == _BUILTIN_WORKSHOP_TOOL for t in items))
    shadow_eco = ("scfy" in wanted and "eco" in families
                  and any(_tool_name(t) == _BUILTIN_ECO_TOOL for t in items))
    kept: list[dict[str, Any]] = []
    for tool in items:
        code = mcp_connector_code(tool)
        if code is None:            # 内置业务工具始终保留
            kept.append(tool)
            continue
        if code not in wanted:
            continue
        if code == "scfy" and families:
            short = mcp_tool_short_name(tool)
            if not _tool_in_families(short, families):
                continue
            if shadow_shop and short in _SCFY_SHOP_SHADOWED_BY_BUILTIN:
                continue
            if shadow_eco and short in _SCFY_ECO_SHADOWED_BY_BUILTIN:
                continue
        kept.append(tool)
    hint = ",".join(sorted(wanted))
    if families:
        hint += "/scfy:" + "+".join(sorted(families))
    if shadow_shop:
        hint += "/workshop-builtin-only"
    if shadow_eco:
        hint += "/eco-builtin-only"
    if "scfy" in wanted and scfy_available is False:
        # 不再撤 web_*：让模型能按用户要求联网兜底；口径由系统提示词约束。
        hint += "/web-fallback"
    return kept, hint
