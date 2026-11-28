# -*- coding: utf-8 -*-
"""正文通道 DSML 工具调用块不得泄漏（2026-11-28「数据返回格式问题」真机原文回归）。

与 test_dsml_sieve.py 的分工：
  * 那边测**思维链**通道的逐标记筛（只删标记、不吞正文，刻意保留可读参数值）；
  * 这边测**正文**通道：模型把整段调用写进 content 时，必须尽早 suppress 并
    整块删掉（连参数值 10 / URL / 查询词一起），否则用户看到的就是一屏
    `<｜｜DSML｜｜ ...>` 加碎片，而不是回答。

真机 SSE 原文（message.delta 聚合约 479 字，整段无自然语言）：
    <｜｜DSML｜｜ calls> ... </｜｜DSML｜｜ calls>
"""
from __future__ import annotations

from aios_ai.graph.dsml_sieve import strip_dsml
from aios_ai.graph.nodes import (
    _CALL_TEXT_SIG_RE,
    _drop_dsml_blocks,
    _strip_call_text,
)

# 真机形态：全角双竖线、DSML 作命名空间前缀、参数值夹在开合标记之间
REAL_BODY = (
    "\n\n<｜｜DSML｜｜ calls>\n"
    '<｜｜DSML｜｜ invoke name="web_search">\n'
    '<｜｜DSML｜｜ parameter name="count" string="false">10</｜｜DSML｜｜ parameter>\n'
    '<｜｜DSML｜｜ parameter name="query" string="true">'
    'site:ihchina.cn 国家级文化生态保护区</｜｜DSML｜｜ parameter>\n'
    "</｜｜DSML｜｜ invoke>\n"
    "</｜｜DSML｜｜ calls>"
)


def test_body_hits_call_text_signature():
    """流式第一道闸：见到这段正文必须尽早 suppress，不能逐片推给用户。"""
    assert _CALL_TEXT_SIG_RE.search(REAL_BODY), "DSML 正文没命中调用文本判据"
    assert _CALL_TEXT_SIG_RE.search("<｜｜DSML｜｜ calls>")
    # 空格变体同样命中
    assert _CALL_TEXT_SIG_RE.search("<| DSML | | calls>")


def test_drop_dsml_blocks_removes_parameters_too():
    """整块删：不能只删标记而留下 10 / URL / 查询词这些碎片。"""
    out = _drop_dsml_blocks(REAL_BODY)
    assert "DSML" not in out.upper()
    assert "invoke" not in out and "parameter" not in out and "calls" not in out
    assert "10" not in out
    assert "ihchina" not in out and "国家级文化生态保护区" not in out
    assert out.strip() == ""


def test_drop_dsml_blocks_keeps_surrounding_prose():
    raw = "我先查一下资料。" + REAL_BODY + "以上是汇总结果。"
    out = _drop_dsml_blocks(raw)
    assert "我先查一下资料。" in out and "以上是汇总结果。" in out
    assert "DSML" not in out.upper() and "ihchina" not in out
    # 块前的 \n\n 属于块外文字，按「其余文字原样保留」口径保留；最终回答还会经
    # _strip_call_text 的 strip 收口，不会给用户留下多余空行（见 test_full_pipeline_real_body）。
    assert out.replace("\n", "") == "我先查一下资料。以上是汇总结果。"


def test_strip_call_text_cleans_real_body():
    out = _strip_call_text(REAL_BODY)
    assert "DSML" not in out.upper()
    assert "ihchina" not in out and "10" not in out
    assert out == ""


def test_full_pipeline_real_body():
    """与 nodes.py 流式收口 / 非流式分支同口径的三步清理。"""
    out = strip_dsml(_drop_dsml_blocks(_strip_call_text(REAL_BODY)))
    assert out == ""


def test_normal_html_and_code_untouched():
    """安全边界：正常 HTML / 代码块 / 比较符一个字都不能被吃掉。"""
    raw = '示例：<div class="x">内容</div>\n```python\nprint(1)\n```\n若 a < b 则成立。'
    assert _drop_dsml_blocks(raw) == raw
    assert strip_dsml(raw) == raw
    assert _strip_call_text(raw) == raw


def test_spaced_variant_block_also_dropped():
    """二次截图的空格变体走同一判据，整块（含参数值）一起删。"""
    raw = (
        '<| DSML | | calls>\n'
        '<| DSML | | parameter name="query" string="true">四川非遗 项目数'
        '</| DSML | | parameter>\n'
        '</| DSML | | calls>'
    )
    out = _drop_dsml_blocks(raw)
    assert "DSML" not in out.upper() and "四川非遗 项目数" not in out


def test_unpaired_markers_fall_back_to_strip_dsml():
    """只有游离标记、没有成对闭合时，整块删除不动手，逐标记兜底必须清干净。"""
    raw = '我先<|DSML|>查一下<|invoke name="x">资料。'
    out = strip_dsml(_drop_dsml_blocks(raw))
    assert "DSML" not in out.upper() and "invoke" not in out
    assert out == "我先查一下资料。"


def test_trailing_half_token_cleaned_by_strip_dsml():
    out = strip_dsml("推理到这里就断了<｜｜DSML｜｜ cal")
    assert "DSML" not in out.upper()
    assert out == "推理到这里就断了"
