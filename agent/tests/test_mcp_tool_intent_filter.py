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
