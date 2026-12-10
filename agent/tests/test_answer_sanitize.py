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


# ---------------------------------------------------------------------------
# 跨轮重复块去重（2026-12-11 用户截图：同一段总结 + 10 条清单重复出现 3 次）
# ---------------------------------------------------------------------------
from aios_ai.graph.answer_sanitize import drop_repeated_blocks  # noqa: E402

_SUMMARY = ("四川省现有国家级非遗代表性传承人共 153 人，按市州分布如下，"
            "成都、泸州、宜宾三地合计占比超过四成。")
_LIST = "\n".join(f"- 第 {i} 位传承人：某某{i}（国家级，传统技艺类）" for i in range(1, 11))


def test_triplicated_answer_keeps_only_first_copy():
    """真机形态：首轮正文 + 两次补齐轮把整篇重写 ⇒ 同一份内容出现 3 遍。"""
    text = "\n\n".join([_SUMMARY, _LIST, _SUMMARY, _LIST, _SUMMARY, _LIST])
    out = drop_repeated_blocks(text)
    assert out.count("按市州分布如下") == 1, out
    assert out.count("第 1 位传承人") == 1, out
    assert "第 10 位传承人" in out, out


def test_rewritten_paragraph_is_dropped_by_similarity():
    """补齐轮换个说法重写（不是逐字相同）也要去掉 —— 只对散文块启用近似判据。

    相似度阈值 0.95：只认「几乎逐字重写」，「成都市…26 人」与「泸州市…94 人」
    这种同模板不同实体的段落（相似度 < 0.9）不会被误删。
    """
    a = ("四川省现有国家级非遗代表性传承人共 153 人，按市州分布如下，"
         "成都、泸州、宜宾三地合计占比超过四成。")
    b = ("四川省现有国家级非遗代表性传承人共 153 人，按市州分布如下，"
         "成都、泸州、宜宾三市合计占比超过四成。")
    out = drop_repeated_blocks(a + "\n\n" + b)
    assert out.count("按市州分布如下") == 1, out


def test_same_template_different_entities_is_kept():
    """同模板、不同实体的两段**必须都留** —— 它们是两份不同的事实，不是重复。"""
    a = ("成都市现有国家级非遗代表性传承人共 26 人，主要集中在传统技艺与民俗两个门类，"
         "其中传统技艺类 15 人、民俗类 11 人。")
    b = ("泸州市现有国家级非遗代表性传承人共 94 人，主要集中在传统技艺与曲艺两个门类，"
         "其中传统技艺类 61 人、曲艺类 33 人。")
    out = drop_repeated_blocks(a + "\n\n" + b)
    assert "成都市" in out and "泸州市" in out, out


def test_two_structurally_identical_tables_are_both_kept():
    """两张只有市州名和数字不同的表**必须都保留** —— 表格块只认完全相同。"""
    t1 = ("| 维度 | 数量 |\n| --- | --- |\n| 成都市 | 26 |\n| 泸州市 | 94 |\n"
          "| 宜宾市 | 31 |\n| 绵阳市 | 18 |")
    t2 = ("| 维度 | 数量 |\n| --- | --- |\n| 阿坝州 | 12 |\n| 甘孜州 | 47 |\n"
          "| 凉山州 | 63 |\n| 乐山市 | 22 |")
    out = drop_repeated_blocks(t1 + "\n\n" + t2)
    assert "成都市" in out and "阿坝州" in out, out
    assert out.count("| 维度 | 数量 |") == 2, out


def test_short_repeated_blocks_are_kept():
    """短块重复是正常的（「（回答已简化）」、来源行），不许误删。"""
    text = "结论：共 153 项。\n\n（回答已简化）\n\n## 口径提示\n\n（回答已简化）"
    assert drop_repeated_blocks(text) == text


def test_no_duplication_returns_text_verbatim():
    text = "四川省共有 153 项国家级非遗项目。\n\n| 维度 | 数量 |\n| --- | --- |\n| 成都市 | 26 |"
    assert drop_repeated_blocks(text) == text


# ---------------------------------------------------------------------------
# 2026-12-10 用户三张线上截图：截断残句 / 占位表格 / 举例列全同
# ---------------------------------------------------------------------------
from aios_ai.graph.answer_sanitize import (  # noqa: E402
    trim_dangling_sentence, drop_placeholder_table, drop_constant_example_column)


def test_dangling_sentence_from_wall_clock_truncation_is_removed():
    """图1：「…传统美术、民俗，其余七类合计仅占。」—— 悬空分句必须删干净。"""
    text = ("项目类别占比：传统技艺类工坊占比最高，达 56%（分母：已归类工坊 100 个），"
            "传统美术、民俗，其余七类合计仅占。")
    out = trim_dangling_sentence(text)
    assert "仅占" not in out, out
    assert "传统美术、民俗" not in out, out
    assert not out.endswith("，"), out
    # 有价值的数字必须留住 —— 这是与「整段删掉」的区别
    assert "56%" in out and "100 个" in out, out


