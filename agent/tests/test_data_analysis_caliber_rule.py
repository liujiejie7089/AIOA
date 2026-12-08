"""严谨数据分析纪律的提示词回归（2026-12-08 用户明确要求写进系统提示词）。

用户现场问题：把评优名单当总量、只拿到少数地区就下「区域格局」结论、
给百分比不披露分母。本套锁定写入 builder.py 的口径规则不被回退，
并证明「普通问答不套六段模板」这条边界仍存在。
"""
from __future__ import annotations

from aios_ai.contracts import RunRequest, UserContext
from aios_ai.prompt import builder


def _system(text: str) -> str:
    req = RunRequest(
        run_id="r_data_caliber",
        conversation_id=1,
        text=text,
        user_context=UserContext(user_id=1, tenant_id=1),
    )
    return builder.build_messages(req)[0]["content"]


DISTRIBUTION_Q = "四川省非遗项目的类别分布和数量结构是怎样的？"


def test_data_rule_is_injected_into_system_prompt():
    system = _system(DISTRIBUTION_Q)
    assert "【数据分析纪律 · 严谨口径】" in system
    assert "你是一名严谨的数据分析助理" in system
    assert "无论数据来自业务工具、知识库、联网检索还是用户上传的表格" in system


def test_all_seven_core_principles_present():
    system = _system(DISTRIBUTION_Q)
    for marker in (
        "先定口径，再给数据",
        "设立数 / 记录数 / 评优数 / 候选数 / 抽样数",
        "不同口径的数字不得直接比较",
        "数据不完整时，明确说「不完整」",
        "基于已获取数据的局部观察",
        "荣誉名单、评优名单、示范名单不等于全量统计",
        "不是该地区该类事物的总数",
        "任何占比必须披露分母",
        "百分比必须与分母写在同一句话里",
        "禁止只给「X%」「占比 X%」「合计占 X%」让分母靠标题或上下文推断",
        "另有 Y 条未标注类别未计入",
        "必须给出合并前后的占比",
        "源数据未标注单位 / 时段 / 范围，不宜直接比较或推算",
        "必须指出矛盾并解释可能原因",
        "区分「记录数」与「主体数」",
        "应说明偏差方向而非给出精确总数",
    ):
        assert marker in system, marker


def test_six_section_answer_structure_present_and_ordered():
    system = _system(DISTRIBUTION_Q)
    sections = (
        "六个板块各用独立小标题",
        "不得合并「分布」与「类别 / 结构」",
        "一、口径说明",
        "二、总量",
        "三、分布",
        "3.2 仅有评优 / 示范 / 抽样数据的地区 / 类别",
        "3.3 明确写出「其余地区 / 类别公开数据未覆盖，无法判断其数量分布」",
        "四、类别 / 结构",
        "4.2 已归类记录的占比",
        "五、数据矛盾与局限",
        "六、结论",
        "不足以支撑什么判断",
    )
    positions = [system.index(s) for s in sections]
    assert positions == sorted(positions), sections
    assert "评优分布，非总量分布" in system


def test_all_seven_prohibitions_present():
    system = _system(DISTRIBUTION_Q)
    for marker in (
        "禁止把评优 / 示范 / 候选名单的数量写成总量或分布",
        "禁止在分母未披露时给出百分比，也禁止给出未与分母同句写明的百分比",
        "禁止把不同口径的数字放进同一张表充当同一维度而不加标注",
        "禁止用「覆盖广泛」「重心明显」「高度集中」等全称判断",
        "禁止省略「暂无数据」的地区 / 类别而不说明覆盖缺口",
        "禁止用记录数直接冒充主体数而不提示重复登记风险",
        "禁止在单位、时段、范围缺失时直接比较或推算经营 / 规模数据",
    ):
        assert marker in system, marker


def test_rule_does_not_force_template_on_plain_questions():
    """普通问答仍应简洁：规则文本自带触发条件，不得变成「每次都写六段」。"""
    system = _system("1+1 等于几？")
    assert "普通问答不套本段结构" in system
    assert "回答任何涉及「某类事物的分布、类别、数量结构」的问题时" in system


def test_rule_survives_fact_profile_and_attachments():
    """S1 事实档只回答侧裁剪；系统提示里的纪律不能被裁掉。"""
    from aios_ai.contracts import AttachmentDoc

    req = RunRequest(
        run_id="r_data_caliber_att",
        conversation_id=1,
        text=DISTRIBUTION_Q,
        user_context=UserContext(user_id=1, tenant_id=1),
        attachment_docs=[AttachmentDoc(name="统计表.xlsx", text="门类|数量\n蜀锦|3")],
    )
    system = builder.build_messages(req)[0]["content"]
    assert "【数据分析纪律 · 严谨口径】" in system
    assert "先定口径，再给数据" in system
