# -*- coding: utf-8 -*-
"""回答形态完整性（2026-12-09 用户第二次反馈「格式又乱了」）。

三个真机症状 → 三组断言：

1. **格式被压成一行**：一条 2298 字的回答落库后 `\\n` 数为 0，而 `###` / `|---|` /
   `- ` 全在。根因是 `strip_internal_jargon` 里 `re.split(r"(?<=[。；\\n])")` 之后
   `if not seg: continue` 把**纯换行段**当空段丢掉了 —— 只要正文出现「接口 /
   数据源 / 只返回了 N 条 / 让我先查询」之类，整篇换行就被吃光。
   所以这里既守「换行数不减少」，也守「收口兜底能把压平的补回来」。

2. **分级代号泄漏**：正文出现「（L1｜政府官网）」「（L2 协会白皮书）」「L1级权威」。
   2026-12-07 曾判断「等级是用户可见的业务信息」而刻意保留清洗，提示词也要求标；
   2026-12-09 用户否掉 ⇒ 提示词与清洗**两头一起改**，这里两头都守。

3. **内部自证与过程独白**：「与数据库返回完全一致」；整篇只有「让我查找…」
   「让我搜索…」（真机两条回答分别 96 字 / 20 字，一个数据都没有）。
"""
from __future__ import annotations

import pytest

from aios_ai.contracts import RunRequest, UserContext
from aios_ai.graph import delivery
from aios_ai.graph.answer_sanitize import (
    fix_headerless_tables, restore_markdown_structure, strip_internal_jargon,
    strip_internal_rules, strip_leading_narration)


# --------------------------------------------------------------------------
# 1. 换行必须被保留（根因）
# --------------------------------------------------------------------------

def test_jargon_keeps_blank_lines_around_headings_and_tables():
    """含「接口」的正文过清洗后，标题/表格/列表的换行必须一个不少。"""
    src = ("### 一、口径说明\n\n| 口径类型 | 含义 |\n|----------|------|\n"
           "| 官方 | 已批准 |\n\n- 国家级 1 个\n- 省级 6 个\n\n数据来源：接口返回。")
    out = strip_internal_jargon(src)
    assert out.count("\n") == src.count("\n"), out
    assert "### 一、口径说明\n\n| 口径类型" in out
    assert "- 国家级 1 个\n- 省级 6 个" in out
    # 只删掉「接口」那句，业务内容不动
    assert "已批准" in out and "省级 6 个" in out
    assert "接口返回" not in out


def test_jargon_does_not_glue_paragraphs_when_clause_dropped():
    """整句被删时，段落分隔（空行）仍要留下 —— 否则两段会粘成一段。"""
    src = "第一段结论。\n\n第二段说明。\n\n本数据由接口返回。"
    out = strip_internal_jargon(src)
    assert "第一段结论。\n\n第二段说明。" in out, repr(out)
    assert "接口" not in out


def test_jargon_leaves_text_alone_when_guard_misses():
    """守卫没命中时原样返回（不能顺手做任何规范化）。"""
    src = "结论：共 7 个。\n\n说明：来源见上。"
    assert strip_internal_jargon(src) == src


# --------------------------------------------------------------------------
# 2. 分级代号与内部自证
# --------------------------------------------------------------------------

@pytest.mark.parametrize("src, must_keep", [
    ("[四川省文旅厅](http://a.cn)（L1｜政府官网）", "[四川省文旅厅](http://a.cn)"),
    ("来源：人社部公开文件（L1 政府官网）", "人社部公开文件"),
    ("来源：XX 行业报告（L2 协会白皮书）", "XX 行业报告"),
    ("结论如下（L3 主流媒体）。", "结论如下"),
    ("（来源均为政府官网，L1级权威）", "来源均为政府官网"),
    ("据四川省人民政府官网（L1）公布", "四川省人民政府官网"),
])
def test_grade_labels_removed_source_kept(src, must_keep):
    out = strip_internal_rules(src)
    assert "L1" not in out and "L2" not in out and "L3" not in out, out
    assert must_keep in out, out
    assert "（）" not in out and "()" not in out, out