def test_truncation_note_does_not_swallow_the_table():
    """★ 2026-12-10 手机端「关闭思考 → 回答已简化 + 生成不完整」的根因回归。

    旧实现在**整篇**里找最后一个分句标点，tail 横跨整张表 + 截断标注；
    tail 里只要有一个顿号（类别名「传统体育、游艺与杂技」很常见）就命中
    「列举没写完」判据 ⇒ 把整张表连同标注一起删掉（实测 240 字 → 59 字）。
    表格必须逐字保留。
    """
    text = ("四川国家级非遗代表性项目共 1411 条记录（含同一项目在不同地区、不同批次的重复登记），"
            "下表为第 1 页 100 条，覆盖范围：第 1–100 条\n\n"
            "| 序号 | 项目名称 | 类别 | 地区 |\n|---|---|---|---|\n"
            "| 1 | 蜀锦织造技艺 | 传统技艺 | 成都 |\n"
            "| 2 | 蜀绣 | 传统美术 | 成都 |\n"
            "| 3 | 传统体育、游艺与杂技 | 传统体育、游艺与杂技 | 乐山 |\n\n"
            "（回答已简化）")
    out = trim_dangling_sentence(text)
    assert out == text, out
    assert "蜀锦织造技艺" in out and "（回答已简化）" in out, out


def test_dangling_sentence_before_truncation_note_is_still_removed():
    """截断标注**之前**那行残句照样要删，且标注本身必须留下。"""
    text = ("项目类别占比：传统技艺类工坊占比最高，达 56%（分母：已归类工坊 100 个），"
            "传统美术、民俗，其余七类合计仅占。\n\n（回答已简化）")
    out = trim_dangling_sentence(text)
    assert "仅占" not in out and "传统美术、民俗" not in out, out
    assert "56%" in out and "100 个" in out, out
    assert out.endswith("（回答已简化）"), out


def test_dangling_sentence_never_reaches_across_a_table():
    """表格在前、散文在后：只允许动最后那行散文，表格逐字不动。"""
    text = ("| 类别 | 数量 |\n|---|---|\n| 传统技艺 | 38 |\n| 传统美术 | 25 |\n\n"
            "以上合计 63 项，其中传统技艺类最多，其余七类合计仅占。")
    out = trim_dangling_sentence(text)
    assert "| 传统技艺 | 38 |" in out and "| 传统美术 | 25 |" in out, out
    assert "仅占" not in out, out


def test_complete_sentences_are_never_touched():
    """完整句子、表格、列表一律逐字不变（宁漏勿误删）。"""
    for text in (
        "四川非遗工坊共 532 家。成都最多。",
        "成都非遗工坊共有 58 家，其中传统技艺类 40 家",
        "成都、绵阳、宜宾三地合计 94 项。",
        "完整句子。",
        "结论如下。\n\n| 类别 | 数量 |\n|---|---|\n| 传统技艺 | 38 |",
        "要点：\n- 成都最多\n- 绵阳第二",
    ):
        assert trim_dangling_sentence(text) == text, text


def test_all_placeholder_table_is_dropped():
    """图3：整张表每一格都是「知识库暂未收录」⇒ 删表，留表外说明。"""
    text = ("请用一张表列出四川文化生态保护区的名称、级别和一句简介。\n\n"
            "| 保护区名称 | 级别 | 一句简介 |\n|---|---|---|\n"
            "| 知识库暂未收录 | 知识库暂未收录 | 知识库暂未收录 |\n\n"
            "总数：知识库暂未收录。")
    out = drop_placeholder_table(text)
    assert "|" not in out, out
    assert "请用一张表" in out and "总数：知识库暂未收录。" in out, out


def test_table_with_any_real_data_is_kept():
    """只要有一格是真数据，这张表就有价值，不能删。"""
    text = ("| 保护区名称 | 级别 |\n|---|---|\n"
            "| 羌族文化生态保护区 | 国家级 |\n| 知识库暂未收录 | 知识库暂未收录 |")
    assert drop_placeholder_table(text) == text


def test_constant_example_column_is_dropped_with_note():
    """图2：「代表项目」列 8 行全是同一个项目 ⇒ 删列 + 表外说明（假数据比没数据更糟）。"""
    rows = "\n".join(f"| 类别{i} | {i} | 藏族唐卡（郎卡杰唐卡） |" for i in range(1, 9))
    text = ("| 类别 | 数量 | 代表项目 |\n|---|---|---|\n" + rows)
    out = drop_constant_example_column(text)
    assert "藏族唐卡" not in out, out
    assert "代表项目" not in out.split("\n")[0], "表头里不能再有这一列"
    assert "类别1" in out and "类别8" in out, out       # 其余列必须完整
    assert "已整列移除" in out, out


