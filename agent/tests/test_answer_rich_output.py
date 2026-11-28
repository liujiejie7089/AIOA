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

from aios_ai.prompt import answer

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
