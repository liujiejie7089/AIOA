"""用户可见正文的「内部术语」确定性清洗（2026-12-03）。

背景：用户截图反馈回答里出现 `mcp__scfy__project_type_data`、`level="country"`、
`kb_table_query`、「所有数值均为接口直接返回」等。这些不是工具结果里的字段
（`client._sanitize_mcp_payload` 已挡），而是**模型主动复述工具 schema 里的工具名、
参数名和过程话术** —— 提示词软约束挡不住，必须在回答出口做确定性清洗。

设计原则（保守，别误伤业务内容）：
  1. 只删「内部术语」：工具名（mcp__*__* / heritage_query / kb_table_query）、
     内部参数字面量（level="country" 这类 key="code"）、过程说明句。
  2. 业务数字、项目名称、传承人、来源中文名（「四川非遗数据库」）一律保留。
  3. 句子级：含内部工具名的「过程说明句」整句删（如「调用…接口…获取权威统计」）；
     若句子同时含业务数据，则只做词级删除、保留数字。
"""
from __future__ import annotations

import re

# 内部工具名：MCP 双下划线命名 + 内置编排工具名
_TOOL_NAME_RE = re.compile(
    r"(?:mcp__[A-Za-z0-9]+__[A-Za-z0-9_]+|heritage_query|kb_table_query|"
    r"web_image_search|project_count_by_area|project_batch_data|inheritor_count_by_area)"
)

# 内部参数字面量：level="country" / area='成都市' / `batch="1"` 等
_PARAM_LITERAL_RE = re.compile(
    r"(?:[`'\"]?)(?P<key>level|area|batch|code|source|tool|type)\s*=\s*"
    r"(?P<q>['\"])(?P<val>[^'\"]{1,40})(?P=q)(?:[`'\"]?)"
)

# 整句删除的「过程说明」模式（句首/独立分句）
_PROC_SENTENCE_RE = re.compile(
    r"[^。；\n]*"
    r"(?:调用|使用|通过|依据).{0,40}?(?:接口|工具|数据源|mcp__|kb_|heritage_query)"
    r"[^。；\n]*[。；]?"
    r"|[^。；\n]*(?:接口直接返回|数据皆为接口|均为接口返回|未作任何估算|未作任何推演)"
    r"[^。；\n]*[。；]?"
    r"|[^。；\n]*(?:可立即分页调取|尝试匹配知识库|调取|调接口)"
    r"[^。；\n]*[。；]?"
)

def _has_internal_term(seg: str) -> bool:
    return bool(_TOOL_NAME_RE.search(seg) or _PARAM_LITERAL_RE.search(seg))


def _word_level_clean(text: str) -> str:
    """词级删除：去括号工具名、裸工具名、参数字面量，保留其余文字和数字。"""
    # 先删整括号（含工具名或参数字面量）
    def _paren(m: re.Match) -> str:
        inner = m.group(0)
        if _TOOL_NAME_RE.search(inner) or _PARAM_LITERAL_RE.search(inner):
            return ""
        return inner
    out = re.sub(r"[（(][^()（）]{0,80}[)）]", _paren, text)
    # 参数字面量（可能在反引号里）
    out = _PARAM_LITERAL_RE.sub("", out)
    # 裸工具名
    out = _TOOL_NAME_RE.sub("", out)
    # 「数据源」「权威统计」等过程修饰词（用户明确禁止展示接口/数据来源口径类词汇）
    out = re.sub(r"数据源(?:的)?", "", out)
    out = re.sub(r"权威(?:统计|数据)?", "", out)
    out = re.sub(r"的{2,}", "的", out)
    # 清理删除后产生的多余空格/标点组合
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"[，,]\s*[，,]+", "，", out)
    out = re.sub(r"（\s*）|\(\s*\)", "", out)
    return out


def strip_internal_jargon(text: str) -> str:
    """删除用户不可见的内部术语，保留业务内容。"""
    if not text:
        return text
    if not (_TOOL_NAME_RE.search(text) or _PARAM_LITERAL_RE.search(text)
            or "接口直接返回" in text or "数据皆为接口" in text):
        return text

    # 按换行/句号/分句切成段；含内部工具名的过程句整段删，其余词级清洗
    parts = re.split(r"(?<=[。；\n])", text)
    kept = []
    for part in parts:
        seg = part.strip()
        if not seg:
            continue
        # 过程说明句：含「调用/使用/通过 + 接口/工具」或「接口直接返回」等，整段删
        if _PROC_SENTENCE_RE.search(seg) and _has_internal_term(seg):
            continue
        if "接口直接返回" in seg or "数据皆为接口" in seg or "均为接口返回" in seg:
            continue
        cleaned = _word_level_clean(part)
        if cleaned.strip():
            kept.append(cleaned)
    out = "".join(kept)
    # 兜底再扫一遍裸术语（跨段残留）
    out = _word_level_clean(out)
    return out.strip()
