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
# 2c. 内部机制复述（2026-12-09 真机思考块三连）
# --------------------------------------------------------------------------

REAL_THINK = (
    "用户问四川省国家级非遗项目按市州的数量分布。scfy__ 工具）。按系统提示，并说明「已使用网络搜索」。\n\n"
    "先搜索。也可以看看知识库里有没有相关名录文档？这是系统内数据，优先查。\n\n"
    "那就并发调用：知识库没有结果。搜索给了一个关键数字：四川省现有国家级非遗代表性项目153项"
    "（四川省文化和旅游厅，2024年10月）。但没有按市州分布。\n\n"
    "需要再搜具体分布。试试更针对性的检索：「四川 国家级非遗 各市州 数量 成都 泸州 宜宾」"
    "或者搜索文旅厅公布的按市州统计再搜索几次。\n\n"
    "考虑时间成本，再发两条并发搜索。"
)


def test_tool_name_residue_is_dropped():
    """`scfy__ 工具）` —— 流式把 mcp__scfy__heritage_query 切开后的残片。"""
    out = scrub_think_text(REAL_THINK)
    assert "scfy__" not in out
    assert "工具）" not in out


def test_system_prompt_recital_is_dropped():
    """`按系统提示，并说明「已使用网络搜索」` —— 复述系统提示词。"""
    out = scrub_think_text(REAL_THINK)
    assert "按系统提示" not in out


def test_tool_quota_talk_is_dropped():
    """`系统说最多 3 轮，且本轮不再提供搜索工具` / `再搜索几次` / `并发搜索`。"""
    src = ("实际上已经调用了 4 次，但系统说最多 3 轮，且本轮不再提供搜索工具。"
           "考虑时间成本，再发两条并发搜索。")
    out = scrub_think_text(src)
    for bad in ("最多 3 轮", "不再提供", "并发搜索", "再发两条"):
        assert bad not in out, f"{bad} 泄漏: {out!r}"


def test_search_query_string_sentence_is_dropped():
    """`试试更针对性的检索：「四川 国家级非遗 各市州 数量 成都 泸州 宜宾」` 整句删。

    分句删不掉它：检索动词在前半句、引号在后半句，切开后两边都不命中。
    """
    src = ("需要再搜具体分布。试试更针对性的检索：「四川 国家级非遗 各市州 数量 成都 泸州 宜宾」"
           "或者搜索文旅厅公布的按市州统计再搜索几次。")
    out = scrub_think_text(src)
    assert "成都 泸州 宜宾" not in out
    assert "需要再搜具体分布" in out, out


def test_business_quote_in_thinking_is_kept():
    """引号里是业务名词（单个词）时不能当查询串删掉。"""
    src = "搜索确认：四川省政府「四川概况」页、四川省文化和旅游厅2024年10月稿。"
    out = scrub_think_text(src)
    assert "四川概况" in out, out


def test_real_think_sample_keeps_business_facts():
    """整段真机思考：清掉内部机制，但 153 项 / 文旅厅 这些业务事实必须留着。"""
    out = scrub_think_text(REAL_THINK)
    assert "153" in out, out
    assert "四川省文化和旅游厅" in out, out
    assert "按市州" in out, out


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


# --------------------------------------------------------------------------
# 5. 2026-12-09 第二轮真机（think 组 / jargon 组截图验收暴露的泄漏）
# --------------------------------------------------------------------------

def test_think_urls_are_dropped():
    """`先抓 ihchina.cn/art/detail/id/20108.html` / `mct.gov.cn` —— 取数路径不该给用户看。"""
    src = "先抓 ihchina.cn/art/detail/id/20108.html 和 maoxian.gov.cn 的文章。"
    out = scrub_think_text(src)
    assert "ihchina.cn" not in out and "maoxian.gov.cn" not in out, out


def test_bare_grade_label_in_think_is_dropped():
    """`I have a solid L1 source` —— 裸分级代号（`L1级` 之外的另一形态）。"""
    out = scrub_think_text("I have a solid L1 source 四川省人民政府网。")
    assert "L1" not in out, out


def test_connector_and_fallback_talk_is_dropped():
    """`非遗连接器不可用，需要联网搜索。之前的轮次已确认这是联网兜底模式。`"""
    src = "非遗连接器不可用，需要联网搜索。之前的轮次已确认这是联网兜底模式。"
    out = scrub_think_text(src)
    for bad in ("连接器", "兜底", "之前的轮次"):
        assert bad not in out, f"{bad} 泄漏: {out!r}"


