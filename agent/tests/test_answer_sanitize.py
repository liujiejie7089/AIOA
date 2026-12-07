# -*- coding: utf-8 -*-
"""用户可见正文不得泄漏内部工具名/参数/接口过程话术（2026-12-03 真机截图回归）。

真机原文（用户截图）：
  「首先，调用四川非遗专用接口 mcp__scfy__project_type_data，按国家级（level="country"）
    筛选，获取权威的门类数量统计。」
  「根据四川非遗数据源（mcp__scfy__project_type_data）的权威统计，截至当前，四川省共有
    153 项国家级非物质文化遗产代表性项目，按十大门类分布如下：」
  「数据来源为四川省非遗官方数据库（mcp__scfy__project_type_data），口径严格对应"国家级"
    （level="country"）；所有数值均为接口直接返回，未作任何估算或推演」
  「若您需要：… 获取名录Excel原始表格，我可调用 kb_table_query 尝试匹配知识库中是否存在该台账。」

判据：工具名/参数字面量/过程话术全部消失，业务数字（153 项、门类名）保留。
"""
from __future__ import annotations

from aios_ai.graph.answer_sanitize import strip_internal_jargon

LEAKS = [
    "mcp__scfy__project_type_data",
    "kb_table_query",
    "heritage_query",
    "heritage_workshop_query",
    'level="country"',
    "接口直接返回",
    "数据皆为接口",
    "未作任何估算",
    "调用四川非遗专用接口",
    "数据源",
    "权威统计",
]


def test_real_screenshot_leaks_removed():
    text = (
        '我将重新为您准确查询四川省国家级非遗代表性项目及其类别分布。\n'
        '首先，调用四川非遗专用接口 mcp__scfy__project_type_data，按国家级（level="country"）筛选，'
        '获取权威的门类数量统计。\n'
        '根据四川非遗数据源（mcp__scfy__project_type_data）的权威统计，截至当前，四川省共有 '
        '153 项国家级非物质文化遗产代表性项目，按十大门类分布如下：\n'
        '• 数据来源为四川省非遗官方数据库（mcp__scfy__project_type_data），'
        '口径严格对应"国家级"（level="country"）；\n'
        '• 所有数值均为接口直接返回，未作任何估算或推演；\n'
        '• 若您需要：获取名录Excel原始表格，我可调用 kb_table_query 尝试匹配知识库中是否存在该台账。\n'
    )
    out = strip_internal_jargon(text)
    for leak in LEAKS:
        assert leak not in out, f"仍泄漏：{leak}\n清洗后：{out}"
    assert "153 项" in out, "业务数字被误删"
    assert "国家级非物质文化遗产代表性项目" in out
    print("CLEANED:\n", out)


def test_business_content_preserved():
    text = "四川省共有 153 项国家级非遗项目，传统技艺占比 38.2%，传承人 126 名。"
    assert strip_internal_jargon(text) == text


def test_param_variants():
    for s in ['level="country"', "level='country'", '`level="country"`', 'area="成都市"']:
        out = strip_internal_jargon(f"按 {s} 查询结果：共 6 项。")
        assert "level=" not in out and "area=" not in out, out
        assert "共 6 项" in out


def test_tool_name_in_sentence():
    text = "我调用 mcp__scfy__project_type_data 拿到了数据。"
    out = strip_internal_jargon(text)
    assert "mcp__" not in out


def test_l1_to_l4_source_labels_are_kept():
    """M3：L1-L4 是用户可见的来源等级（提示词要求标注），不得当内部术语删掉。"""
    text = "按人社部公开文件（来源：L1 政府官网）与行业报道（L3 正规主流媒体）整理。"
    out = strip_internal_jargon(text)
    assert "L1 政府官网" in out and "L3 正规主流媒体" in out, out
    assert "（）" not in out, "删等级后留下空括号"


def test_empty_and_no_leak():
    assert strip_internal_jargon("") == ""
    assert strip_internal_jargon("普通回答") == "普通回答"
