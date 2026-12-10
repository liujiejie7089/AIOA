from aios_ai.tools.intent_filter import (
    detect_mcp_intent,
    filter_mcp_tools_by_intent,
    mcp_connector_code,
)


def _tool(full_name: str) -> dict:
    return {"type": "function", "function": {"name": full_name,
                                              "description": "", "parameters": {}}}


def test_connector_code_parsing():
    assert mcp_connector_code(_tool("mcp__scfy__project_area_summary")) == "scfy"
    assert mcp_connector_code(_tool("mcp__qq_mail__list_messages")) == "qq_mail"
    assert mcp_connector_code(_tool("get_my_quota")) is None


def test_scfy_question_drops_mail_and_wecom_tools():
    tools = [_tool("get_my_quota"),
             _tool("mcp__scfy__project_area_summary"),
             _tool("mcp__scfy__inheritor_count_by_area"),
             _tool("mcp__qq_mail__list_messages"),
             _tool("mcp__wecom_cli__contact_search")]
    kept, hint = filter_mcp_tools_by_intent(tools, "四川非遗的省级项目有多少个？")
    names = [t["function"]["name"] for t in kept]
    assert "mcp__scfy__project_area_summary" in names
    assert "mcp__scfy__inheritor_count_by_area" not in names  # 同连接器内也按族收窄
    assert "mcp__qq_mail__list_messages" not in names
    assert "mcp__wecom_cli__contact_search" not in names
    assert "get_my_quota" in names          # 业务内置工具必须全留
    assert hint.startswith("scfy")
    assert "project" in hint


def test_unavailable_scfy_keeps_web_tools_for_fallback():
    """2026-12-08：连接器不可用时保留 web_*，由提示词约束标注来源与无法确认项。

    旧版撤掉三工具 + 提示词写「不得联网补答」，用户看到的是整段拒答；
    现在改成保留工具、hint 标 web-fallback，真正防编造靠来源标注。
    """
    tools = [_tool("web_search"), _tool("web_fetch"), _tool("web_image_search"),
             _tool("get_my_quota"), _tool("mcp__qq_mail__list_messages")]
    kept, hint = filter_mcp_tools_by_intent(tools, "泸州的国家级非遗项目有哪些",
                                            scfy_available=False)
    names = [t["function"]["name"] for t in kept]
    assert names == ["web_search", "web_fetch", "web_image_search", "get_my_quota"]
    assert "web-fallback" in hint
    assert "no-web" not in hint
    # 其它意图不受影响
    mail_kept, mail_hint = filter_mcp_tools_by_intent(tools, "查一下邮箱", scfy_available=False)
    assert "web_search" in [t["function"]["name"] for t in mail_kept]
    assert "web-fallback" not in mail_hint


def test_mail_and_wecom_keep_only_their_connector():
    tools = [_tool("mcp__scfy__a"), _tool("mcp__qq_mail__a"), _tool("mcp__wecom_cli__a")]
    mail_kept, mail_hint = filter_mcp_tools_by_intent(tools, "帮我查一下邮箱里的邮件")
    assert [mcp_connector_code(t) for t in mail_kept] == ["qq_mail"]
    assert mail_hint == "qq_mail"

    wecom_kept, wecom_hint = filter_mcp_tools_by_intent(tools, "查一下企业微信通讯录的同事")
    assert [mcp_connector_code(t) for t in wecom_kept] == ["wecom_cli"]
    assert wecom_hint == "wecom_cli"


def test_no_signal_or_aggregate_keeps_all_tools():
    tools = [_tool("mcp__scfy__a"), _tool("mcp__qq_mail__a")]
    assert filter_mcp_tools_by_intent(tools, "你好")[1] == "ALL"
    assert filter_mcp_tools_by_intent(tools, "你好")[0] == tools
    # 跨源汇总是明确的多源诉求，不能收窄（预取链要看到全部源）
    assert not detect_mcp_intent("总结本周工作")
    assert filter_mcp_tools_by_intent(tools, "总结本周工作")[0] == tools


