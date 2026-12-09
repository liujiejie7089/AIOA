# -*- coding: utf-8 -*-
"""中间轮「过程独白」不得当成正文交付（2026-12-05 真机）。

背景：提问「介绍未来5年潜力大的3个新职业」时，模型在**还要继续调工具**的中间轮
把「我需要联网搜索…让我重新搜索」写进了 content。旧实现每一轮 content 都
emit message.delta 并 append 进 content_parts，于是用户看到的回答开头是一屏
「我要去搜索了」，真正的答案被挤到后面，落库口径同样被污染。

锁四件事：
1. 独白判据本身：真独白必须判中，正常正文/结论句必须**不**误杀。
2. 开头暂扣只在「疑似独白」时发生（否则会把「你好」「世界」两片合成一片，
   破坏 message.delta 与上游分片的一对一契约 —— 2026-11-28 已踩过一次）。
3. 中间轮（带 tool_calls）的独白转进 think.delta，**不进 content_parts**。
4. 最终轮（无 tool_calls）被误杀时必须置 suppressed_body 走补齐，不能让界面空着。
"""
from __future__ import annotations

import pytest

from aios_ai.graph import nodes as N


# ---------- 1. 判据本身 ----------

PLANNING_CASES = [
    "我需要联网搜索最新权威信息，来回答关于“未来5年潜力大的3个新职业”的问题。",
    "我需要更具体地搜索关于“未来5年潜力大的新职业”的权威信息。",
    "让我重新搜索。",
    "我将换用更精准的检索词，聚焦人社部近年发布的公告",
    "我需要找到关于未来5年潜力大的新职业的具体报告或目录。",
    "我先查阅一下官方公告",
    "现在我检索一下最新的目录",
    "接下来我查询一下",
    "let me search for the latest report",
    "I need to look up the official list",
]

NOT_PLANNING_CASES = [
    "下面介绍3个新职业：第一，人工智能训练师。",
    "我们需要更多数据支撑这一结论。",
    "我需要说明的是，这三个职业并非官方排名。",
    "我需要提醒你注意风险。",
    "我为您介绍三个职业。",
    "搜索是人工智能训练师的核心技能之一。",
    "根据已检索到的权威信息，我来为您介绍。",
    "这份报告由人社部发布。",
    "",
    "   ",
]


@pytest.mark.parametrize("text", PLANNING_CASES)
def test_planning_detected(text):
    assert N._looks_like_planning(text), f"应判为过程独白：{text!r}"


@pytest.mark.parametrize("text", NOT_PLANNING_CASES)
def test_planning_not_detected(text):
    assert not N._looks_like_planning(text), f"不应误杀：{text!r}"


# ---------- 2. 开头暂扣只在疑似独白时发生 ----------

def test_planning_start_holds_only_for_first_person():
    """普通开头不得暂扣：否则分片会被攒成一片下发，打字机效果与一对一契约都坏了。"""
    assert N._PLANNING_START_RE.match("我需要")
    assert N._PLANNING_START_RE.match("让我")
    assert N._PLANNING_START_RE.match("现在我")
    assert N._PLANNING_START_RE.match("接下来我")
    assert N._PLANNING_START_RE.match("let me")
    assert N._PLANNING_START_RE.match("I need")
    # 普通回答开头一律不暂扣
    assert not N._PLANNING_START_RE.match("你好")
    assert not N._PLANNING_START_RE.match("世界")
    assert not N._PLANNING_START_RE.match("下面介绍")
    assert not N._PLANNING_START_RE.match("根据已检索到的")
    assert not N._PLANNING_START_RE.match("### 未来5年")


def test_planning_hold_is_short_enough():
    """暂扣窗口要短：太久等于让所有回答的首字都延迟。"""
    assert 8 <= N._PLANNING_HOLD <= 24
    assert N._PLANNING_HOLD < N._STREAM_HOLD


# ---------- 2b. 零正文时的回退：只回退「像答案」的段（2026-12-08 真机） ----------

RESCUABLE_CASES = [
    "蜀锦织造技艺属于传统技艺类，2006 年列入第一批国家级非物质文化遗产名录。",
    "四川省共有国家级非遗代表性项目 153 项，省级项目 1000 余项。",
]

NOT_RESCUABLE_CASES = [
    # 14 字独白尾巴：真机落库原文，比不给更误导
    "特别是按十大类别的详细统计。",
    # 过程独白（宣告即将检索）
    "我需要获取更全面的非遗项目类别分布。",
    # 悬空连词开头的半句
    "另外还有 3 个国家级项目未归类。",
    # 太短
    "共 6 项",
]


@pytest.mark.parametrize("text", RESCUABLE_CASES)
def test_rescuable_accepts_real_answers(text):
    assert N._rescuable(text), f"应允许回退：{text!r}"


@pytest.mark.parametrize("text", NOT_RESCUABLE_CASES)
def test_rescuable_rejects_fragments(text):
    assert not N._rescuable(text), f"不应回退成答案：{text!r}"


def test_zero_body_rescue_uses_rescuable_filter():
    """回退必须过 `_rescuable` 筛，不能直接取最后一段。"""
    src = _src()
    idx = src.find('if not content and state.get("dropped_mid_text")')
    assert idx > 0, "回退分支被改没了"
    seg = src[idx:idx + 900]
    assert "_rescuable" in seg, "回退未过滤碎片：模型连查多轮时会把独白尾巴当答案落库"


