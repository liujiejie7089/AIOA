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
    """顺带守住原有规则：加图片规则不能把表格规则挤掉。

    ★ 2026-12-11 口径变更（用户截图「传承人数量表」）：旧断言钉的是
    ``维度层级 | 数量 | 数据来源·备注`` 这组固定三列 —— 真机上模型把它做成 5 列、
    备注列里塞整句（"国家级数据来自甘孜州文旅局，占全省国家级总量的15.03%…"），
    手机上一行折成四行读不下去，还出现「数据暂缺」占位行、表后逐条复述表内数字。
    故规则改为「最多三列 ``维度 | 数量 | 占比``，长说明一律放表外」。
    这不是放宽判据：表格仍然必填、仍然不得删行，只是**列数与单元格长度**收紧了。
    """
    text = _rules()
    assert "维度 | 数量 | 占比" in text
    assert "最多三列" in text
    assert "不得删行" in text
    # 旧口径必须真的退场，否则模型会照旧把备注列做出来
    assert "维度层级 | 数量 | 数据来源·备注" not in text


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
    # 2026-12-11 口径变更同 test_prompt_still_requires_tables_for_stats：新列式取代旧三列。
    assert "维度 | 数量 | 占比" in system
    assert "![名称](地址)" in system


# ---------------------------------------------------------------- 确定性图片兜底（2026-12-09）

def test_collect_image_urls_only_recognizes_real_image_fields():
    """只收 image_url/imageUrl，不把普通链接（来源页/接口地址）误当图片。"""
    from aios_ai.graph.nodes import _collect_image_urls

    payload = {
        "ok": True,
        "data": {"imageList": [
            {"image_data": [
                {"image_url": "https://img.example/a.jpg", "sourceUrl": "https://page.example/a"},
                {"imageUrl": "https://img.example/b.webp"},
            ]}
        ]},
    }
    assert _collect_image_urls(payload) == [
        "https://img.example/a.jpg",
        "https://img.example/b.webp",
    ]


def test_image_items_keep_name_for_alt_and_area_names_from_tool():
    """图片名称进 alt、保护区名录取自工具（都是 JSON 文本要走同一解析路径）。"""
    import json

    from aios_ai.graph.nodes import _collect_field, _collect_image_items

    payload = json.dumps({
        "ok": True,
        "data": {
            "areasTopFewList": [{"area_name": "羌族文化生态保护区"},
                                {"area_name": "嘉绒藏族文化生态保护区"}],
            "imageList": [{"image_data": [
                {"image_url": "https://img.example/a.jpg", "name": "锅庄舞（马奈锅庄）"}],
                "area_short_name": "金川县"}],
        },
    }, ensure_ascii=False)
    assert _collect_image_items(payload) == [
        {"url": "https://img.example/a.jpg", "name": "锅庄舞（马奈锅庄）"}]
    assert _collect_field(payload, "area_name") == [
        "羌族文化生态保护区", "嘉绒藏族文化生态保护区"]


def test_compose_area_lead_only_fills_empty_body_with_explicit_image_intent():
    """名录补句只在「明确要图 + 正文几乎为空」时生效，不覆盖正常回答。"""
    from aios_ai.graph.nodes import _compose_area_lead

    names = ["羌族文化生态保护区", "嘉绒藏族文化生态保护区"]
    out = _compose_area_lead("已取到以下相关图片：", "四川有哪些文化生态保护区？给出图片", names)
    assert out.startswith("以下为工具检索到的文化生态保护区：羌族文化生态保护区、嘉绒藏族文化生态保护区。")
    # 正常回答不覆盖
    body = "四川现有 7 个国家级文化生态保护区，分布在阿坝、甘孜等地。"
    assert _compose_area_lead(body, "给出图片", names) == body
    # 没明确要图不补
    assert _compose_area_lead("", "保护区有多少个", names) == ""
    # 没名称不补（不编名录）
    assert _compose_area_lead("", "给出图片", []) == ""


