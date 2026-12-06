"""回答富文本三条链路的回归（2026-11-29 线上反馈）。

现场：用户端回答里「图片没展示、图表没展示、开着思考却没思考过程」，而本地看起来正常。
定位结论（三处独立缺陷）：

1. **图片**：`user-client/index.html` 里**根本没有 `![alt](url)` 的解析**（全文件搜不到
   该语法）。模型即便按资料写了图片地址，前端也只会显示成一行带方括号的文字。
   本条属于「渲染能力缺失」，与线上/本地无关 —— 所以不是环境问题。
2. **思考**：前端 `pickThinkModelRef()` 在找不到推理模型时兜底返回 `'deepseek-reasoner'`，
   那是**模型名**，而 `model_ref` 要的是**注册表 provider key**。该 key 不存在时后端
   静默回落到默认模型（不返回 reasoning_content）⇒ 永远没有 think.delta。
   本地之所以正常，是因为本地注册表里恰好有这个 key —— 这正是「本地正常线上不正常」。
3. **提示词**：没有任何一条要求模型「把图片地址以 Markdown 图片语法输出」，
   于是模型只写「图片地址已随接口返回」，用户看不到接口。

前端的部分由 `scripts/_check_answer_rich_render.py` 做静态契约验收（HTML/JS 不适合 pytest）；
本文件负责**提示词**这一侧，确保规则不会在后续重构里被删掉。
"""
from __future__ import annotations

from pathlib import Path

from aios_ai.contracts import RunRequest, UserContext
from aios_ai.prompt import answer
from aios_ai.prompt import builder

ROOT = Path(__file__).resolve().parents[2]


def _rules() -> str:
    return "\n".join(answer.rules())


def test_prompt_requires_markdown_image_output():
    """工具给了图片地址就必须用 `![名称](地址)` 输出，不能只说「地址已返回」。"""
    text = _rules()
    assert "![名称](地址)" in text, "缺少图片输出语法要求"
    assert "禁止只写" in text and "图片地址已随接口返回" in text
    assert ".png" in text and ".jpg" in text and ".webp" in text


def test_prompt_image_rule_forbids_rewriting_url():
    """地址必须逐字复制：拼错域名会让前端拿到 404，比不放图更糟。"""
    assert "逐字复制" in _rules()


def test_prompt_self_check_covers_images():
    text = _rules()
    assert "六项" in text, "自检项数量需与条目一致"
    assert "⑥" in text and "图片" in text.split("⑥", 1)[1][:40]


def test_prompt_still_requires_tables_for_stats():
    """顺带守住原有规则：加图片规则不能把表格规则挤掉。"""
    text = _rules()
    assert "维度层级 | 数量 | 数据来源·备注" in text
    assert "不得删行" in text


# ---------------------------------------------------------------- 通用输出与排版规范（2026-12-06）

def _format_text() -> str:
    return "\n".join(answer.format_rules())


def test_format_rules_cover_all_seven_sections():
    """用户给的七条规范必须逐条在场，不能只挑展示相关的几条注入。"""
    text = _format_text()
    expected = {
        "基础约束（标准 Markdown / 禁 HTML）": ["标准 Markdown", "HTML 标签", "不出现横向滚动"],
        "标题层级（只用三级）": ["`#` / `##` / `###`", "禁止更深层级"],
        "行文（120 字 / 一个空行 / 一层列表）": ["120 字", "只保留一个空行", "最多嵌套一层", "[文字名称](url)"],
        "来源分级（L1–L4）": ["L1｜政府官网", "L2｜官方通讯社", "L3｜正规主流媒体", "L4｜券商报告"],
        "三类口径（✅⚠️📌）": ["✅ 已官宣", "⚠️ 公示草案", "📌 市场预测"],
        "自适应结构（五类问题）": ["定义类", "数据/数量类", "方案/推荐类", "报告/文件/白皮书类", "政策/新职业/名录类"],
        "风险板块": ["【补充说明 / 口径提示】"],
        "禁止清单": ["内部思考过程", "检索日志", "编造不存在的文件", "发布会名称", "无来源直接给出关键数据"],
        "双端阅读目标": ["电脑端", "手机端"],
    }
    for name, needles in expected.items():
        for needle in needles:
            assert needle in text, f"{name} 缺少条款：{needle}"


def test_format_rules_keep_three_status_symbols():
    """用户确认「保留 ✅⚠️📌」：规范里的「不用 emoji」必须显式开例外。"""
    text = _format_text()
    assert "不使用花哨 emoji" in text
    assert "唯一例外" in text and "必须原样保留" in text
    for sym in ("✅", "⚠️", "📌"):
        assert sym in text


def test_format_rules_source_only_from_real_data():
    """用户确认「只标资料里真实有的来源」：不得为凑 L1–L4 编造机构名。"""
    text = _format_text()
    assert "资料未提供来源" in text
    assert "严禁" in text and "编造来源机构名" in text
    # 与工具 sourceLevel 契约对齐（否则模型会把工具的 5/6 当等级写进正文）
    assert "1–3 对应 L1–L3" in text
    assert "5（百科词条）" in text and "6（自媒体/转载）" in text


def test_format_rules_injected_into_system_prompt():
    """规则写了不算数，必须真的进 system 消息。"""
    req = RunRequest(
        run_id="r_format",
        conversation_id=1,
        text="预制菜国家标准是什么状态？",
        user_context=UserContext(user_id=1, tenant_id=1),
    )
    system = builder.build_messages(req)[0]["content"]
    assert "【通用输出与排版规范" in system
    assert "L1｜政府官网" in system
    assert "【补充说明 / 口径提示】" in system
    # rules()（答什么）不能被 format_rules 挤掉
    assert "维度层级 | 数量 | 数据来源·备注" in system
    assert "![名称](地址)" in system


def test_prompt_source_level_unified_to_four():
    """联网检索段的来源权重必须与通用规范同为 L1–L4，不能两套 L4 打架。"""
    req = RunRequest(
        run_id="r_level",
        conversation_id=1,
        text="预制菜国家标准",
        user_context=UserContext(user_id=1, tenant_id=1),
    )
    system = builder.build_messages(req)[0]["content"]
    assert "来源分级统一为四级" in system
    assert "L2 官方通讯社" in system
    assert "按 L4 非权威对待" in system
    assert "L5 百科词条" not in system, "旧六级口径未清干净"
    assert "L6 自媒体" not in system, "旧六级口径未清干净"
