# -*- coding: utf-8 -*-
"""DSML 工具调用标记不得泄漏进「思考过程」（2026-11-28 用户截图回归）。

现象：豆包/DeepSeek 把工具调用写成 DSML 标记塞进 reasoning_content，
think.delta 原样透传 ⇒ 前端「思考过程」里出现 <|DSM|> 乱码。

判据：
  S1 strip_dsml 清掉完整块 + 游离 token 的**标记**，保留真推理文字；
  S2 正常推理（含 < 比较符、全角竖线）不被误删；
  S3 DsmlThinkSieve 流式跨片：标记就地消失、块外文字照常逐片透传（不再整段吞块）；
  S4 空格变体（2026-11-28 二次截图 `<| DSML | | calls>`）同样清掉；
  S5 安全边界：标记后的正常文字绝不被误吞（旧状态机曾把「文字<|invoke|>结束」吞成空）。

  ⚠ 设计取舍：只删标记、**不吞标记间的参数值文字**（如查询词）。误删用户要看的
  推理内容比留下可读的查询词更糟；这类文字本身不是乱码。
"""
from __future__ import annotations

from aios_ai.graph.dsml_sieve import DsmlThinkSieve, strip_dsml

# 截图里的形态（半角 | + 全角 ｜ 两种都要覆盖）
DSML_SAMPLE = (
    '<|DSML|>\n'
    '<|calls|>\n'
    '<|invoke| name="web_search">\n'
    '<|parameter| name="count"|string>10</|parameter|>\n'
    '<|parameter| name="query"|string>江苏2027年度考试录用公务员公告 报名时间</|parameter|>\n'
    '<|/invoke|>\n'
    '<|/calls|>\n'
    '<|/DSML|>'
)
REASON = "用户想查省考信息，我需要联网搜索。先搜公告，再核对报名时间。"


def test_strip_full_block():
    out = strip_dsml(REASON + "\n" + DSML_SAMPLE + "\n然后汇总结果。")
    assert "DSML" not in out and "invoke" not in out and "parameter" not in out
    assert "用户想查省考信息" in out and "然后汇总结果。" in out
    # 安全边界：查询词这类可读文字保留（不再是「整段吞块」，详见模块 docstring 取舍说明）。
    assert "江苏2027年度" in out


def test_strip_fullwidth_bar():
    raw = REASON + '<｜DSML｜><｜invoke｜ name="x"><｜/invoke｜><｜/DSML｜>收尾。'
    out = strip_dsml(raw)
    assert "DSML" not in out and "invoke" not in out
    assert out == REASON + "收尾。"


def test_keep_normal_reasoning():
    raw = "若 a < b 且 b < c，则 a < c。这是正常的比较符，不该被删。"
    assert strip_dsml(raw) == raw


def test_strip_loose_tokens():
    raw = '我先<|calls|>搜索<|/calls|>一下。'
    out = strip_dsml(raw)
    assert "calls" not in out
    assert out == "我先搜索一下。"


def test_stream_block_swallowed():
    sv = DsmlThinkSieve()
    # 把 DSML 块拆成很多片，模拟逐字流式
    pieces = [DSML_SAMPLE[i:i + 7] for i in range(0, len(DSML_SAMPLE), 7)]
    emitted = "".join(sv.feed(p) for p in pieces)
    emitted += sv.finish()
    assert "DSML" not in emitted and "invoke" not in emitted and "parameter" not in emitted
    assert "报名时间" in emitted  # 标记清掉、可读参数值保留（安全边界，见模块 docstring）


def test_stream_keeps_text_outside_block():
    sv = DsmlThinkSieve()
    parts = ["用户想查", "省考。", DSML_SAMPLE[:20]]
    emitted = "".join(sv.feed(p) for p in parts)
    emitted += sv.feed(DSML_SAMPLE[20:]) + sv.feed("然后汇总。") + sv.finish()
    assert "用户想查省考。" in emitted
    assert "然后汇总。" in emitted
    assert "DSML" not in emitted and "invoke" not in emitted


def test_stream_unclosed_block_dropped():
    sv = DsmlThinkSieve()
    emitted = sv.feed("开头。") + sv.feed(DSML_SAMPLE[:40]) + sv.finish()
    assert "开头。" in emitted
    assert "DSML" not in emitted and "invoke" not in emitted