def test_varying_example_column_is_kept():
    """各行代表项目不同 ⇒ 原样保留（本地实测的正常形态）。"""
    text = ("| 类别 | 数量 | 代表项目 |\n|---|---|---|\n"
            "| 传统技艺 | 38 | 蜀锦织造技艺 |\n"
            "| 传统美术 | 25 | 藏族唐卡 |\n"
            "| 传统音乐 | 23 | 川江号子 |")
    assert drop_constant_example_column(text) == text


def test_constant_non_example_column_is_kept():
    """「级别」列全同是正常的（都是国家级），不能当错乱删掉。"""
    text = ("| 名称 | 级别 | 数量 |\n|---|---|---|\n"
            "| 甲 | 国家级 | 1 |\n| 乙 | 国家级 | 2 |\n| 丙 | 国家级 | 3 |")
    assert drop_constant_example_column(text) == text


# ---------------------------------------------------------------------------
# 2026-12-10 用户截图：「思考过程」块里出现裸表格源码（且被压成一行）
# ---------------------------------------------------------------------------
from aios_ai.graph.answer_sanitize import (  # noqa: E402
    drop_think_tables, scrub_think_text, ThinkJargonSieve, LiveTextSieve)

# 真机形态（截图原文）：表头、分隔线、数据行全部挤在一行
FLATTENED = ("| 类别 | 数量 | 代表项目 ||---|---|| 传统技艺 | 38 | 藏族碉楼营造技艺 || "
             "传统美术 | 25 | 毕摩绘画 || 传统音乐 | 23 | 巴山背二歌 |")


def test_flattened_table_in_think_is_removed():
    out = drop_think_tables(FLATTENED)
    assert "|" not in out, out
    assert "---" not in out, out


def test_multiline_table_removes_header_too():
    """正常多行表格：表头已经在输出里，删的时候必须回溯删掉，否则留下残表。"""
    text = ("先看数据。\n"
            "| 类别 | 数量 |\n"
            "|---|---|\n"
            "| 传统技艺 | 38 |\n"
            "| 传统美术 | 25 |\n"
            "结论是传统技艺最多。")
    out = drop_think_tables(text)
    assert "|" not in out, out
    assert "类别" not in out, out          # 表头不能残留
    assert "先看数据。" in out and "结论是传统技艺最多。" in out, out


def test_text_without_separator_is_never_touched():
    """没有分隔线就不认定是表格 —— 单个竖线、伪表格一律原样保留。"""
    for text in (
        "用 A|B 两种口径对比。",
        "路径 /a/b|c 不变。",
        "| 传统技艺 | 38 |",                       # 无分隔线的孤立行
        "四川共 153 项，传统技艺 38 项。",
    ):
        assert drop_think_tables(text) == text, text


def test_scrub_think_text_drops_table():
    """出口清洗必须带上表格删除（非流式路径靠这条）。

    前后句刻意用带业务数字的句子：思考通道本来就会删掉「先核对门类。」这类
    计划/元叙述短句（既有行为），用它们做断言会误判成表格删除吃掉了正文。
    """
    out = scrub_think_text("四川共 153 项国家级项目。\n" + FLATTENED + "\n传统技艺 38 项最多。")
    assert "|" not in out, out
    assert "---" not in out, out
    assert "153" in out and "38" in out, out


def test_streaming_sieve_holds_table_until_separator_seen():
    """流式：表格片必须先压住，看到分隔线再整段丢 —— 吐出去就收不回来了。"""
    sieve = ThinkJargonSieve()
    emitted = ""
    for piece in ("| 类别 | 数量 ", "| 代表项目 |", "|---|---", "| 传统技艺 | 38 |",
                  "| 传统美术 | 25 |"):
        emitted += sieve.feed(piece)
    emitted += sieve.finish()
    assert "|" not in emitted, emitted
    assert "---" not in emitted, emitted


def test_streaming_sieve_passes_normal_text_through():
    """正常思考不受闸门影响，仍逐片吐出。

    （句子刻意写长：思考通道有 `_drop_think_fragments`，≤5 字且无数字的短碎片
    本来就会被清掉，那是既有行为，与表格闸门无关。）
    """
    sieve = ThinkJargonSieve()
    out = (sieve.feed("先核对门类口径是否一致，")
           + sieve.feed("再确认合计数字。") + sieve.finish())
    assert "核对门类口径" in out and "确认合计数字" in out, out