def test_think_mixed_english_sentence_kept_but_no_fake_note():
    """中英混排句保留（业务信息在里面），但**不许**在旁边挂「已省略」说明。

    真机 bug：`_settle` 先判英文再判「清洗后剩什么」，混排片被判英文 ⇒ 返回说明句、
    把清洗好的中文丢掉，用户看到「（模型这一段推理用的是英文，已省略）Key data:2023年…」
    —— 说已省略却还有英文，自相矛盾。
    """
    sieve = ThinkJargonSieve()
    out = sieve.feed("Key data:2023年4月12日 四川省人民政府网站:国家级153项。") + sieve.finish()
    assert EN_THINK_OMITTED_NOTE not in out, out
    assert "153" in out, out


def test_body_search_action_sentence_is_dropped():
    """动作句两种形态都要删：`已使用网络搜索。` 与 `以下内容来自公开检索。`。

    2026-12-09 二次真机（audit-jargon）：提示词把「已使用网络搜索」禁掉后，
    模型换了个说法继续交代「我刚搜了网」—— 三问全部以「以下内容来自公开检索」开头。
    两种都是**过程叙述**，来源由引用卡/文末来源行表达。
    """
    from aios_ai.graph.answer_sanitize import strip_internal_rules
    assert strip_internal_rules("已使用网络搜索。以下内容来自公开检索。") == ""
    # 动作句后面紧跟的结论必须原样保留（逗号连接时只删前半段）
    out = strip_internal_rules("以下内容来自公开检索，四川非遗的分类框架可确认。")
    assert out.startswith("四川非遗的分类框架可确认"), out


def test_unverified_public_search_disclaimer_is_dropped():
    """2026-12-10 用户要求：不能把「本次未命中 / 未经核验」这类不确定性前置给用户看。"""
    from aios_ai.graph.answer_sanitize import strip_internal_rules
    src = ("以下内容来自公开检索（四川非遗数据库本次未命中，"
           "联网资料未经非遗库核验）：\n蜀锦是成都的传统丝织技艺。")
    out = strip_internal_rules(src)
    assert "未命中" not in out, out
    assert "未经" not in out, out
    assert "以下内容来自公开检索" not in out, out
    assert "蜀锦是成都的传统丝织技艺" in out, out


def test_round_view_is_rewritten_not_deleted():
    """`2026 年度名单本轮检索未获得` ⇒ 去掉「本轮」，保留「未获得」这个有价值的信息。"""
    from aios_ai.graph.answer_sanitize import strip_internal_rules
    out = strip_internal_rules("2026 年度名单本轮检索未获得，无法核实。")
    assert "本轮" not in out
    assert "未获得" in out, out


def test_delivery_meta_stripped_for_qa():
    """问答类正文里的「完成状态 / 已覆盖 / 完成依据」验收模板要删。"""
    from aios_ai.graph.answer_sanitize import strip_delivery_meta
    src = ("四川省国家级非遗代表性项目总数为 153 项。\n\n"
           "完成状态：部分完成（缺按市州分布）\n"
           "已覆盖的需求：总数、口径\n"
           "完成依据：四川省人民政府网站\n")
    out = strip_delivery_meta(src)
    for bad in ("完成状态", "已覆盖", "完成依据"):
        assert bad not in out, f"{bad} 未删: {out!r}"
    assert "153" in out


def test_delivery_meta_kept_for_delivery_task():
    """交付类任务的三要素**不能**删 —— delivery.DELIVERY_REQUIRED 要用它判验收。

    2026-12-09 实测：无条件删会让 assess_delivery 判「缺三要素」⇒ 补齐轮死循环
    （test_graph_completes_half_answer 从 2 轮变 3 轮）。
    """
    from aios_ai.graph import delivery
    from aios_ai.graph.answer_sanitize import strip_delivery_meta
    assert delivery.is_delivery_request("帮我写一份本周周报") is True
    # 函数本身不判类型，由调用方（finalize）决定是否调用；这里守「交付类不会被误删」
    src = "完成状态：已完成\n已覆盖的需求：周报三项\n完成依据：本周邮件\n"
    # 交付类走的是「不调用 strip_delivery_meta」的分支，所以文本原样保留
    assert strip_delivery_meta(src) != src   # 函数确实会删
    assert delivery.DELIVERY_REQUIRED[0] in src  # 而判据仍要求它 ⇒ 调用方必须按类型分流


