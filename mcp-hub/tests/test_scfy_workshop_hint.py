# -*- coding: utf-8 -*-
"""工坊地图分布的出口纠偏（``_hint_workshop_map`` / ``_hint_shop_stores``）。

只测纯逻辑：不联网、不依赖 FastMCP，直接喂上游真实回包的形状。

背景（2026-12-10 用户反馈的数据错乱）：``shop_map_chart`` 一次返回 type1/type2/type3
三档**语义不同**的数据且没有任何字段说明它们是什么，模型只能自己猜用哪一档、自己加总、
自己排序 —— 三个数字互相矛盾。这里锁死「用哪一档、合计多少、怎么排」由代码决定。
"""
from __future__ import annotations

import asyncio

from mcp_hub.scfy import server


def run(coro):
    return asyncio.run(coro)


def _row(city: str, level: str, account: int) -> dict:
    return {"city": city, "level": level, "account": account}


# 上游真实回包的缩小版（2026-12-10 实测形状）：
#   type1 = 工坊按项目级别；type2 = 市州所属经济带（无数量）；type3 = 传承人按级别。
REAL_SHAPED = {
    "type1": [
        _row("成都市", "国家级", 12), _row("成都市", "省级", 5),
        _row("成都市", "市（州）级", 7), _row("成都市", "区（县）级", 8),
        _row("阿坝藏族羌族自治州", "区（县）级", 19),
        _row("阿坝藏族羌族自治州", "市（州）级", 8),
        _row("阿坝藏族羌族自治州", "省级", 2),
        _row("阿坝藏族羌族自治州", "国家级", 1),
        _row("阿坝藏族羌族自治州", "非代表性传承人", 6),   # 故意混进来一条，应被照算
        _row("崇州市", "区（县）级", 2),
        _row("南充市", "省级", 32),
    ],
    "type2": [{"city": "乐山市", "yhwd": "环成都文化旅游经济带"}],
    "type3": [
        _row("成都市", "非代表性传承人", 39),
        _row("成都市", "区（县）级", 9),
    ],
}


def test_workshop_total_is_sum_of_type1_only():
    extra = run(server._hint_workshop_map(REAL_SHAPED, {}, None))
    # 12+5+7+8 + 19+8+2+1+6 + 2 + 32 = 102
    assert extra["workshopTotal"] == 102


def test_ranking_is_descending_and_deterministic():
    extra = run(server._hint_workshop_map(REAL_SHAPED, {}, None))
    ranked = extra["workshopByCity"]
    counts = [r["count"] for r in ranked]
    assert counts == sorted(counts, reverse=True)
    # 同数量按城市名排序 ⇒ 同一份数据每次顺序完全一致
    again = run(server._hint_workshop_map(REAL_SHAPED, {}, None))
    assert [r["city"] for r in again["workshopByCity"]] == [r["city"] for r in ranked]
    assert ranked[0]["city"] == "阿坝藏族羌族自治州"      # 36
    assert ranked[1]["city"] == "南充市"                  # 32
    assert ranked[2]["city"] == "成都市"                  # 32，同数量按名字排


def test_county_level_city_is_not_ranked_as_a_prefecture():
    """崇州市在库里单独成行 —— 不能当成一个市州参与排名，但也不能悄悄丢掉。"""
    extra = run(server._hint_workshop_map(REAL_SHAPED, {}, None))
    cities = [r["city"] for r in extra["workshopByCity"]]
    assert "崇州市" not in cities
    county = extra["countyLevelCities"]
    assert county == [{"city": "崇州市", "count": 2}]
    # 合计必须包含它，否则「表内数字加起来 ≠ 正文总数」的老问题又回来了
    assert extra["workshopTotal"] == sum(r["count"] for r in extra["workshopByCity"]) \
        + sum(r["count"] for r in county)
    assert "县级市" in extra["notice"]


def test_type3_is_labelled_as_inheritors_not_workshops():
    extra = run(server._hint_workshop_map(REAL_SHAPED, {}, None))
    assert extra["inheritorTotal"] == 48          # 39 + 9
    assert "传承人" in extra["notice"]
    assert "不是工坊数" in extra["notice"]
    # type2 没有数量，notice 必须点名它不能当分布用
    assert "type2" in extra["notice"]


def test_levels_are_aggregated():
    extra = run(server._hint_workshop_map(REAL_SHAPED, {}, None))
    assert extra["workshopByLevel"]["国家级"] == 13     # 12 + 1
    assert extra["workshopByLevel"]["区（县）级"] == 29  # 8 + 19 + 2


def test_non_numeric_account_does_not_break_hint():
    data = {"type1": [{"city": "成都市", "level": "省级", "account": "abc"},
                       _row("绵阳市", "省级", 5)]}
    extra = run(server._hint_workshop_map(data, {}, None))
    assert extra["workshopTotal"] == 5
    assert extra["workshopByCity"] == [{"city": "绵阳市", "count": 5}]


def test_missing_or_empty_type1_returns_nothing():
    assert run(server._hint_workshop_map({}, {}, None)) == {}
    assert run(server._hint_workshop_map({"type1": []}, {}, None)) == {}
    assert run(server._hint_workshop_map("not a dict", {}, None)) == {}
    # 只有 type3（传承人）时也不纠偏 —— 那不是工坊口径
    assert run(server._hint_workshop_map({"type3": [_row("成都市", "省级", 1)]}, {}, None)) == {}


def test_stores_hint_marks_stores_as_shop_count():
    extra = run(server._hint_shop_stores({"stores": 58, "pieChartList": []}, {}, None))
    assert "店铺数" in extra["notice"]
    assert "不是工坊数" in extra["notice"]
    # 没有 stores 字段就不加纠偏，避免给无关回包塞说明
    assert run(server._hint_shop_stores({"pieChartList": []}, {}, None)) == {}


def test_hints_are_registered():
    assert server._POST_HINTS["shop_map_chart"] is server._hint_workshop_map
    assert server._POST_HINTS["shop_pie_and_stores"] is server._hint_shop_stores