def test_streaming_sieve_releases_long_non_table_content():
    """压住超过上限还没等到分隔线 ⇒ 当普通文本放行，绝不丢内容。"""
    sieve = ThinkJargonSieve()
    long_text = "| " + "甲" * 700 + " |"
    out = sieve.feed(long_text) + sieve.finish()
    assert "甲" in out, out[:80]


def test_body_sieve_keeps_tables():
    """★ 回归保护：正文通道绝不能走表格闸门 —— 正文的表格要交给前端渲染。"""
    assert LiveTextSieve._table_gate_on is False
    sieve = LiveTextSieve()
    out = ""
    for piece in ("| 类别 | 数量 |\n", "|---|---|\n", "| 传统技艺 | 38 |\n"):
        out += sieve.feed(piece)
    out += sieve.finish()
    assert "| 类别 | 数量 |" in out, out
    assert "| 传统技艺 | 38 |" in out, out


# ---------------------------------------------------------------------------
# 2026-12-10 用户截图：多轮里答成上一轮的问题（问传承人答工坊）
# ---------------------------------------------------------------------------
from aios_ai.graph.answer_sanitize import drop_multi_question_preamble  # noqa: E402


def test_multi_question_preamble_is_removed():
    """「两个问题的数据都已拿到，分别作答。」必须整句删掉。"""
    text = "两个问题的数据都已拿到，分别作答。\n\n一、四川非遗工坊市州分布（按数量降序）"
    out = drop_multi_question_preamble(text)
    assert "两个问题" not in out, out
    assert "分别作答" not in out, out
    # 真正的答案内容不能跟着丢
    assert "四川非遗工坊市州分布" in out, out


def test_normal_text_is_never_touched():
    """正常表述一律逐字不变（宁漏勿误删）。"""
    for text in (
        "这个问题分两点回答。",
        "两个市州的传承人数量分别是 263 和 192。",
        "四川共 153 项国家级非遗项目。",
        "数据来自两个来源：非遗数据库与知识库。",
    ):
        assert drop_multi_question_preamble(text) == text, text


def test_only_the_offending_sentence_is_removed():
    """同一段里其它句子必须保留。"""
    text = "两个问题的数据都已拿到。全省合计 1532 人。传承人最多的是甘孜州。"
    out = drop_multi_question_preamble(text)
    assert "全省合计 1532 人。" in out, out
    assert "传承人最多的是甘孜州。" in out, out
    assert "两个问题" not in out, out


# ---------------------------------------------------------------------------
# 提示词：只答本轮问题 + 三处规则冲突已消解
# ---------------------------------------------------------------------------
from aios_ai.contracts import RunRequest, UserContext  # noqa: E402
from aios_ai.prompt import builder  # noqa: E402


def _system(thinking=None, text="四川非遗工坊分布如何？"):
    req = RunRequest(run_id="r1", conversation_id=1, text=text,
                     user_context=UserContext(user_id=1, tenant_id=1),
                     thinking=thinking)
    return builder.build_messages(req)[0]["content"]


def test_prompt_requires_answering_only_current_question():
    sys = _system()
    assert "只回答本轮问题" in sys
    assert "历史里问过的问题一律不再回答" in sys
    assert "两个问题的数据都已拿到" in sys          # 反例写进提示词，模型认得


def test_fast_mode_no_longer_forbids_tables():
    """★ 回归保护：快速模式曾写「不要输出大表格」，与「统计类必须用表格」直接对撞。"""
    fast = _system(thinking=False)
    assert "必须给出表格" in fast
    assert "不要输出大表格" not in fast


def test_fast_mode_drops_the_useless_thinking_hint():
    """原第 7 条要求模型自己加「此问题开启思考可获得更完整分析」——状态说明，已删。"""
    fast = _system(thinking=False)
    assert "此问题开启思考可获得更完整分析" not in fast


def test_six_section_structure_is_disabled_in_fast_mode():
    """六段结构与快速模式「不超过 3 段」冲突，提示词必须写明以快速模式为准。"""
    fast = _system(thinking=False)
    assert "不要套这六段" in fast


# ---------------------------------------------------------------------------
# 2026-12-10 用户截图：「口径提示」改「提示」+ `introduction` 字段名泄漏
# ---------------------------------------------------------------------------
from aios_ai.graph.answer_sanitize import normalize_caliber_heading  # noqa: E402


def test_lowercase_field_name_is_caught():
    """`introduction` 是全小写单词，驼峰/下划线判据都认不出 ⇒ 必须靠「…字段」上下文认。"""
    text = "简介栏逐字取自名录库的 introduction 字段，该字段内容仅为保护区名称本身。"
    out = strip_internal_jargon(text)
    assert "introduction" not in out, out
    assert "字段" not in out, out