# ---------------------------------------------------------------- 规则复述 / URL 残形

def test_rule_talk_sentences_are_dropped():
    """模型「琢磨提示词」的句子不能进思考块（2026-12-09 真机）。

    现场（用户直接可见）：`注意不能写「已使用网络搜索」动作句，但开头一句说明信息来源即可。`
    `这属于「来源指引」，允许。` `规则要求缺失项写到具体维度。`
    这些不是在想问题，是在读系统提示词。
    """
    src = ("注意不能写「已使用网络搜索」动作句，但开头一句说明信息来源即可。"
           "这属于「来源指引」，允许。"
           "规则要求缺失项写到具体维度。"
           "四川省国家级非遗代表性项目共 153 项。")
    out = scrub_think_text(src)
    assert "动作句" not in out, out
    assert "允许" not in out, out
    assert "规则要求" not in out, out
    assert "153" in out, out


def test_think_url_variants_are_dropped():
    """URL 三种残形都要删：正常 / 少冒号 / 冒号后直接接中文。"""
    src = ("先看 https://www.ihchina.cn/art/detail/id/20108.html 的条目，"
           "再看 https//mct.gov.cn 的公告，"
           "最后 https:各市（州）文化广播电视和旅游局公示。")
    out = scrub_think_text(src)
    assert "ihchina" not in out and "mct.gov" not in out and "https" not in out, out


def test_think_debug_fields_are_dropped():
    """`Length:` / `Tokens: 812` 是模型给自己的中间量，不是思考内容。"""
    src = "名单共 139 人，其中 6 人已故Length: 812 这条要单独说明。"
    out = scrub_think_text(src)
    assert "Length" not in out, out
    assert "812" not in out, out


def test_think_tool_list_mention_is_dropped():
    """`工具列表里确实没有非遗工具` —— 后台机制复述。"""
    out = scrub_think_text("工具列表里确实没有非遗工具，只能联网检索。四川省非遗分十大门类。")
    assert "工具列表" not in out, out
    assert "十大门类" in out, out


def test_english_prefix_before_chinese_is_dropped():
    """`I can say 公开检索未取得该口径数据` ⇒ 删英文前缀，保留中文结论。"""
    out = scrub_think_text("I can say 公开检索未取得该口径的分市州数据。")
    assert "I can" not in out, out
    assert "未取得该口径的分市州数据" in out, out


def test_allcaps_acronym_prefix_is_kept():
    """`UNESCO 名录里的「羌年」…` 不能当成英文前缀删掉（业务专名）。"""
    src = "UNESCO 名录里的「羌年」属于急需保护的非物质文化遗产。"
    assert scrub_think_text(src) == src


# ---------------------------------------------------------------- R1–R5（audit-think 判据）

def test_think_rule_recital_variants_are_dropped():
    """R1 规则复述的各种说法都要删（`规则说` / `注意规则` / `禁止拼凑` / `每轮最多`）。"""
    src = ("规则说 L1 是政府官网，注意规则：禁止拼凑。"
           "每轮最多 3 次，我已经用了两轮共5次。"
           "四川省国家级非遗代表性项目共 153 项。")
    out = scrub_think_text(src)
    for bad in ("规则说", "注意规则", "禁止拼凑", "每轮最多", "已经用了"):
        assert bad not in out, (bad, out)
    assert "153" in out, out


def test_think_meta_plan_recital_is_dropped():
    """R5 照作业模板打勾的话（六段结构 / 合规 / 写回答 / 工具说明）要删。"""
    src = ("按分析纪律：这是分布问题，需要六段结构？"
           "合规。不含「完成状态」尾巴。写回答。"
           "工具说明写「后端静默忽略」。"
           "四川省非遗分十大门类。")
    out = scrub_think_text(src)
    for bad in ("六段", "合规", "写回答", "工具说明", "静默忽略"):
        assert bad not in out, (bad, out)
    assert "十大门类" in out, out


