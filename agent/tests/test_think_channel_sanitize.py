# -*- coding: utf-8 -*-
"""思考通道清洗（2026-12-09 用户口径）。

原话：**「思考过程尽量用中文，然后屏蔽可能会暴露系统后台信息的信息，如接口信息」**

这是对 2026-12-06「思考过程也不许出现接口信息」的延伸，把正文那套出口清洗
覆盖到 `think.delta` 通道，并新增两条：

1. **整片纯英文推理丢弃**：关掉连接器后模型会整段用英文思考（2026-12-07 真机
   一屏英文），思考块对中国用户等于没有。出口侧丢不了就翻不了（不额外调模型），
   所以丢弃 + 一句中文说明；源头由提示词硬约束。
2. **删完只剩碎片的兜底**：`分类基于数据库返回的 \\`countAndCategory\\` 字段，
   详见 http://…` 逐句删完只剩一个「。」；`参数 level="country"，` 删完剩
   「参数 。」。这类悬空碎片比空更难看得懂。

同时守住反向：**正文通道不能因为「是英文」被误删**（用户可能本来就用英文提问），
中英混杂的业务内容（`UNESCO 名录里的「羌年」…`）也不能被当成英文思考丢掉。
"""
from __future__ import annotations

import pytest

from aios_ai.graph.answer_sanitize import (
    EN_THINK_OMITTED_NOTE, LiveTextSieve, ThinkJargonSieve, scrub_think_text,
    strip_internal_jargon)
from aios_ai.prompt import builder


# --------------------------------------------------------------------------
# 1. 纯英文推理：思考通道丢弃，正文通道保留
# --------------------------------------------------------------------------

EN_RULE = (
    "I've confirmed that the explicit rule for tool unavailability takes higher priority, "
    "so I will still follow the requirement to honestly inform the user that the connector "
    "is not available."
)

EN_PLAIN = (
    "The user wants the count of national-level heritage projects in Sichuan. "
    "Let me think about which source to use. The official list should be authoritative."
)


@pytest.mark.parametrize("text", [EN_RULE, EN_PLAIN])
def test_pure_english_thinking_is_dropped(text):
    """整段英文思考不许推给用户 —— 思考块必须是中文可读的。"""
    assert scrub_think_text(text) == ""


def test_english_rule_recital_does_not_fall_back_to_original():
    """★ 回归：整句命中规则、删完为空**不许回退成原文**。

    修复前 `_drop_english_rule_sentences` 的最后一行是
    `return "".join(kept) if "".join(kept).strip() else text` —— 一整段都是
    规则复述时删完变空就回退，等于把最该删的那句一字不改地放行（真机 E1）。
    """
    assert scrub_think_text(EN_RULE) == ""


def test_mixed_cjk_english_business_text_is_kept():
    """中英混杂但含业务信息 ⇒ 必须原样保留（`UNESCO` 这类缩写不是「英文思考」）。"""
    src = ("UNESCO 名录里的「羌年」属于急需保护的非物质文化遗产，"
           "这条要单独说明，不能和国家级项目混在一起统计。")
    assert scrub_think_text(src) == src


def test_normal_chinese_thinking_untouched():
    src = ("用户问的是四川国家级非遗项目的数量。先确认口径：国家级指名录中的国家级项目，"
           "不含省级。再按市州拆分核对，最后给出合计。")
    assert scrub_think_text(src) == src


def test_body_channel_keeps_english_answer():
    """反向保护：正文是英文答案时不许被当「英文思考」删掉。"""
    body = ("Sichuan has 153 national-level intangible cultural heritage projects. "
            "They are spread across 21 prefectures, with Chengdu leading at 26.")
    sieve = LiveTextSieve()
    out = "".join(sieve.feed(body[i:i + 20]) for i in range(0, len(body), 20))
    out += sieve.finish()
    assert out.strip() == body.strip()


# --------------------------------------------------------------------------
# 2. 思考通道里的后台信息
# --------------------------------------------------------------------------

def test_chinese_thinking_drops_api_talk():
    src = "本轮接口仅返回了 31 条，我先按市州汇总，稍后再补全。"
    out = scrub_think_text(src)
    assert "接口" not in out
    assert "31 条" not in out
    assert "按市州汇总" in out, out