def test_field_word_context_does_not_false_positive():
    """没有「字段/键/参数」上下文的正常英文一律不动。"""
    for text in (
        "该保护区的 introduction 介绍了它的历史。",
        "Python 是常用的数据分析语言。",
        "这个 json 文件里有两个字段。",          # 有「字段」但前面不是英文标识符
    ):
        assert strip_internal_jargon(text) == text, text


def test_caliber_heading_becomes_hint():
    assert normalize_caliber_heading("## 口径提示\n\n- 统计口径为国家级。") == \
        "## 提示\n\n- 统计口径为国家级。"
    assert normalize_caliber_heading("### 补充说明 · 口径提示\n内容") == "### 提示\n内容"
    assert normalize_caliber_heading("【补充说明 / 口径提示】内容") == "【提示】内容"


def test_empty_hint_section_is_dropped():
    """字段口径句被删后留下的空标题必须一起去掉。"""
    text = "## 提示\n\n## 结论\n\n保护区共 12 个。"
    assert normalize_caliber_heading(text) == "## 结论\n\n保护区共 12 个。"


def test_non_empty_hint_section_is_kept():
    text = "## 口径提示\n\n- 统计口径为国家级。\n\n## 结论\n\n共 12 个。"
    out = normalize_caliber_heading(text)
    assert "## 提示" in out
    assert "统计口径为国家级。" in out


def test_text_without_caliber_heading_is_untouched():
    for text in ("## 结论\n\n共 12 个。", "没有任何标题的正文。", ""):
        assert normalize_caliber_heading(text) == text, text


def test_camel_and_snake_field_names_still_caught():
    """回归：原有的驼峰/下划线判据不能被新正则挤掉。"""
    out = strip_internal_jargon("以上分类基于数据库返回的 countAndCategory 字段。")
    assert "countAndCategory" not in out, out
    out2 = strip_internal_jargon("数据取自 project_name 字段。")
    assert "project_name" not in out2, out2


def test_flattened_table_keeps_trailing_sentence():
    """★ 2026-12-10 用户截图原文：表格后面紧跟正常文字，不能一起删掉。"""
    raw = ("|| 市州 | 店铺数 ||---|---|| 成都市 | 58 || 自贡市 | 21 || 泸州市 | 19 || "
           "攀枝花市 | 6 |仅取得以上 4 个市州的数据，其余 17 个市州（德阳、绵阳、广元）"
           "未取得数据，无法判断其分布。")
    out = drop_think_tables(raw)
    assert "|" not in out, out
    assert "---" not in out, out
    assert "仅取得以上 4 个市州的数据" in out, out
    assert "无法判断其分布" in out, out


def test_pure_table_row_keeps_nothing():
    """纯表格行（最后一个竖线后面没有中文）不留残片。"""
    out = drop_think_tables("| 市州 | 数量 ||---|---|| 成都市 | 58 || 自贡市 | 21 |")
    assert out.strip() == "", out


# ---------------------------------------------------------------------------
# 2026-12-10 用户截图：正文表格压扁成一行（前端渲染不出来）
# ---------------------------------------------------------------------------
from aios_ai.graph.answer_sanitize import repair_flattened_tables  # noqa: E402

# 截图原文：表头 + 两组分隔线 + 7 行数据，全部挤在一行，末尾还紧跟一句正文
SCREENSHOT = ("| 名称 | 级别 | 简介 ||---|---||---|---|| 羌族文化生态保护区 | 国家级 | "
              "羌族文化生态保护区 || 嘉绒文化生态保护实验区 | 省级 | 嘉绒文化生态保护实验区 || "
              "白马文化生态保护实验区 | 省级 | 白马文化生态保护实验区 |总数：7 个（国家级 1 个、省级 6 个）。")


def test_flattened_body_table_is_restored_to_rows():
    out = repair_flattened_tables(SCREENSHOT)
    lines = out.split("\n")
    # 表头 / 分隔线 / 数据行必须各占一行
    assert lines[0].strip().startswith("| 名称 |"), lines[0]
    assert "---" in lines[1] and lines[1].strip().startswith("|"), lines[1]
    assert any("羌族文化生态保护区" in ln for ln in lines[2:]), out
    # 重复补的分隔线要去掉（只留一组）
    assert out.count("---") <= 3, out
    # 表格尾部紧跟的正文必须另起一行，不能粘在最后一行表格上
    assert "总数：7 个" in out
    assert not any("总数：7 个" in ln and ln.strip().startswith("| 白马") for ln in lines), out


def test_normal_table_is_never_touched():
    for text in (
        "| 名称 | 级别 |\n|---|---|\n| 羌族文化生态保护区 | 国家级 |",
        "逻辑或写作 a || b，不该被拆开。",
        "普通正文，没有表格。",
    ):
        assert repair_flattened_tables(text) == text, text