# ---------- 3/4. 收口行为（源码级判据，避免起真图） ----------

def _src() -> str:
    import inspect
    return inspect.getsource(N)


def test_mid_round_planning_goes_to_think_not_body():
    """中间轮独白：转 think.delta，且 round_text 置空 ⇒ 不进 content_parts。

    2026-12-09 变更：两条「转进思考过程」的出口（planning_suppressed 分支与
    `elif calls` 兜底分支）原来**裸发 round_text**，绕过了思考通道的出口清洗 ——
    真机 chunks=0 时思考块里那几行全是从这里来的，英文/接口话术原样透传。
    现在必须先过 `scrub_think_text` 再发；断言跟着改成新契约。
    """
    src = _src()
    assert "planning_suppressed" in src
    # 有 calls 时走 think.delta（经思考通道清洗）并清空 round_text
    assert src.count("scrub_think_text(round_text)") >= 2, "两条转思考路径都要过清洗"
    assert '_emit("think.delta", {"text": _vis})' in src
    assert "round_text = \"\"" in src
    # 且 append 前有 `if round_text:` 守卫（空串不进正文）
    assert "if round_text:\n            content_parts.append(round_text)" in src


def test_final_round_false_positive_is_released_not_continuation():
    """最终轮（无 calls）被误杀时，**不能**走补齐轮。

    2026-12-05 修正：最初实现是置 suppressed_body 走补齐，但补齐 2 轮仍不达标时
    finalize 会追加「【本轮回答不完整】上面的文字不得当作结果使用」，用户从头到尾
    看不到那句真实答案 —— 误杀代价远大于漏放一句独白。所以改为解除抑制并补发正文。
    """
    src = _src()
    idx = src.find("if planning_suppressed:")
    assert idx > 0
    # 按语义边界切到下一个分支；固定 1800 字符窗口会被块内新增的注释/图片保留
    # 代码挤出范围，造成「代码没变、测试却红」的假失败（2026-12-09 实测）。
    end = src.find("elif calls and round_text.strip():", idx)
    assert end > idx
    seg = src[idx:end]
    assert "planning_suppressed = False" in seg, "误杀必须解除抑制并补发正文"
    # 不得再出现「误杀 → suppressed_body」的老逻辑
    assert "suppressed_body = True" not in seg, "误杀不得走补齐轮（用户会看不到答案）"


def test_suppressed_tail_not_emitted_when_planning():
    """被压住的中间轮独白不得在收口被补发回前端（那等于抑制失效）。"""
    src = _src()
    idx = src.find("if len(round_text) > emitted")
    assert idx > 0
    tail = src[idx:idx + 400]
    assert "not planning_suppressed" in tail


# ---------- 5. 出口清洗：内部规则名 + 开头检索过程复述（2026-12-05 真机） ----------

def test_strip_internal_rules_removes_prompt_rule_names():
    from aios_ai.graph.answer_sanitize import strip_internal_rules
    out = strip_internal_rules(
        "根据规则【联网检索已达上限】，本轮已用尽3轮搜索配额，当前属于分支 C（证据不足），"
        "用 site:gov.cn 检索")
    for leaked in ("【联网检索已达上限】", "分支 C", "site:gov.cn"):
        assert leaked not in out, f"内部规则名不该外泄：{leaked}"
    assert "检索" in out  # 业务文字保留


def test_strip_process_recap_drops_leading_recap_only():
    from aios_ai.graph.answer_sanitize import strip_process_recap
    text = (
        "虽然第三次检索命中了人社部官网，但返回结果仍以机构首页为主，未直接呈现《2026年新职业目录》。\n\n"
        "根据规则【联网检索已达上限】，本轮已用尽3轮搜索配额。\n\n"
        "### 未来5年潜力最大的3个新职业\n\n"
        "| 职业名称 | 核心能力 |\n|---|---|\n| 人工智能训练师 | 数据标注 |"
    )
    out = strip_process_recap(text)
    assert "未直接呈现" not in out
    assert "已用尽3轮搜索配额" not in out
    assert out.startswith("### 未来5年潜力最大的3个新职业")
    assert "人工智能训练师" in out


def test_strip_process_recap_never_empties_and_keeps_normal_text():
    from aios_ai.graph.answer_sanitize import strip_process_recap
    normal = "人工智能训练师需求旺盛。来源：人社部公开文件。"
    assert strip_process_recap(normal) == normal
    structured = "### 未来5年潜力最大的3个新职业\n\n| 职业 | 能力 |\n|---|---|\n| AI训练师 | 标注 |"
    assert strip_process_recap(structured) == structured
    # 全部段落都像复述时不能删空
    all_recap = "检索未命中。\n\n搜索失败。"
    assert strip_process_recap(all_recap).strip() != ""


def test_nodes_applies_recap_strip_only_on_final_round():
    src = _src()
    assert "strip_internal_rules" in src and "strip_process_recap" in src
    idx = src.find("strip_internal_rules(cleaned)")
    assert idx > 0
    seg = src[idx - 300:idx + 300]
    assert "if not calls:" in seg, "只在最终交付轮剥离，避免破坏中间轮上下文一致性"
