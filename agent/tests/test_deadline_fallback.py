# -*- coding: utf-8 -*-
"""时限到点 + 正文零产出 + 快模型救援也失败时的兜底（2026-12-11 用户要求）。

生产真机（run_20261211001529_269157）：深度模式 74s 到硬上限，正文零产出，
兜底文案只有一句「本次思考已达到时限，没有产出可用内容。请重试，或改用快速模式。」
—— 可工具数据其实已经取到了，用户等了一分多钟只拿到一句道歉。

本模块测的是**兜底摘要器**：`nodes._tool_digest_markdown(messages, mode_label)`。
它只在「已有关键词/工具结果」时产出内容，拿不到就返回空串 ⇒ 调用方仍走原来的道歉文案。

硬约束：
  · **不编造**：表格里每个字都必须来自工具真实返回的字段，不得推算/估算/补全；
  · **不外泄内部口径**：不出现工具名、字段名、JSON 报文；
  · **解析不了就退化**：只报「已取到 N 个工具结果」，绝不把原始 JSON 甩给用户。
"""
from __future__ import annotations

import json

from aios_ai.graph.nodes import _tool_digest_markdown


def _tool_msg(name: str, data, ok: bool = True, error: str | None = None) -> dict:
    return {
        "role": "tool",
        "tool_call_id": f"call_{name}",
        "content": json.dumps({"ok": ok, "data": data, "error": error}, ensure_ascii=False),
    }


def test_results_list_is_rendered_as_table():
    """data.results 是 list[dict] ⇒ 渲染成表格，字段逐字来自工具。"""
    msgs = [_tool_msg("t1", {
        "ok": True, "tool": "x", "mode": "api",
        "results": [
            {"市州": "阿坝州", "工坊数": 36},
            {"市州": "南充市", "工坊数": 32},
        ],
        "sources": [], "warnings": [],
    })]
    out = _tool_digest_markdown(msgs, "深度模式")
    assert "| 市州 | 工坊数 |" in out, out
    assert "| 阿坝州 | 36 |" in out, out
    assert "深度模式" in out, out
    # 不外泄内部口径
    assert "tool" not in out and "results" not in out, out


def test_top_level_list_of_dicts_is_rendered():
    """data 本身是 list[dict]（有的工具直接返回数组）⇒ 同样渲染成表。"""
    msgs = [_tool_msg("t1", [{"名称": "羌年", "级别": "国家级"}])]
    out = _tool_digest_markdown(msgs, "快速模式")
    assert "| 名称 | 级别 |" in out, out
    assert "羌年" in out, out


def test_rows_are_capped():
    """行数有上限 —— 兜底是「让用户看到取到了什么」，不是把全量倒出来。"""
    rows = [{"市州": f"市{i}", "数量": i} for i in range(50)]
    out = _tool_digest_markdown([_tool_msg("t1", {"results": rows})], "深度模式")
    body = [ln for ln in out.split("\n") if ln.startswith("| 市")]
    assert len(body) <= 12, f"行数没封顶：{len(body)}"
    assert "共 50 条" in out, out


def test_columns_are_capped():
    """列数有上限 —— 宽表在手机端会横向溢出，且兜底不该是全字段 dump。"""
    row = {f"列{i}": i for i in range(20)}
    out = _tool_digest_markdown([_tool_msg("t1", {"results": [row]})], "深度模式")
    head = next(ln for ln in out.split("\n") if ln.startswith("| 列"))
    assert head.count("|") <= 8, f"列数没封顶：{head}"


def test_failed_tool_results_are_ignored():
    """ok=False 的工具结果不算「已取到数据」—— 那只是失败回注。"""
    msgs = [
        _tool_msg("t1", None, ok=False, error="数据源暂时不可用"),
        _tool_msg("t2", {"results": [{"市州": "成都市", "数量": 32}]}),
    ]
    out = _tool_digest_markdown(msgs, "深度模式")
    assert "成都市" in out, out
    assert "数据源暂时不可用" not in out, out


def test_unparsable_shape_degrades_to_count_only():
    """形态不认（既不是 list[dict] 也不是 dict.results）⇒ 只报条数，绝不甩原始 JSON。"""
    msgs = [_tool_msg("t1", {"blob": "x" * 50, "nested": {"a": {"b": 1}}})]
    out = _tool_digest_markdown(msgs, "深度模式")
    assert out, "至少要说明已取到结果"
    assert "blob" not in out and "nested" not in out, out
    assert "{" not in out, out


def test_no_usable_tool_results_returns_empty():
    """没有任何可用工具结果 ⇒ 返回空串，调用方仍走原来的道歉文案。"""
    assert _tool_digest_markdown([], "深度模式") == ""
    assert _tool_digest_markdown([_tool_msg("t1", None, ok=False, error="失败")], "深度模式") == ""
    assert _tool_digest_markdown([{"role": "user", "content": "你好"}], "深度模式") == ""
    assert _tool_digest_markdown([_tool_msg("t1", {"results": []})], "深度模式") == ""