def test_alive_image_urls_drops_unreachable_links():
    """死链不贴：连不上的地址必须被过滤掉（真机上游 OSS 对象已删，返回 404）。"""
    import asyncio

    from aios_ai.graph.nodes import _alive_image_urls

    assert asyncio.run(_alive_image_urls([])) == []
    dead = ["http://127.0.0.1:1/none.jpg"]
    assert asyncio.run(_alive_image_urls(dead, timeout=1.0)) == []
    # 非 http(s) 地址不参与探活（避免 file:// / data: 之类被当图片）
    assert asyncio.run(_alive_image_urls(["data:image/png;base64,AAA"])) == []


def test_run_state_declares_tool_image_urls():
    """★ 真机回归：LangGraph 只保留 schema 声明过的键，未声明的写回会被静默丢弃。
    `tool_image_urls` 曾漏声明 ⇒ 收口补图永远读到空列表（图片一直不展示）。"""
    from aios_ai.graph.state import RunState

    assert "tool_image_urls" in RunState.__annotations__


def test_collect_image_urls_parses_json_text_payload():
    """★ 真机回归（run_20261209232927_280139）：MCP 连接器把结果序列化成 JSON 文本，
    `outcome.data` 是 str ⇒ 只递归 dict/list 会永远收 0 张图，收口补图等于没接线。"""
    import json

    from aios_ai.graph.nodes import _collect_image_urls

    payload = {
        "ok": True,
        "data": {"imageList": [
            {"image_data": [{"image_url": "https://img.example/a.jpg", "name": "锅庄舞"}],
             "area_short_name": "金川县"},
            {"image_data": [], "area_short_name": "理县"},
        ]},
    }
    assert _collect_image_urls(json.dumps(payload, ensure_ascii=False)) == [
        "https://img.example/a.jpg"]
    # 非 JSON 文本不能抛错，也不能凭正则瞎猜出图片地址
    assert _collect_image_urls("接口暂时不可用，请稍后再试") == []


def test_append_tool_images_is_explicit_intent_only_and_dedupes():
    """显式要图才补；已有同一 URL 不重复；最多 4 张，避免刷屏。"""
    from aios_ai.graph.nodes import _append_tool_images

    urls = [f"https://img.example/{i}.jpg" for i in range(6)]
    plain = "四川现有文化生态保护区 7 个。"
    assert _append_tool_images(plain, "保护区有多少个", urls) == plain

    out = _append_tool_images(plain, "四川有哪些文化生态保护区？给出图片", urls)
    assert out.startswith(plain)
    assert "![配图 1](https://img.example/0.jpg)" in out
    assert "![配图 4](https://img.example/3.jpg)" in out
    assert "https://img.example/4.jpg" not in out

    already = plain + "\n\n![已有](https://img.example/0.jpg)"
    out2 = _append_tool_images(already, "给出图片", urls)
    assert out2.count("https://img.example/0.jpg") == 1
    assert "![配图 1](https://img.example/1.jpg)" in out2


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


def test_drop_dead_md_images_removes_broken_and_cleans_dangling_leads():
    """2026-12-10 真机：33 个图片地址全 404，正文贴出去就是一屏破图。

    删掉死链后，「## 相关图片」「羌族…：」这类引导句会悬空，页面像内容被吞；
    必须连悬空的标题/冒号引导句一起清掉，只留能打开的图和正文。
    """
    from aios_ai.graph.nodes import _drop_dead_md_images

    text = ("四川共有 7 个文化生态保护区。\n\n"
            "## 相关图片\n\n"
            "羌族文化生态保护区：\n\n"
            "![羌年](https://dead.example/a.jpg)\n\n"
            "嘉绒文化生态保护区：\n\n"
            "![锅庄](https://alive.example/b.jpg)\n\n"
            "数据源返回的图片链接已失效（文件不存在），本轮无法展示图片。")
    out = _drop_dead_md_images(text, {"https://alive.example/b.jpg"})
    assert "dead.example" not in out, out
    assert "alive.example/b.jpg" in out, out
    assert "羌族文化生态保护区：" not in out, "没有图的引导句应当清掉：%r" % out
    assert "四川共有 7 个文化生态保护区。" in out, out