def test_grade_labels_do_not_touch_normal_business_terms():
    """「A级景区」「一级资质」这类正常表述不能被当成等级代号删掉。"""
    src = "全省有 5A 级景区 15 家，一级资质企业 3 家。"
    assert strip_internal_rules(src) == src


def test_internal_echo_phrase_removed():
    """「与数据库返回完全一致」是内部取数自证，删掉；业务结论保留。"""
    src = "全部 7 个均在官网名录中可查，与数据库返回完全一致。"
    out = strip_internal_rules(src)
    assert "数据库" not in out, out
    assert "全部 7 个均在官网名录中可查" in out
    assert "，。" not in out


# --------------------------------------------------------------------------
# 3. 收口兜底：把被压平的结构补回来
# --------------------------------------------------------------------------

FLAT = ("已使用网络搜索对“文化生态保护区”进行检索，均不作推断或补全。"
        "---### 一、口径说明 | 口径类型 | 含义 ||----------|------|"
        "| 官方 | 已批准 || 媒体 | 传播样本 |---### 二、总量 "
        "✅ **共 7 个**：- **国家级 1 个**：羌族保护区"
        "- **省级 6 个**：嘉绒、河曲马")


def test_restore_markdown_structure_from_flat_text():
    out = restore_markdown_structure(FLAT)
    assert out.count("\n") >= 12, repr(out)
    # 标题各自成行，且没有被劈成 `##` + `#`（那会渲染出空标题）
    assert "\n\n### 一、口径说明" in out
    assert "\n\n### 二、总量" in out
    assert "#\n\n#" not in out
    # 表格：表头、分隔线、数据行各占一行
    assert "\n| 口径类型 | 含义 |\n" in out
    assert "\n|----------|------|" in out
    assert "\n| 官方 | 已批准 |" in out
    # 列表项各占一行
    assert "\n- **国家级 1 个**" in out
    assert "\n- **省级 6 个**" in out


def test_restore_is_noop_for_normal_multiline_text():
    """已经有换行的正文一律不碰（否则会把正常排版改坏）。"""
    src = "## 结论\n\n共 7 个。\n\n| a | b |\n|---|---|\n| 1 | 2 |"
    assert restore_markdown_structure(src) == src


def test_restore_is_noop_for_short_flat_answer():
    """短回答没有结构标记，不补换行。"""
    src = "四川省共有 7 个文化生态保护区，其中国家级 1 个。"
    assert restore_markdown_structure(src) == src


def test_restore_is_noop_for_single_marker():
    """只有一个结构标记（如正文里提到 `###`）不算被压平。"""
    src = "你可以用 ### 开头写三级标题。"
    assert restore_markdown_structure(src) == src


# --------------------------------------------------------------------------
# 3b. 表格缺表头 → 降级为列表
# --------------------------------------------------------------------------

def test_headerless_table_degrades_to_list():
    """真机 3/3：模型只写 `|---|` 就上数据行，GFM 渲染不出表格。

    2026-12-09 改口径（audit-jargon 真机截图）：降级后**不能用全角竖线 `｜` 拼** ——
    前端 `formatAnswer` 只认 ASCII `|`，`- A ｜ B ｜ C` 在界面上就是一屏带竖线的
    纯文本，比原来更像坏表。现在拼成自然语言：`- 首列：次列（其余列）`。
    """
    src = ("以下是四川省5个地级市：\n\n\n"
           "|------|------|------------------|\n"
           "| 成都市 | 川A、川G | 2093.8 |\n"
           "| 南充市 | 川R | 560.8 |")
    out = fix_headerless_tables(src)
    assert "|------" not in out
    assert "- 成都市：川A、川G（2093.8）" in out
    assert "- 南充市：川R（560.8）" in out
    # 硬约束：降级结果里不许再出现全角竖线（那就是伪表残渣）
    assert "｜" not in out, f"降级后仍留伪表竖线：{out!r}"


def test_table_with_header_is_untouched():
    src = "| 市名 | 车牌 |\n|------|------|\n| 成都 | 川A |"
    assert fix_headerless_tables(src) == src