def test_workshop_question_narrows_to_shop_family():
    """2026-12-07：旧版「工坊」不命中任何族 ⇒ 84 个工具全量入模，慢且答不准。"""
    tools = [_tool("get_my_quota"),
             _tool("mcp__scfy__shop_pie_and_stores"),
             _tool("mcp__scfy__shop_map_chart"),
             _tool("mcp__scfy__learning_facilities_num"),
             _tool("mcp__scfy__project_area_summary"),
             _tool("mcp__qq_mail__list_messages")]
    kept, hint = filter_mcp_tools_by_intent(
        tools, "四川非遗工坊的分布和类别情况怎么样？")
    names = [t["function"]["name"] for t in kept]
    assert "mcp__scfy__shop_pie_and_stores" in names
    assert "mcp__scfy__shop_map_chart" in names
    assert "mcp__scfy__learning_facilities_num" in names  # 传习设施口径也含工坊
    assert "mcp__scfy__project_area_summary" not in names
    assert "mcp__qq_mail__list_messages" not in names
    assert "get_my_quota" in names
    assert "scfy" in hint and "shop" in hint


def test_paginated_search_tools_survive_family_narrowing():
    """2026-12-10：新增 project_search / inheritor_search 必须能被现有族前缀收窄保留。

    工具名若改成 search_project 之类，收窄时会被静默丢弃 —— 模型就只剩联网编数据。
    """
    tools = [_tool("get_my_quota"),
             _tool("mcp__scfy__project_search"),
             _tool("mcp__scfy__inheritor_search"),
             _tool("mcp__scfy__shop_pie_and_stores")]

    kept, _ = filter_mcp_tools_by_intent(tools, "查一下非遗项目蜀锦")
    names = [t["function"]["name"] for t in kept]
    assert "mcp__scfy__project_search" in names
    assert "mcp__scfy__inheritor_search" not in names
    assert "mcp__scfy__shop_pie_and_stores" not in names

    kept, _ = filter_mcp_tools_by_intent(tools, "查一下传承人樊德然")
    names = [t["function"]["name"] for t in kept]
    assert "mcp__scfy__inheritor_search" in names
    assert "mcp__scfy__project_search" not in names


def test_builtin_workshop_tool_shadows_its_own_raw_sources():
    """★ 2026-12-11 真机：同一问句两次结果不同（4 市州/店铺口径/104 vs 21 市州/工坊口径/338）。

    内置 heritage_workshop_query 在场时，它四步计划用到的底层原料工具不能再交给模型：
    stores 是店铺口径、map_chart 一次回三档语义不同的数据、且这些工具的 cityName 是
    required（描述却写「不传表示全省」）⇒ 模型只能逐市州枚举，覆盖不全。
    """
    tools = [_tool("heritage_workshop_query"),
             _tool("get_my_quota"),
             _tool("mcp__scfy__shop_pie_and_stores"),
             _tool("mcp__scfy__shop_map_chart"),
             _tool("mcp__scfy__shop_area_map_chart"),
             _tool("mcp__scfy__shop_category_sum"),
             _tool("mcp__scfy__shop_table"),
             _tool("mcp__scfy__shop_bar_chart"),
             _tool("mcp__scfy__shop_detail"),
             _tool("mcp__scfy__learning_facilities_num")]
    kept, hint = filter_mcp_tools_by_intent(tools, "四川非遗工坊的市州分布")
    names = [t["function"]["name"] for t in kept]
    # 五个原料工具全部屏蔽 —— 模型只剩内置聚合工具这一条路
    for raw in ("mcp__scfy__shop_pie_and_stores", "mcp__scfy__shop_map_chart",
                "mcp__scfy__shop_area_map_chart", "mcp__scfy__shop_category_sum",
                "mcp__scfy__shop_table"):
        assert raw not in names, raw
    # 内置工具与业务工具必须留
    assert "heritage_workshop_query" in names
    assert "get_my_quota" in names
    # 内置工具没有对应步骤的维度不能误伤，否则模型会去联网编数据
    assert "mcp__scfy__shop_bar_chart" in names
    assert "mcp__scfy__shop_detail" in names
    assert "mcp__scfy__learning_facilities_num" in names
    assert "workshop-builtin-only" in hint