def test_field_talk_without_english_identifier_is_caught():
    """「简介列内容取自名录登记字段」—— 无英文标识符，靠「取自 + 字段」认。"""
    out = strip_internal_jargon("简介列内容取自名录登记字段，未收录实质性介绍文字。")
    assert "取自名录登记字段" not in out, out


def test_business_sentence_with_quzhi_is_kept():
    """「取自」但后面不是字段/接口 ⇒ 业务表述，保留。"""
    text = "这些数据取自四川省文化和旅游厅的公开名录。"
    assert strip_internal_jargon(text) == text, text


# ---------------------------------------------------------------------------
# 自我纠正箭头（2026-12-10 八组合矩阵实测）
# ---------------------------------------------------------------------------
from aios_ai.graph.answer_sanitize import drop_self_correction_arrows  # noqa: E402


def test_self_correction_arrow_in_table_cell_keeps_the_later_value():
    """真机：`| 乐山市 | 78 | 7.8%→5.1% |` —— 错值和箭头都被端给了用户。

    按 78/1532 = 5.09% 可知 5.1% 才是纠正后的值，必须只留它。
    """
    text = ("| 市州 | 传承人数 | 占比 |\n|---|---|---|\n"
            "| 甘孜州 | 263 | 17.2% |\n"
            "| 乐山市 | 78 | 7.8%→5.1% |\n"
            "| 眉山市 | 50 | 3.3% |")
    out = drop_self_correction_arrows(text)
    assert "7.8%" not in out, out
    assert "→" not in out, out
    assert "| 乐山市 | 78 | 5.1% |" in out, out
    # 其它行逐字不动
    assert "| 甘孜州 | 263 | 17.2% |" in out and "| 眉山市 | 50 | 3.3% |" in out, out


def test_legitimate_arrows_are_never_touched():
    """`A→B` 有大量合法用法（路线、区间、流程），只有「百分比→百分比」才动。"""
    for text in (
        "| 路线 | 区间 | 占比 |\n|---|---|---|\n| 成都→重庆 | 2010→2020 | 7.8% |",
        "从成都→重庆的高铁。",
        "| 占比 |\n|---|\n| 7.8% |",
        "占比由 7.8% 调整为 5.1%。",
    ):
        assert drop_self_correction_arrows(text) == text, text


def test_self_correction_arrow_variants():
    """箭头写法不只 `→`：`->` / `⇒` / `=>` 同样处理；带空格也认。"""
    for arrow in ("→", "->", "⇒", "=>"):
        text = f"| 占比 |\n|---|\n| 7.8% {arrow} 5.1% |"
        out = drop_self_correction_arrows(text)
        assert "7.8%" not in out and "5.1%" in out, (arrow, out)


# ---------------------------------------------------------------------------
# 内置工具名补漏（2026-12-10 八组合矩阵实测）
# ---------------------------------------------------------------------------
def test_web_search_and_web_fetch_tool_names_are_stripped():
    """联网三工具原先只覆盖了 web_image_search，思考块里 web_search 原样漏给用户。"""
    from aios_ai.graph.answer_sanitize import scrub_think_text, strip_internal_jargon
    text = "用户问各市州传承人数量。我需要用 web_search 查一下，再对链接调 web_fetch 读正文。"
    for out in (scrub_think_text(text), strip_internal_jargon(text)):
        assert "web_search" not in out and "web_fetch" not in out, out
        # 业务主语必须留住 —— 只删工具名，不整句删
        assert "用户问各市州传承人数量" in out, out


def test_hitl_orchestration_tool_names_are_stripped():
    from aios_ai.graph.answer_sanitize import scrub_think_text
    out = scrub_think_text("口径不明，先 ask_user 澄清，再 request_form 收集。")
    for name in ("ask_user", "request_confirm", "request_form"):
        assert name not in out, out


def test_natural_language_web_search_is_kept():
    """`Web Search`（带空格）是自然语言表述，不是工具标识符，不许误删。"""
    from aios_ai.graph.answer_sanitize import scrub_think_text
    text = "这个网页可以用 Web Search 搜到。"
    assert scrub_think_text(text) == text, text


# ---------------------------------------------------------------------------
# 截断后只剩「引导词列表项」（2026-12-10 八组合矩阵实测）
# ---------------------------------------------------------------------------
def test_truncated_tail_drops_lead_in_only_bullet():
    """真机：`- 可核验渠道` 后面什么都没写就被 12s 时限切断。"""
    from aios_ai.graph.answer_sanitize import trim_truncated_tail
    text = "## 提示\n\n- 口径提醒：四类不能混算。\n- 可核验渠道"
    out = trim_truncated_tail(text)
    assert "可核验渠道" not in out, out
    assert "口径提醒" in out, out