def test_plain_text_with_pipes_untouched():
    src = "两种口径：A｜B。另见 `a|b`。"
    assert fix_headerless_tables(src) == src


# --------------------------------------------------------------------------
# 3c. 开头「让我去查…」自述
# --------------------------------------------------------------------------

def test_leading_narration_sentence_removed():
    src = ("让我访问四川省统计局的官方网站，那里应该有最新的官方统计数据。"
           "根据检索结果，我整理了四川省5个地级市的市名、车牌代码和常住人口数据，"
           "并对统计口径做了说明。")
    out = strip_leading_narration(src)
    assert not out.startswith("让我"), out
    assert out.startswith("根据检索结果"), out


@pytest.mark.parametrize("src", [
    # 含数字的句子是结论，不能删
    "我需要查询四川非遗项目，共 153 项。其中传统技艺类 48 项，其余分布在其他类别。",
    # 「我先说结论」是正在给内容
    "我先说结论：四川省共有 7 个文化生态保护区，其中国家级 1 个、省级 6 个，全部可在官网查到。",
    # 整篇就是自述时不许删空（交给交付闸判不达标）
    "让我搜索第七次全国人口普查的详细数据表。",
])
def test_leading_narration_does_not_eat_content(src):
    assert strip_leading_narration(src) == src


# --------------------------------------------------------------------------
# 4. 过程独白 / 原始报文不得当交付
# --------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "让我查找四川省统计局发布的2025年统计公报，因为2026年的数据可能尚未发布。"
    "根据常规，2026年的统计公报通常在2027年初才会发布，所以2025年的公报应该是最新可用的官方数据。",
    "让我搜索第七次全国人口普查的详细数据表。",
    "我需要先查询一下四川省非遗保护中心的公开名录。",
])
def test_narration_only_is_not_delivery(text):
    ok, why = delivery.assess_delivery(text, delivery=False)
    assert not ok, why
    assert "自述" in why


@pytest.mark.parametrize("text", [
    "我先说结论：四川省共有 7 个文化生态保护区，其中国家级 1 个、省级 6 个。",
    "让我先说明一下结论：四川省国家级非遗项目共 153 项。",
    "结论：共 7 个。\n- 国家级 1 个\n- 省级 6 个",
])
def test_normal_short_answer_still_delivered(text):
    ok, why = delivery.assess_delivery(text, delivery=False)
    assert ok, why


def test_json_payload_is_not_delivery():
    """真机 3785：整条回答是工具返回的 POI 报文。"""
    text = ('"latitude": "30.634606", "longitude": "104.049637", '
            '"introduction": " 羌文化生态保护区 ", "show_image": "", '
            '"data": {"country": "1", "province": "四川省"}')
    assert delivery.looks_like_json_dump(text)
    ok, why = delivery.assess_delivery(text, delivery=False)
    assert not ok and "JSON" in why


def test_normal_answer_with_colons_is_not_json_dump():
    text = ("结论：四川省共有 7 个保护区。\n\n说明：来源为四川省文旅厅官网，"
            "统计口径为截至 2026 年 11 月。")
    assert not delivery.looks_like_json_dump(text)


# --------------------------------------------------------------------------
# 5. 提示词与清洗同口径（两头一起改，防止再次对撞）
# --------------------------------------------------------------------------

def test_prompt_no_longer_asks_for_grade_labels():
    from aios_ai.prompt import answer as answer_prompt
    from aios_ai.prompt import builder

    fmt = "\n".join(answer_prompt.format_rules()) if hasattr(
        answer_prompt, "format_rules") else ""
    req = RunRequest(run_id="r_fmt", conversation_id=1, text="四川省有哪些文化生态保护区？",
                     user_context=UserContext(user_id=1, tenant_id=1))
    system = builder.build_messages(req)[0]["content"]
    assert "L1｜政府官网" in system          # 四级定义仍在（供模型内部取舍）
    assert "不得出现「L1」" in system or "不要写进回答" in system
    assert "每条事实都要标出对应的来源等级" not in system
    assert "标来源主体与等级" not in system