# ---------------------------------------------------------------- 2026-11-28 二次截图：空格变体
DSML_SPACED = (
    '<| DSML | | calls>\n'
    '<| DSML | | invoke name="web_search">\n'
    '<| DSML | | parameter name="query" string="true">2026年 四川省 非物质文化遗产 项目 总数'
    '</| DSML | | parameter>\n'
    '</| DSML | | invoke>\n'
    '</| DSML | | calls>'
)


def test_strip_spaced_variant():
    """截图原样：标记名与竖线之间夹空格、斜杠在竖线前——旧正则整段漏过。"""
    out = strip_dsml(REASON + "\n" + DSML_SPACED + "\n知识库里没有检索到相关资料。")
    assert "DSML" not in out and "invoke" not in out and "parameter" not in out
    assert "用户想查省考信息" in out and "知识库里没有检索到相关资料。" in out


def test_stream_spaced_variant():
    sv = DsmlThinkSieve()
    pieces = [DSML_SPACED[i:i + 11] for i in range(0, len(DSML_SPACED), 11)]
    emitted = "".join(sv.feed(p) for p in pieces) + sv.finish()
    assert "DSML" not in emitted and "invoke" not in emitted and "parameter" not in emitted


def test_stream_never_swallows_text_after_loose_token():
    """安全边界：游离 `<|DSML|>` 之后的正文字不能被吞（旧状态机的真缺陷）。"""
    sv = DsmlThinkSieve()
    emitted = sv.feed("推理<|DSML|>文字<|invoke|>结束")
    emitted += sv.finish()
    assert "DSML" not in emitted and "invoke" not in emitted
    assert "推理" in emitted and "文字" in emitted and "结束" in emitted


def test_fullwidth_spaced_variant():
    raw = '<｜ DSML ｜ ｜ calls>' + REASON + '</｜ DSML ｜ ｜ calls>'
    out = strip_dsml(raw)
    assert "DSML" not in out and "calls" not in out
    assert REASON in out


# ------------------------------------------- 2026-11-28 第三轮：全角双竖线（真机 SSE 原文）
REAL_FULLWIDTH_BODY = (
    "\n\n<｜｜DSML｜｜ calls>\n"
    '<｜｜DSML｜｜ invoke name="web_search">\n'
    '<｜｜DSML｜｜ parameter name="count" string="false">10</｜｜DSML｜｜ parameter>\n'
    '<｜｜DSML｜｜ parameter name="query" string="true">'
    'site:ihchina.cn 国家级文化生态保护区</｜｜DSML｜｜ parameter>\n'
    "</｜｜DSML｜｜ invoke>\n"
    "</｜｜DSML｜｜ calls>"
)


def test_strip_fullwidth_double_bar_markers():
    """真机原文：全角双竖线 + DSML 前缀，三种形态一并清掉标记。"""
    out = strip_dsml(REASON + REAL_FULLWIDTH_BODY + "收尾。")
    assert "DSML" not in out.upper() and "invoke" not in out and "parameter" not in out
    assert REASON in out and "收尾。" in out
    # 思维链口径只删标记、不吞正文；正文通道的「连参数值整块删」在 nodes.py，
    # 由 test_dsml_body_blocks.py 守着（此处若断言参数值消失就是跨模块越界）。
    assert "国家级文化生态保护区" in out


def test_stream_fullwidth_double_bar():
    """逐片喂入真机原文：标记就地消失，块外文字逐片透传不丢字。"""
    sv = DsmlThinkSieve()
    pieces = [REAL_FULLWIDTH_BODY[i:i + 9] for i in range(0, len(REAL_FULLWIDTH_BODY), 9)]
    emitted = "".join(sv.feed(p) for p in pieces) + sv.finish()
    assert "DSML" not in emitted.upper() and "invoke" not in emitted
    assert "国家级文化生态保护区" in emitted


def test_strip_trailing_half_token():
    """流被截断：末尾没有 > 的半截 DSML 标记也要清掉，不能留在答案里。"""
    assert strip_dsml("推理到这里就断了<｜｜DSML｜｜ cal") == "推理到这里就断了"


def test_strip_keeps_normal_angle_tail():
    """尾部兜底不能误伤正常比较符 / HTML。"""
    assert strip_dsml("若 a < b") == "若 a < b"
    assert strip_dsml("结尾 <div") == "结尾 <div"
