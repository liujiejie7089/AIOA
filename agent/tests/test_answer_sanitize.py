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


def test_data_field_names_are_not_shown_to_users():
    """2026-12-08 真机：正文抄了接口返回结构 `countAndCategory/pieChartList`。

    用户看不懂内部 schema，也无法据此核实，必须当内部术语清掉；
    同句里与字段无关的业务事实（「覆盖全部58家」）要保留。
    """
    text = "> ✅ **说明**：以上分类基于数据库返回的 `countAndCategory/pieChartList` 字段，覆盖全部58家；"
    out = strip_internal_jargon(text)
    assert "countAndCategory" not in out and "pieChartList" not in out, out
    assert "覆盖全部58家" in out, out


def test_snake_case_field_names_are_cleaned():
    out = strip_internal_jargon("明细里有 3 条 project_name 为空的记录，其余均已归类。")
    assert "project_name" not in out, out


def test_normal_english_is_not_mistaken_for_field_names():
    """驼峰判据不能误伤正常英文（iPhone / macOS / JavaScript）。"""
    for text in ("我们用 iPhone 拍摄记录，2026 年发布。",
                 "JavaScript 与 TypeScript 都支持。"):
        assert strip_internal_jargon(text) == text


def test_bare_param_values_are_cleaned():
    """2026-12-08 真机：正文写了「国家级非遗项目（level=country）」。

    旧规则只认带引号的参数，裸值一条都匹配不上 ⇒ 内部参数直接漏给用户。
    """
    text = "- **统计口径**：国家级非遗项目（level=country），即国务院公布的代表性项目"
    out = strip_internal_jargon(text)
    assert "level=country" not in out, out
    assert "国家级非遗项目" in out and "国务院公布" in out, out
    assert "（）" not in out, out


def test_strip_internal_jargon_keeps_markdown_image_url():
    """2026-12-10 真机：正文清洗把图片 URL 删掉，用户端只剩 `![羌年]`。

    触发条件是「正文里出现接口/数据源话术」—— 本函数内部的 URL 清洗（`_THINK_URL_RE`）
    会把 `![羌年](https://…jpg)` 的括号地址整段删掉。模型明明写好了图，用户端拿不到地址，
    H5 渲染出来就是一串没有图的 alt 文本。故入口先抠占位、清洗后还原。
    """
    text = ("羌族文化生态保护区代表性非遗：\n\n"
            "![羌年](https://wl-file.tsichuan.com/bwg-scfy/images/20220701/x.JPG)\n\n"
            "本数据由接口返回。\n\n"
            "![羌族碉楼营造技艺](https://wl-file.tsichuan.com/bwg-scfy/images/20220701/y.JPG)")
    out = strip_internal_jargon(text)
    assert out.count("wl-file.tsichuan.com") == 2, out
    assert "![羌年](" in out and "![羌族碉楼营造技艺](" in out, out
    # 接口话术仍要清掉，不能因为保护图片就整段放行
    assert "本数据由接口返回" not in out, out