def test_chinese_thinking_drops_tool_name_and_param():
    src = '我需要调 mcp__scfy__heritage_query 拿全量，参数 level="country"，先按市州汇总。'
    out = scrub_think_text(src)
    for bad in ("mcp__", "heritage_query", "level=", "country", "参数"):
        assert bad not in out, f"{bad} 泄漏: {out}"
    assert "先按市州汇总" in out, out


def test_thinking_residue_only_punctuation_becomes_empty():
    """★ 回归：删完只剩一个「。」不许挂在思考块里。"""
    src = ("分类基于数据库返回的 `countAndCategory/pieChartList` 字段，"
           "详见 http://10.0.0.12:8080/api/scfy/query?level=country 。")
    assert scrub_think_text(src) == ""


def test_thinking_residue_dangling_label_becomes_empty():
    """`参数 level="country"，` 删完剩「参数 。」⇒ 悬空名词也要清掉。"""
    assert scrub_think_text('参数 level="country"，') == ""


def test_thinking_keeps_business_number_after_cleaning():
    """清洗不能连业务数字一起删（真机：泸州 94 个曾跟着「数据来源：」消失）。"""
    src = "泸州市共有 94 个市级非遗项目，数据来源：接口返回。"
    out = scrub_think_text(src)
    assert "94" in out, out


# --------------------------------------------------------------------------
# 2b. 检索词回显（真机：正文「检索词为：“四川省 国家级非遗 代表性传承人 名单 2026”」）
# --------------------------------------------------------------------------

def test_search_term_echo_is_dropped():
    src = "检索词为：“四川省 国家级非物质文化遗产 代表性传承人 名单 2026”。"
    assert strip_internal_jargon(src) == ""
    assert scrub_think_text(src) == ""


def test_search_term_echo_drops_only_that_clause():
    src = "已为您检索。检索关键词为：四川省 非遗 传承人。结果如下：共 153 项。"
    out = strip_internal_jargon(src)
    assert "检索关键词" not in out
    assert "153" in out, out


@pytest.mark.parametrize("keep", [
    "关键词提取结果：非遗、传承人、工坊。",
    "如何查询关键词排名？",
])
def test_legit_keyword_content_is_kept(keep):
    """「关键词」本身是业务词，只有「检索/搜索 + 关键词 + 冒号」的回显才删。"""
    assert strip_internal_jargon(keep) == keep


# --------------------------------------------------------------------------
# 3. 流式分片：跨片不漏，说明句只补一次
# --------------------------------------------------------------------------

def test_fragmented_pieces_do_not_leak_across_boundaries():
    """「接口」「mcp__」「level=」被切到两片里也不能漏（2026-12-06 的老坑）。"""
    pieces = ["本轮接", "口仅返回了 31 条，", "我需要调 mcp_",
              "_scfy__heritage_query 拿全量，", "参数 level=", '"country"，',
              "先按市州汇总。"]
    sieve = ThinkJargonSieve()
    out = "".join(sieve.feed(p) for p in pieces) + sieve.finish()
    for bad in ("接口", "mcp__", "level=", "country"):
        assert bad not in out, f"{bad} 跨片漏出: {out}"
    assert "先按市州汇总" in out, out


def test_english_note_emitted_once_per_run():
    """整轮英文思考：说明句只补一次，不许刷屏。"""
    text = ("The user is asking for the total number of national-level heritage projects "
            "in Sichuan. I should first check whether the connector is available. "
            "If it is not, I will explain that the data source is not enabled.")
    sieve = ThinkJargonSieve()
    out = "".join(sieve.feed(text[i:i + 18]) for i in range(0, len(text), 18))
    out += sieve.finish()
    assert out == EN_THINK_OMITTED_NOTE, out
    assert out.count("英文") == 1


def test_chinese_run_never_gets_english_note():
    sieve = ThinkJargonSieve()
    out = sieve.feed("用户问的是国家级项目数量，") + sieve.finish()
    assert EN_THINK_OMITTED_NOTE not in out
    assert "国家级项目数量" in out


# --------------------------------------------------------------------------
# 4. 提示词与出口同口径（两头一起改）
# --------------------------------------------------------------------------

def test_deep_think_prompt_requires_chinese_and_forbids_backend_details():
    rule = builder._DEEP_THINK_RULE
    assert "简体中文" in rule
    assert "不得整段用英文推理" in rule
    for bad in ("接口名", "工具名", "参数名", "URL", "字段名"):
        assert bad in rule, f"提示词缺「不得复述{bad}」"