def test_raw_shop_tools_survive_when_builtin_tool_absent():
    """内置工具不在工具表里时，底层原料工具必须照旧暴露 —— 那是唯一的兜底路径。"""
    tools = [_tool("get_my_quota"),
             _tool("mcp__scfy__shop_pie_and_stores"),
             _tool("mcp__scfy__shop_map_chart"),
             _tool("mcp__scfy__shop_table")]
    kept, hint = filter_mcp_tools_by_intent(tools, "四川非遗工坊的市州分布")
    names = [t["function"]["name"] for t in kept]
    assert "mcp__scfy__shop_pie_and_stores" in names
    assert "mcp__scfy__shop_map_chart" in names
    assert "mcp__scfy__shop_table" in names
    assert "workshop-builtin-only" not in hint


def test_shadow_gate_only_fires_for_shop_family_questions():
    """问传承人/项目时不该触发工坊屏蔽 —— 那些问句本来就把 shop 族整族丢掉了。"""
    tools = [_tool("heritage_workshop_query"),
             _tool("mcp__scfy__inheritor_count_by_area"),
             _tool("mcp__scfy__shop_pie_and_stores")]
    kept, hint = filter_mcp_tools_by_intent(tools, "四川非遗传承人有多少")
    names = [t["function"]["name"] for t in kept]
    assert "mcp__scfy__inheritor_count_by_area" in names
    assert "mcp__scfy__shop_pie_and_stores" not in names
    assert "workshop-builtin-only" not in hint


def test_cultural_eco_reserve_question_is_recognized_as_scfy():
    """旧版 detect_mcp_intent 对「文化生态保护区」返回空集 ⇒ 全量工具 + 拒答。"""
    assert "scfy" in detect_mcp_intent("四川有哪些文化生态保护区？")
    tools = [_tool("mcp__scfy__eco_overview"), _tool("mcp__scfy__project_area_summary")]
    kept, hint = filter_mcp_tools_by_intent(tools, "四川有哪些文化生态保护区？")
    assert [t["function"]["name"] for t in kept] == ["mcp__scfy__eco_overview"]
    assert "eco" in hint


def test_concrete_heritage_entities_narrow_tools(monkeypatch):
    """2026-12-08（run_20261208150511_609711）：问「传承人是照片」「彩灯相关的」时
    detect_mcp_intent 旧版返回空集 ⇒ 111 工具全量入模 + reasoner 多轮超时。
    具体非遗实体词必须命中 scfy 域并按族二次收窄。
    """
    tools = [_tool("get_my_quota"),
             _tool("mcp__scfy__inheritor_count_by_area"),
             _tool("mcp__scfy__project_area_summary"),
             _tool("mcp__scfy__shop_pie_and_stores"),
             _tool("mcp__qq_mail__list_messages")]

    # 传承人 → inheritor 族（不含「非遗」二字也要命中）
    assert "scfy" in detect_mcp_intent("传承人是照片")
    kept, hint = filter_mcp_tools_by_intent(tools, "传承人是照片")
    names = [t["function"]["name"] for t in kept]
    assert "mcp__scfy__inheritor_count_by_area" in names
    assert "mcp__scfy__shop_pie_and_stores" not in names
    assert "mcp__qq_mail__list_messages" not in names
    assert "inheritor" in hint

    # 彩灯/灯会 → project 族（澄清答案「彩灯相关的」同样要命中）
    assert "scfy" in detect_mcp_intent("彩灯相关的")
    kept, hint = filter_mcp_tools_by_intent(tools, "彩灯相关的")
    names = [t["function"]["name"] for t in kept]
    assert "mcp__scfy__project_area_summary" in names
    assert "mcp__scfy__inheritor_count_by_area" not in names
    assert "mcp__qq_mail__list_messages" not in names
    assert "project" in hint