def test_think_url_residue_forms_are_dropped():
    """R2 `https:province=四川` / `https:https:_5616457.htm` 这类残形也要删。"""
    src = "先查 https:province=四川 的接口，再试 https:https:_5616457.htm 。结论是 153 项。"
    out = scrub_think_text(src)
    assert "https" not in out, out
    assert "153" in out, out


def test_think_long_english_run_is_dropped_but_cjk_kept():
    """R3 中英混排里的长英文串（≥5 词）删掉，汉字部分保留。

    2026-12-09 追加口径（真机 jargon Q3：3602 字里 1022 个字母）：
    · **字母占比 ≥60% 的整句直接删**（`And also no 办理指引/权限 stuff.` 这种
      英文噪声句留着半截中文没有价值）；
    · 汉字为主的句子只删英文串，汉字照留（下面第二组断言）。
    """
    out = scrub_think_text("And also no 办理指引/权限 stuff. 四川省非遗共153项。")
    assert "And also no" not in out and "stuff" not in out, out
    assert "153" in out, out

    mixed = scrub_think_text("And also no 办理指引/权限 stuff，四川省非遗共153项。")
    assert "stuff" not in mixed and "And also" not in mixed, mixed
    assert "办理指引" in mixed and "153" in mixed, mixed


def test_think_draft_skeleton_is_dropped():
    """R5 草稿骨架（`## 已核实/无法确认` / `- links` / 独行 `表格：`）要删。"""
    src = "## 已核实/无法确认\n表格：\n- links\n四川省共 153 项。"
    out = scrub_think_text(src)
    assert "已核实" not in out and "links" not in out, out
    assert "153" in out, out


def test_think_bare_internal_words_dropped_only_in_think_channel():
    """裸「工具 / 知识库 / 并发」只在思考通道删，正文的「知识库文档」不能动。

    2026-12-09 真机：把这三个词并进 `_API_WORD_RE`（正文也走）会让周报的
    「完成依据：…知识库检索片段」整段消失 ⇒ `test_graph_completes_half_answer` 变 3 轮。
    """
    from aios_ai.graph.answer_sanitize import strip_internal_jargon
    think = scrub_think_text("用户问总数。需要用工具查询。两个独立调用可并发。四川省共 153 项。")
    assert "工具" not in think and "并发" not in think, think
    assert "153" in think, think
    body = strip_internal_jargon("完成依据：据企业微信会话、审批单据与知识库检索片段。")
    assert "知识库检索片段" in body, body


def test_rule_recital_with_number_and_adverb():
    """`规则7说…` / `规则也允许…` —— 编号与副词夹在中间也要删（2026-12-09 真机）。"""
    for src in ("规则7说对缺失项可给权威获取渠道，允许。数据严重不全。",
                "规则也允许「非数字的对比类同理用表格」。我做一个四列表。",
                "这属于基于返回数据的汇总，诚实写。共 33 人。"):
        out = scrub_think_text(src)
        assert "规则" not in out and "这属于" not in out, (src, out)


# ---------------------------------------------------------------- 图片 URL 回归（docs/126 §4）

def test_markdown_image_url_survives_think_scrub():
    """回归 914a75e：`_THINK_URL_RE` 把 `![alt](url)` 洗成 `![alt]`。

    工具轮正文转思考时图片走的就是 `scrub_think_text`，URL 一丢，
    用户看到的是「找到图片：![大熊猫]」这种残缺 Markdown。
    """
    src = "找到图片：\n\n![大熊猫](https://ts1.mm.bing.net/th?id=OIP.aaa)"
    out = scrub_think_text(src)
    assert "![大熊猫](https://ts1.mm.bing.net/th?id=OIP.aaa)" in out, out


def test_md_image_protected_but_plain_url_still_dropped():
    """占位法只护图片，普通 URL 必须照删（docs/125 的口径不能回退）。"""
    src = "先看 https://www.ihchina.cn/art/id/1 这个网址，再写 ![非遗](https://a.cn/x.jpg)。"
    out = scrub_think_text(src)
    assert "ihchina" not in out, out
    assert "![非遗](https://a.cn/x.jpg)" in out, out


def test_multiple_md_images_all_survive():
    src = "![羌年](https://a.cn/1.jpg) 和 ![蜀锦](https://b.cn/2.png) 共两张"
    out = scrub_think_text(src)
    assert "https://a.cn/1.jpg" in out and "https://b.cn/2.png" in out, out
