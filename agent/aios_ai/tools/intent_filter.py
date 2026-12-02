"""按用户意图收窄 MCP 工具注入（2026-11-27）。

背景：一次问答把 93 个工具定义全量塞给模型，仅工具 schema 就约 1.1～1.3 万词元；
非遗问答实际只需要 scfy，却同时带着企微 25 个、邮箱 6 个工具，输入词元被虚高放大。

口径（保守，避免误伤）：
  · 命中明确的连接器域（非遗 / 邮件 / 企微）⇒ 只保留该域 MCP 工具，业务内置工具全留；
  · 命中跨源汇总诉求（周报 / 总结 / 本周工作）⇒ 保持全量，交给既有多源聚合链处理；
  · 没有明确信号 ⇒ 保持全量，不改变既有行为。

本函数只作用于「交给模型选工具」的清单；预取（知识库 / 模糊实体 / 聚合）在它之前完成，
不受影响。
"""
from __future__ import annotations

import re
from typing import Any

_MCP_PREFIX = "mcp__"

# 联网三工具（与 aios_ai.tools.web_search.WEB_TOOL_NAMES 同口径，这里写常量避免循环 import）。
# RESTRICTED 连接器未开通时**必须**一并撤掉：否则模型会拿联网/记忆结果冒充非遗库数据，
# 绕过租户闸门（2026-12-02 真机：未授权租户 dsj_admin 用 web_search 编出「5 项」答案）。
_WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch", "web_image_search"})

# 明确到连接器域的关键词。顺序无关，命中多个就都保留。
_RULES: dict[str, re.Pattern[str]] = {
    "scfy": re.compile(r"非遗|scfy|文化遗产|四川省非遗", re.IGNORECASE),
    "qq_mail": re.compile(r"邮件|邮箱|收件箱|发信|写信|qq_mail", re.IGNORECASE),
    "wecom_cli": re.compile(r"企业微信|企微|通讯录|联系人|同事|打卡|wecom", re.IGNORECASE),
}

# 跨源汇总：语义上就是要用多个源，不能收窄。
_AGGREGATE = re.compile(r"总结|汇总|周报|汇报|本周|本月|近几天|最近.{0,6}工作", re.IGNORECASE)

# 非遗 69 个工具按业务族再收窄：问「项目数量」不该把店铺/旅游/舆情等 60+ 个 schema
# 一并塞进上下文。没有命中任何族时保持 scfy 全量，避免误伤边缘问题。
_SCFY_FAMILIES: dict[str, re.Pattern[str]] = {
    "project": re.compile(r"项目|非遗项目|批次|类型", re.IGNORECASE),
    "inheritor": re.compile(r"传承人|代表性传承人|传承", re.IGNORECASE),
    "shop": re.compile(r"店铺|销售|商户|商品|消费", re.IGNORECASE),
    "eco": re.compile(r"经济|生态|产业|企业|道路", re.IGNORECASE),
    "travel": re.compile(r"旅游|线路|景区|游客", re.IGNORECASE),
    "image": re.compile(r"影像|图片|视频|平台播放|媒体", re.IGNORECASE),
    "heritage": re.compile(r"活动|节庆|展演", re.IGNORECASE),
    "opinion": re.compile(r"舆情|关键词|热度", re.IGNORECASE),
    "health": re.compile(r"健康|体质", re.IGNORECASE),
}


def _scfy_tool_families(text: str | None) -> set[str]:
    s = str(text or "")
    return {family for family, pattern in _SCFY_FAMILIES.items() if pattern.search(s)}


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
    本次对话已关闭）。此时非遗问句同时撤掉联网三工具，杜绝「非遗库查不到就上网编」。
    ``None``（默认）保持旧行为，兼容所有未传该参数的调用点。
    """
    items = list(tools or [])
    wanted = detect_mcp_intent(text)
    if not wanted:
        return items, "ALL"
    families = _scfy_tool_families(text) if "scfy" in wanted else set()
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
            if not any(short == f or short.startswith(f + "_") for f in families):
                continue
        kept.append(tool)
    if "scfy" in wanted and scfy_available is False:
        kept = [t for t in kept if _tool_name(t) not in _WEB_TOOL_NAMES]
    hint = ",".join(sorted(wanted))
    if families:
        hint += "/scfy:" + "+".join(sorted(families))
    if "scfy" in wanted and scfy_available is False:
        hint += "/no-web"
    return kept, hint