def test_lead_in_bullet_with_content_is_kept():
    """有内容的来源/渠道行必须保留 —— 严格行尾锚定就是为它加的。"""
    from aios_ai.graph.answer_sanitize import trim_truncated_tail
    for text in ("- 来源：四川省文化和旅游厅官网",
                 "全省 1532 人。\n\n- 来源：四川非遗数据库",
                 "以上是全部内容。\n以下是三个要点："):
        assert trim_truncated_tail(text) == text, text


# —— 2026-12-11 上轮遗留缺陷修复 ——

def test_dangling_word_tail_is_trimmed():
    """真机形态：「…以及各市州文旅局的分」—— 截断点落在词中间。

    悬空词表只认整词（占/达/为/共…），单字一律放过，于是「分」原样交给用户。
    判据必须窄：带截断标注 + 「的/之 + 单字」+ 单字不在白名单。
    """
    from aios_ai.graph.answer_sanitize import trim_dangling_word

    out = trim_dangling_word("四川共 21 市州，以及各市州文旅局的分\n\n（回答已简化）")
    assert "的分" not in out
    assert "四川共 21 市州，以及各市州文旅局" in out
    assert out.endswith("（回答已简化）")


def test_dangling_word_keeps_complete_endings():
    """白名单里的字能独立跟在「的」后面成词 —— 删掉就是把完整结尾削掉。"""
    from aios_ai.graph.answer_sanitize import trim_dangling_word

    for tail in ("核心", "目的", "体系", "类型", "年度"):
        src = f"这是本轮统计的核心\n\n（回答已简化）" if tail == "核心" else \
              f"这是本轮统计的{tail}\n\n（回答已简化）"
        assert trim_dangling_word(src) == src, tail


def test_dangling_word_never_touches_text_without_truncation_note():
    """没有截断标注 ⇒ 一律不碰（正常结尾不在判据范围内）。"""
    from aios_ai.graph.answer_sanitize import trim_dangling_word

    src = "四川共 21 市州，以及各市州文旅局的分"
    assert trim_dangling_word(src) == src


def test_dangling_word_never_touches_tables():
    """表格行不是散文，不参与「半个词」判断。"""
    from aios_ai.graph.answer_sanitize import trim_dangling_word

    src = "| 名称 | 级别 |\n|---|---|\n| 羌族文化生态保护区的分 | 国家级 |\n\n（回答已简化）"
    assert trim_dangling_word(src) == src


def test_think_field_names_with_assignment_are_stripped():
    """★ 上轮遗留：思考块漏裸参数名（真机出现过 `country`）。

    判据必须要求后面紧跟 `:` / `=`（赋值或 JSON 键）—— 裸匹配单词会把
    正常引用的英文整句删掉。
    """
    from aios_ai.graph.answer_sanitize import _THINK_DEBUG_FIELD_RE, scrub_think_text

    # 正则本身：赋值/JSON 键形态命中，裸单词不命中。
    # （不能拿整句去走 scrub_think_text 验证「不误删」—— 那里还有
    #   _drop_english_runs / _drop_english_sentences 会删英文片段，是既有行为，
    #   用它做对照证明不了本条正则有没有多删。）
    assert _THINK_DEBUG_FIELD_RE.search("先按 country=CN 过滤") is not None
    assert _THINK_DEBUG_FIELD_RE.search('{"pageSize": 20}') is not None
    assert _THINK_DEBUG_FIELD_RE.search("参数 keyword: 羌族") is not None
    assert _THINK_DEBUG_FIELD_RE.search("这里说的 country 指的是国家") is None
    assert _THINK_DEBUG_FIELD_RE.search("The country of China") is None

    # 全链：赋值形态确实被清掉
    for s in ("先按 country=CN 过滤", "传 pageSize=20", "ids=[1,2,3]"):
        assert "country" not in scrub_think_text(s) or "=" not in scrub_think_text(s), s


# —— 2026-12-11 连接器关矩阵（第 5 轮）暴露的两个清洗漏网 ——

def test_orphan_alternative_connective_after_dropped_clause_is_removed():
    """★ 真机形态：「如需该口径数据，或到四川省文化和旅游厅…」

    原句是「…可到 A 的数据接口查询，或到 B 查阅分市州统计。」
    `_drop_jargon_clauses` 删掉了含「接口」的前半句，剩下的后半句以「或」开头 ——
    `_CONTINUATION_RE` 只收「包括|包含|即|其中|…|以及」，没收并列连词，
    于是用户看到一句没有前半截的「，或到 B」。

    判据：上一分句被删 + 本分句以「或/和/或者/还是/以及」开头 ⇒ 这个分句一并删掉
    （它是「删掉那半句」的并列项，留着必然读不通）。
    """
    from aios_ai.graph.answer_sanitize import strip_internal_jargon

    out = strip_internal_jargon(
        "如需该口径数据，可到四川省文化和旅游厅官网的数据接口查询，"
        "或到四川省非物质文化遗产保护中心查阅分市州统计。")
    assert "或到" not in out, out
    assert "接口" not in out, out