def test_broken_json_content_is_skipped():
    """tool content 不是合法 JSON ⇒ 跳过该条，不得让兜底本身抛异常。"""
    msgs = [
        {"role": "tool", "tool_call_id": "c1", "content": "not json at all"},
        _tool_msg("t2", {"results": [{"市州": "泸州市", "数量": 28}]}),
    ]
    out = _tool_digest_markdown(msgs, "深度模式")
    assert "泸州市" in out, out


def test_numbers_are_never_invented():
    """★ 不编造：表格里的数字必须逐字来自工具返回，兜底不做任何推算。"""
    msgs = [_tool_msg("t1", {"results": [{"市州": "阿坝州", "工坊数": 36}]})]
    out = _tool_digest_markdown(msgs, "深度模式")
    assert "36" in out, out
    # 不该出现任何工具没返回的数字（合计、占比、排名等）
    assert "合计" not in out and "占比" not in out and "%" not in out, out


# —— 2026-12-11 真实工具返回形态（临时 dump 抓到的，单测原先没覆盖）——

# 真实 `heritage_workshop_query` 返回的 results 元素是**三层**结构，
# 且列名是内部字段名（英文 snake_case）—— 直接渲染会把内部口径甩给用户。
_REAL_SCFY_ROW = {
    "kind": "countAndCategory/pieChartList",
    "fields": {"num": 2, "project_type": "传统体育、游艺、杂技"},
    "source": {"kind": "scfy", "label": "四川非遗数据库（scfy）"},
}
_REAL_SCFY_SUMMARY_ROW = {
    "kind": "countAndCategorySummary",
    "fields": {"notice": "stores 是**店铺数**（电商/线下店铺口径）……", "stores": 532},
    "source": {"kind": "scfy", "label": "四川非遗数据库（scfy）"},
}


def test_real_three_level_rows_never_leak_internal_keys():
    """★ 真实形态：行是 {kind, fields, source} 三层，fields 里才是业务值。

    首版实现把整行当扁平行 ⇒ 渲染出 `| kind | fields | source |`，
    用户直接看到 `countAndCategory/pieChartList` 这种内部标识。
    """
    msgs = [_tool_msg("t1", {"results": [_REAL_SCFY_ROW, _REAL_SCFY_SUMMARY_ROW]})]
    out = _tool_digest_markdown(msgs, "深度模式")
    for leak in ("kind", "fields", "source", "countAndCategory",
                 "scfy", "num", "project_type", "notice", "stores"):
        assert leak not in out, f"泄漏内部口径 {leak!r}：\n{out}"


def test_real_three_level_rows_degrade_to_count_not_raw_table():
    """列名是英文内部字段名（num / project_type）⇒ 不渲染表格，只报条数。

    宁可只告诉用户「数据已取到」，也不把内部字段名当表头甩出去。
    """
    msgs = [_tool_msg("t1", {"results": [_REAL_SCFY_ROW, _REAL_SCFY_SUMMARY_ROW]})]
    out = _tool_digest_markdown(msgs, "深度模式")
    assert "|" not in out, out
    # 报**数据条数**（2 行），不是「几个工具结果」—— 前者对用户有意义
    assert "已取到 2 条数据" in out, out


def test_fields_layer_is_flattened_for_chinese_columns():
    """fields 里是**中文**列名 ⇒ 展平后可以安全渲染成表。"""
    msgs = [_tool_msg("t1", {"results": [
        {"kind": "x", "fields": {"市州": "阿坝州", "工坊数": 36},
         "source": {"kind": "scfy", "label": "四川非遗数据库（scfy）"}},
    ]})]
    out = _tool_digest_markdown(msgs, "深度模式")
    assert "| 市州 | 工坊数 |" in out, out
    assert "| 阿坝州 | 36 |" in out, out
    assert "kind" not in out and "scfy" not in out, out


def test_mixed_chinese_and_english_columns_are_rejected():
    """一行里混了中文业务列和英文内部列 ⇒ 整表不渲染（不挑着渲染，避免半真半假）。"""
    msgs = [_tool_msg("t1", {"results": [{"市州": "阿坝州", "num": 36}]})]
    out = _tool_digest_markdown(msgs, "深度模式")
    assert "|" not in out, out
    assert "num" not in out, out


def test_internal_keys_are_dropped_even_when_row_is_flat():
    """扁平行里出现内部键（tool/mode/query/ok/warnings）⇒ 一律不进表头。"""
    msgs = [_tool_msg("t1", [{"市州": "阿坝州", "tool": "x", "mode": "api",
                               "query": {"a": 1}, "warnings": ["w"]}])]
    out = _tool_digest_markdown(msgs, "深度模式")
    for leak in ("tool", "mode", "query", "warnings"):
        assert leak not in out, f"泄漏 {leak!r}：\n{out}"