def test_orphan_alternative_keeps_business_alternatives():
    """没删前半句时，「或」是正常的并列项，不能碰。"""
    from aios_ai.graph.answer_sanitize import strip_internal_jargon

    src = "如需该口径数据，可到四川省文化和旅游厅官网查阅，或到省非遗保护中心查阅。"
    assert strip_internal_jargon(src) == src, strip_internal_jargon(src)


def test_dangling_comma_before_following_block_is_closed():
    """★ 真机形态：「…查阅省级代表性传承人名单公告，\\n\\n来源：…」

    删掉后半句后，行尾留下悬空逗号。旧实现只在**全文末尾**补句号
    （`re.sub(r"[，,、；;]+\\s*$", "。", out)`），正文后面还有「来源：」块时
    永远命中不到。判据：行尾悬空标点（后面不是本行的续写）⇒ 收成句号。
    """
    from aios_ai.graph.answer_sanitize import strip_internal_jargon

    out = strip_internal_jargon(
        "如需该口径数据，可到四川省文化和旅游厅官网的「非物质文化遗产」栏目"
        "查阅省级代表性传承人名单公告，接口返回的名单不完整。\n\n"
        "来源：\n- [四川省人民政府](https://www.sc.gov.cn/)")
    assert "名单公告。" in out, out
    assert "名单公告，" not in out, out
    # 后面的来源块必须原样保留
    assert "[四川省人民政府](https://www.sc.gov.cn/)" in out, out


def test_dangling_comma_fix_never_touches_table_or_list_lines():
    """表格行 / 列表项 / 标题行尾即使有标点也不动 —— 那是结构，不是散文。"""
    from aios_ai.graph.answer_sanitize import fix_dangling_line_punct

    for src in ("| 甲 | 乙 |\n|---|---|\n| 1 | 2，|",
                "- 第一项，\n- 第二项",
                "## 标题，",
                "正常一句。"):
        assert fix_dangling_line_punct(src) == src, src


# —— 2026-12-10 用户截图：表格尾行粘连正文 ⇒ 渲染成裸竖线纯文本 ——

def test_table_tail_row_with_trailing_text_is_split():
    """★ 真机形态（用户截图）：

        | 白马文化生态保护实验区 | 省级 | 以白马藏族文化为核心的… |总数：7 个（国家级 1 个 + 省级 6 个）。

    行尾 `|` 之后直接粘着正文。这一行管道数与表头一致（3 列），但**行尾不以 `|` 结束**，
    前端 Markdown 解析器不认 ⇒ 整行渲染成裸竖线纯文本，表格因此少一行。

    旧实现 `_TAIL_AFTER_PIPE_RE` 本来就是为「表格尾部接正文」写的，
    但它被 `repair_flattened_tables` 的入口守卫 `"||" in line` 挡住 ——
    这一行**没有 `||`**（行内分隔符是单个 `| `），永远进不去。
    """
    from aios_ai.graph.answer_sanitize import repair_flattened_tables

    src = ("| 名称 | 级别 | 简介 |\n|---|---|---|\n"
           "| 羌族文化生态保护区 | 国家级 | 以羌族文化为核心的国家级文化生态保护区 |\n"
           "| 白马文化生态保护实验区 | 省级 | 以白马藏族文化为核心的省级文化生态保护实验区 |"
           "总数：7 个（国家级 1 个 + 省级 6 个）。")
    out = repair_flattened_tables(src)
    assert "|总数：" not in out, out
    # 拆出来的正文必须独立成行，且表格行本身完整收尾
    assert out.rstrip().endswith("总数：7 个（国家级 1 个 + 省级 6 个）。"), out
    assert "| 以白马藏族文化为核心的省级文化生态保护实验区 |" in out, out


def test_normal_table_rows_are_never_split():
    """正常表格行（行尾就是 `|`）与行首无空格管道，一律不动。"""
    from aios_ai.graph.answer_sanitize import repair_flattened_tables

    for src in ("| 名称 | 级别 |\n|---|---|\n| 羌族 | 国家级 |",
                "|名称|级别|\n|---|---|\n|羌族|国家级|",
                "| 名称 | 级别 |\n|---|---|\n| 羌族 | 国家级 | 备注 |",
                "正文里提到 a|b|c 这种写法不该被拆。"):
        assert repair_flattened_tables(src) == src, src
