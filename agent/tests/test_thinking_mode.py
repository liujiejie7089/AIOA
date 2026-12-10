"""对话级「思考」开关：三态行为契约（2026-12-08 用户口径）。

用户口径把「思考」做成随时可切的按钮，两种模式的行为**必须由代码保证**，
不能只写在提示词里：

  · 思考开（thinking=True）：深度思考 —— 先推理（think 通道，前端折叠展示），
    再给**独立可读**的答案；数据题先核对口径，信息不足要直说。
  · 思考关（thinking=False）：快速响应 —— 不生成/不外发任何思考过程，
    限 max_tokens、8 秒墙钟收口（截断要标注「回答已简化」）、不触发补齐轮。
  · 未传（None）：旧前端 ⇒ 一切与改造前逐字一致（哨兵口径）。

这四件事必须同源：只改提示词会出现「提示词说快速、运行时还在等思考」。
"""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from aios_ai.config import settings
from aios_ai.contracts import RunRequest, UserContext
from aios_ai.llm import Provider
from aios_ai.prompt import builder

FAKE = Provider(key="fake", driver="openai_compatible", base_url="http://fake.invalid",
                model="fake-1", api_key_env="AIOS_TEST_FAKE_KEY")

ANSWER = "成都现有非遗工坊 58 家，其中传统技艺类 40 家，数据来自四川非遗数据库。"


def _req(text: str = "成都非遗工坊有多少家", thinking=None) -> RunRequest:
    return RunRequest(run_id="run_think_0001", conversation_id=1, text=text,
                      model_ref="fake", thinking=thinking,
                      user_context=UserContext(user_id=1, tenant_id=1))


def _system(text: str, thinking) -> str:
    return builder.build_messages(_req(text, thinking))[0]["content"]


async def _collect(req: RunRequest):
    from aios_ai import entry

    out: list[tuple[int, str, dict]] = []
    async for event in entry.run(req):
        out.append((event.seq, event.type, event.data))
    return out


def _stub(stream_stub):
    return [
        patch("aios_ai.entry.resolve", return_value=FAKE),
        patch("aios_ai.graph.nodes.gateway.resolve", return_value=FAKE),
        patch("aios_ai.graph.nodes._post_stream", stream_stub),
    ]


# ---------------------------------------------------------------- 1. 提示词三态

def test_thinking_true_injects_deep_mode_only():
    deep = _system("成都非遗工坊有多少家", True)
    fast = _system("成都非遗工坊有多少家", False)
    legacy = _system("成都非遗工坊有多少家", None)
    assert "【深度思考模式】" in deep and "【快速回答模式】" not in deep
    assert "【快速回答模式】" in fast and "【深度思考模式】" not in fast
    assert "【深度思考模式】" not in legacy and "【快速回答模式】" not in legacy, \
        "旧前端（未传 thinking）不得被注入任何模式段"


def test_deep_mode_requires_independent_answer():
    deep = _system("四川非遗项目分布", True)
    assert "独立可读" in deep
    assert "如上所述" in deep, "必须显式禁止指代思考过程的表述"
    assert "当前信息不足" in deep
    # 2026-12-10：宽泛汇总题不得为了“完整名单”反复调工具/无限枚举。
    assert "每类最多列 3 个" in deep
    assert "非全量" in deep


def test_fast_mode_image_question_prefers_native_image_tool():
    """用户明确要图片且有库内专属图片工具时，提示词必须给出两步取图纪律（2026-12-09）。"""
    fast = _system("四川有哪些文化生态保护区？给出图片", False)
    assert "eco_all_image" in fast
    assert "image_url" in fast
    assert "原样写成 `![名称](地址)`" in fast
    assert "绝不用记忆编造图片链接" in fast


def test_fast_mode_forbids_thinking_and_keeps_caliber():
    fast = _system("四川非遗项目分布", False)
    assert "不得**输出任何思考过程" in fast
    assert "简短不等于不准确" in fast, "快速模式不得为短而省略口径/级别/样本量"
    # ★ 2026-12-10 口径变更（不是放宽判据）：原第 7 条要求模型自己在末尾加一句
    #   「此问题开启思考可获得更完整分析」—— 那是**我们自己的代码要求加的状态说明**，
    #   与 2026-12-09 已删掉的 `answer_quality._SOURCE_NOTE` 同类，用户要的是答案。
    #   断言改为反向，确保它不会再回到提示词里。
    assert "此问题开启思考可获得更完整分析" not in fast
    # ★ 2026-12-10 口径变更：原第 5 条「不要输出大表格」与「统计类必须用表格」直接对撞，
    #   用户明确说「请用一张表列出」时两条都要遵守 ⇒ 先搭骨架再被时限截断（真机截图）。
    assert "必须给出表格" in fast
    assert "不要输出大表格" not in fast
    # 数据分析纪律不能被快速模式裁掉：准确性与简洁是两条独立约束
    assert "【数据分析纪律 · 严谨口径】" in fast


# ---------------------------------------------------------------- 2. think 通道

def _stream_with_reason(seen: dict):
    async def fake_stream(http, provider, api_key, messages, tools,
                          temperature=0.3, max_tokens=None):
        seen["max_tokens"] = max_tokens
        yield ("think", "需要先核对统计范围，再看各类别数量。")
        yield ("delta", ANSWER)
        yield ("done", {"role": "assistant", "content": ANSWER},
               {"prompt_tokens": 10, "completion_tokens": 20})
    return fake_stream


def test_thinking_off_emits_no_think_delta(monkeypatch):
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    seen: dict = {}
    ctx = _stub(_stream_with_reason(seen))
    for c in ctx:
        c.start()
    try:
        events = asyncio.run(_collect(_req(thinking=False)))
    finally:
        for c in ctx:
            c.stop()
    types = [t for _, t, _ in events]
    assert "think.delta" not in types, "关闭思考后不得再下发任何思考内容"
    done = next(d for _, t, d in events if t == "message.completed")
    assert "58 家" in done["content"]


def test_thinking_on_still_emits_think_delta(monkeypatch):
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    seen: dict = {}
    ctx = _stub(_stream_with_reason(seen))
    for c in ctx:
        c.start()
    try:
        events = asyncio.run(_collect(_req(thinking=True)))
    finally:
        for c in ctx:
            c.stop()
    think = "".join(d["text"] for _, t, d in events if t == "think.delta")
    assert "统计范围" in think, "思考开启时必须把推理过程展示到 think 通道"


def test_legacy_none_keeps_think_channel(monkeypatch):
    """未传 thinking：上游给思维链就照旧展示（行为与改造前一致）。"""
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    seen: dict = {}
    ctx = _stub(_stream_with_reason(seen))
    for c in ctx:
        c.start()
    try:
        events = asyncio.run(_collect(_req(thinking=None)))
    finally:
        for c in ctx:
            c.stop()
    assert any(t == "think.delta" for _, t, _ in events)


# ---------------------------------------------------------------- 3. 限长与时限

def test_fast_mode_caps_max_tokens(monkeypatch):
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    monkeypatch.setattr(settings, "agent_fast_max_tokens", 768, raising=False)
    seen: dict = {}
    ctx = _stub(_stream_with_reason(seen))
    for c in ctx:
        c.start()
    try:
        asyncio.run(_collect(_req(thinking=False)))
    finally:
        for c in ctx:
            c.stop()
    assert seen["max_tokens"] == 768, "快速模式必须收紧生成长度（长尾是慢的主因）"


def test_normal_mode_passes_no_max_tokens(monkeypatch):
    """非快速模式不得多传参数：既有哨兵桩只接受 6 个位置参数。"""
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    seen: dict = {}
    ctx = _stub(_stream_with_reason(seen))
    for c in ctx:
        c.start()
    try:
        asyncio.run(_collect(_req(thinking=None)))
    finally:
        for c in ctx:
            c.stop()
    assert seen["max_tokens"] is None


def test_fast_mode_truncates_and_labels_at_deadline(monkeypatch):
    """8 秒时限：到点截断已生成正文，并明确标注「回答已简化」。"""
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    monkeypatch.setattr(settings, "agent_fast_deadline_seconds", 0.001, raising=False)
    calls = {"n": 0}

    async def fake_stream(http, provider, api_key, messages, tools,
                          temperature=0.3, max_tokens=None):
        calls["n"] += 1
        yield ("delta", "成都非遗工坊共有 58 家，其中")
        yield ("delta", "传统技艺类 40 家，其余为传统美术与民俗类。")
        yield ("done", {"role": "assistant", "content": "x"}, {})

    ctx = _stub(fake_stream)
    for c in ctx:
        c.start()
    try:
        events = asyncio.run(_collect(_req(thinking=False)))
    finally:
        for c in ctx:
            c.stop()
    done = next(d for _, t, d in events if t == "message.completed")
    assert done["content"].endswith("（回答已简化）"), done["content"]
    assert "58 家" in done["content"], "截断不能把已生成的正文丢掉"
    assert calls["n"] == 1, "截断后不得再开新一轮（否则时限形同虚设）"


def test_deep_mode_truncates_at_soft_deadline(monkeypatch):
    """deep 模式必须有软截止：到点截断已生成正文，不再开新轮，也不触发补齐。"""
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    monkeypatch.setattr(settings, "agent_deep_deadline_seconds", 0.001, raising=False)
    calls = {"n": 0}

    async def fake_stream(http, provider, api_key, messages, tools,
                          temperature=0.3, max_tokens=None):
        calls["n"] += 1
        yield ("think", "先核对统计口径与类别范围。")
        yield ("delta", "四川国家级非遗共 153 项，按类别统计如下。" + "传统技艺 38 项。" * 10)
        yield ("delta", "这段不应被消费。")
        yield ("done", {"role": "assistant", "content": "x"}, {})

    ctx = _stub(fake_stream)
    for c in ctx:
        c.start()
    try:
        events = asyncio.run(_collect(_req("四川省有哪些国家级非遗代表性项目？按类别说说", thinking=True)))
    finally:
        for c in ctx:
            c.stop()
    done = next(d for _, t, d in events if t == "message.completed")
    assert "153 项" in done["content"]
    assert "已到思考时限" in done["content"]
    assert calls["n"] == 1, "deep 软截止后不得再开新一轮/补齐"


def test_deep_mode_no_answer_at_deadline_gives_graceful_fallback(monkeypatch):
    """到软时限仍只有思考、没有正文 ⇒ 给可行动提示，而不是 120s 硬失败。"""
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    monkeypatch.setattr(settings, "agent_deep_deadline_seconds", 0.001, raising=False)
    monkeypatch.setattr("aios_ai.graph.nodes._DEEP_GRACE_SECONDS", 0.001)

    async def fake_stream(http, provider, api_key, messages, tools,
                          temperature=0.3, max_tokens=None):
        for _ in range(5):
            await asyncio.sleep(0.001)
            yield ("think", "思考中")
        yield ("done", {"role": "assistant", "content": ""}, {})

    async def fast_fail(*args, **kwargs):
        raise RuntimeError("fast unavailable")

    ctx = _stub(fake_stream) + [
        patch("aios_ai.graph.nodes._post_non_stream", fast_fail)]
    for c in ctx:
        c.start()
    try:
        events = asyncio.run(_collect(_req("四川省有哪些国家级非遗代表性项目？", thinking=True)))
    finally:
        for c in ctx:
            c.stop()
    done = next(d for _, t, d in events if t == "message.completed")
    assert "思考已达到时限" in done["content"]
    assert "请重试" in done["content"]


def test_deep_mode_deadline_falls_back_to_fast_answer(monkeypatch):
    """deep 到时限仍无正文 ⇒ 快模型基于已有工具结果补一段答案，而不是空白提示。"""
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    monkeypatch.setattr(settings, "agent_deep_deadline_seconds", 0.001, raising=False)
    monkeypatch.setattr("aios_ai.graph.nodes._DEEP_GRACE_SECONDS", 0.001)

    async def fake_stream(http, provider, api_key, messages, tools,
                          temperature=0.3, max_tokens=None):
        for _ in range(5):
            await asyncio.sleep(0.001)
            yield ("think", "思考中")
        yield ("done", {"role": "assistant", "content": ""}, {})

    async def fast_ok(*args, **kwargs):
        return ({"role": "assistant",
                 "content": "四川国家级非遗共 153 项，按类别：传统技艺 38、传统美术 25、传统音乐 23。"}, {})

    ctx = _stub(fake_stream) + [
        patch("aios_ai.graph.nodes._post_non_stream", fast_ok)]
    for c in ctx:
        c.start()
    try:
        events = asyncio.run(_collect(_req("四川省有哪些国家级非遗代表性项目？", thinking=True)))
    finally:
        for c in ctx:
            c.stop()
    done = next(d for _, t, d in events if t == "message.completed")
    assert "153 项" in done["content"]
    assert "没有产出可用内容" not in done["content"]
    # ★ 2026-12-10 改口径：兜底救援产出的是一段**完整**答案，不是被截断的半截，
    #   所以不再贴「已到思考时限，以下为已生成内容」——那句话会让人以为表格被砍了一半。
    #   （快速模式同款救援见 test_fast_mode_deadline_falls_back_to_fast_answer。）
    assert "已到思考时限" not in done["content"]


def test_header_only_table_is_treated_as_no_output():
    """只有表头、零数据行的表格 = 没产出（前端会渲染成「本轮只列出了表头」）。"""
    from aios_ai.graph.nodes import _has_header_only_table

    assert _has_header_only_table("| 类别 | 数量 |\n|---|---|")
    assert _has_header_only_table("结论先行。\n\n| 类别 | 数量 |\n| :--- | ---: |")
    # 有数据行的表不算
    assert not _has_header_only_table("| 类别 | 数量 |\n|---|---|\n| 传统技艺 | 38 |")
    # 纯正文 / 没有表格
    assert not _has_header_only_table("四川省国家级非遗共 153 项。")
    assert not _has_header_only_table("")
    # 两张表：一张有数据、一张只有表头 ⇒ 仍然算「有残表」
    assert _has_header_only_table("| A | B |\n|---|---|\n| 1 | 2 |\n\n| 类别 | 数量 |\n|---|---|")


def test_deep_max_tokens_is_passed_only_when_configured(monkeypatch):
    """深度模式提速旋钮：配了才下发 max_tokens；不配时调用签名与改造前逐字一致。"""
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    monkeypatch.setattr(settings, "agent_deep_max_tokens", 3000, raising=False)
    seen = {}

    async def fake_stream(http, provider, api_key, messages, tools,
                          temperature=0.3, max_tokens=None):
        seen["max_tokens"] = max_tokens
        yield ("delta", "结论：四川国家级非遗共 153 项。")
        yield ("done", {"role": "assistant", "content": "结论：四川国家级非遗共 153 项。"}, {})

    ctx = _stub(fake_stream)
    for c in ctx:
        c.start()
    try:
        asyncio.run(_collect(_req("四川省有哪些国家级非遗代表性项目？", thinking=True)))
    finally:
        for c in ctx:
            c.stop()
    assert seen["max_tokens"] == 3000


def test_deep_max_tokens_absent_by_default(monkeypatch):
    """不配（默认 0）时**不传** max_tokens —— 6 参哨兵桩不能被多传的参数打爆。"""
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    monkeypatch.setattr(settings, "agent_deep_max_tokens", 0, raising=False)
    seen = {}

    async def fake_stream(http, provider, api_key, messages, tools,
                          temperature=0.3, max_tokens=None):
        seen["max_tokens"] = max_tokens
        yield ("delta", "结论：四川国家级非遗共 153 项。")
        yield ("done", {"role": "assistant", "content": "结论：四川国家级非遗共 153 项。"}, {})

    ctx = _stub(fake_stream)
    for c in ctx:
        c.start()
    try:
        asyncio.run(_collect(_req("四川省有哪些国家级非遗代表性项目？", thinking=True)))
    finally:
        for c in ctx:
            c.stop()
    assert seen["max_tokens"] is None


def test_fast_mode_deadline_falls_back_to_fast_answer(monkeypatch):
    """快速模式到时限且正文没成形 ⇒ 也走快模型兜底，不能只回一句「没有产出可用内容」。

    真机（2026-12-10 生产 H5 快捷问「请用一张表汇总…」）：2 个工具轮把 12s 吃光，
    24s 硬上限到点时正文只有半截表头，`trim_truncated_tail` 剪完什么都不剩 ⇒
    用户看到「本次生成被时限中断」。数据其实已经取到了，要的是那张表。
    """
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    monkeypatch.setattr(settings, "agent_fast_deadline_seconds", 0.001, raising=False)

    async def fake_stream(http, provider, api_key, messages, tools,
                          temperature=0.3, max_tokens=None):
        # 必须真发一片正文：否则 round_parts 为空，快速模式的到点分支根本不会触发。
        # 内容用「缺列的半截表格行」，收口处会被 trim_truncated_tail 剪空 ⇒ 逼出兜底。
        yield ("delta", "| 类别 | 数量")
        for _ in range(5):
            await asyncio.sleep(0.001)
            yield ("delta", "…")
        yield ("done", {"role": "assistant", "content": ""}, {})

    async def fast_ok(*args, **kwargs):
        return ({"role": "assistant",
                 "content": "| 类别 | 数量 |\n|---|---|\n| 传统技艺 | 38 |\n| 传统美术 | 25 |"}, {})

    ctx = _stub(fake_stream) + [patch("aios_ai.graph.nodes._post_non_stream", fast_ok)]
    for c in ctx:
        c.start()
    try:
        events = asyncio.run(_collect(_req("请用一张表汇总四川国家级非遗项目", thinking=False)))
    finally:
        for c in ctx:
            c.stop()
    done = next(d for _, t, d in events if t == "message.completed")
    assert "传统技艺" in done["content"], done["content"]
    assert "没有产出可用内容" not in done["content"]
    # 救援产出的是完整答案，不该再贴「回答已简化」的截断标注
    assert "回答已简化" not in done["content"]


def test_fast_mode_skips_delivery_continuation(monkeypatch):
    """快速模式不触发补齐轮：补齐会把总时长翻倍，与「快速」承诺冲突。"""
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    calls = {"n": 0}

    async def fake_stream(http, provider, api_key, messages, tools,
                          temperature=0.3, max_tokens=None):
        calls["n"] += 1
        yield ("delta", "我先把本周的原始素材拉齐，再整理成周报。")
        yield ("done", {"role": "assistant", "content": "我先把本周的原始素材拉齐，再整理成周报。"}, {})

    ctx = _stub(fake_stream)
    for c in ctx:
        c.start()
    try:
        asyncio.run(_collect(_req("帮我写一份周报", thinking=False)))
    finally:
        for c in ctx:
            c.stop()
    assert calls["n"] == 1, "快速模式仍在补齐（会把时长翻倍）"


def test_fast_mode_still_completes_when_body_was_suppressed(monkeypatch):
    """快速模式遇「正文被整段抑制」必须补齐，否则界面一个字都没有（2026-12-09）。

    真机 run_20261209220135_374116：推理模型余额不足降级到 deepseek，
    它把工具调用写成正文被 suppress，快速模式又跳过补齐 ⇒ completed 只有 '\\n\\n'。
    用户问「给出图片」时连正文都没有，图片自然无从展示。
    """
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    calls = {"n": 0}

    async def fake_stream(http, provider, api_key, messages, tools,
                          temperature=0.3, max_tokens=None):
        calls["n"] += 1
        if calls["n"] == 1:
            text = 'mcp__scfy__eco_all_image({"ecologicalAreaId":"abc"})'
        else:
            text = ANSWER
        yield ("delta", text)
        yield ("done", {"role": "assistant", "content": text}, {})

    ctx = _stub(fake_stream)
    for c in ctx:
        c.start()
    try:
        events = asyncio.run(_collect(_req("四川有哪些文化生态保护区？给出图片",
                                           thinking=False)))
    finally:
        for c in ctx:
            c.stop()
    completed = next(d for _, t, d in events if t == "message.completed")
    assert calls["n"] == 2, "正文被抑制后快速模式也必须补一轮，不能留空回答"
    assert ANSWER in completed["content"], completed["content"]


def test_fast_mode_empty_body_image_question_gets_continuation_with_image_rule(monkeypatch):
    """工具轮跑完后零正文也必须补齐，且补齐指令要钉住 Markdown 图片写法。

    真机 run_20261209221056_590723：图片工具已拿到 image_url，但两轮工具跑完后
    模型一个字都没吐；快速模式跳过补齐 ⇒ 用户只收到工具状态清单，图片自然不展示。
    """
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    calls = {"n": 0}
    user_prompts: list[str] = []
    img_md = "![羌族文化生态保护区](https://wl-file.tsichuan.com/x.jpg)"

    # 本用例只验「补齐轮有没有把图保留下来」，不验地址能否打开。
    # 2026-12-10 起收口会探活正文图片并删死链，而这里的域名在单测环境不可达 ——
    # 不 stub 的话图会被当成死链删掉，断言就变成在测「探活」而不是「补齐」了。
    from aios_ai.graph import nodes as _nodes

    async def _all_alive(urls, limit=4, timeout=2.5):
        return list(urls or [])[:limit]

    monkeypatch.setattr(_nodes, "_alive_image_urls", _all_alive)

    async def fake_stream(http, provider, api_key, messages, tools,
                          temperature=0.3, max_tokens=None):
        calls["n"] += 1
        user_prompts.append("\n".join(str(m.get("content") or "")
                                      for m in messages if m.get("role") == "user"))
        text = "" if calls["n"] == 1 else img_md
        if text:
            yield ("delta", text)
        yield ("done", {"role": "assistant", "content": text}, {})

    ctx = _stub(fake_stream)
    for c in ctx:
        c.start()
    try:
        events = asyncio.run(_collect(_req("四川有哪些文化生态保护区？给出图片",
                                           thinking=False)))
    finally:
        for c in ctx:
            c.stop()
    completed = next(d for _, t, d in events if t == "message.completed")
    assert calls["n"] == 2, "零正文和正文被抑制一样，快速模式都必须补一轮"
    assert img_md in completed["content"], completed["content"]
    assert "**原样**写成 `![名称](地址)`" in user_prompts[1], user_prompts[1]


def test_deep_mode_still_runs_continuation(monkeypatch):
    """思考开启时补齐轮必须保留：深度模式宁可多花时间也要把话说完。"""
    monkeypatch.setenv("AIOS_TEST_FAKE_KEY", "k")
    calls = {"n": 0}

    async def fake_stream(http, provider, api_key, messages, tools,
                          temperature=0.3, max_tokens=None):
        calls["n"] += 1
        yield ("delta", "我先把本周的原始素材拉齐，再整理成周报。")
        yield ("done", {"role": "assistant", "content": "我先把本周的原始素材拉齐，再整理成周报。"}, {})

    ctx = _stub(fake_stream)
    for c in ctx:
        c.start()
    try:
        asyncio.run(_collect(_req("帮我写一份周报", thinking=True)))
    finally:
        for c in ctx:
            c.stop()
    assert calls["n"] > 1, "深度模式被误关掉了补齐轮"


# ---------------------------------------------------------------- 4. 缓存隔离

def test_answer_cache_key_separates_thinking_modes(monkeypatch):
    """思考开/关必须各自命中各自的答案（2026-12-08 真机）。

    现场：先关思考问了一次（48 字结论进缓存），再开思考问同一句 ⇒ 0.1 秒回放了
    那句短结论 —— 用户以为「开了思考也没用」。模式必须进缓存键。
    """
    from aios_ai import answer_cache

    monkeypatch.setenv("AIOS_ANSWER_CACHE_TTL", "60")
    fast = answer_cache.cache_key(_req(thinking=False))
    deep = answer_cache.cache_key(_req(thinking=True))
    auto = answer_cache.cache_key(_req(thinking=None))
    assert len({fast, deep, auto}) == 3, "三种思考状态共用同一个缓存键"


# ------------------------------------------------- 5. 截断收口：残表必须剪掉

def test_trim_truncated_tail_drops_empty_table():
    """真机：8 秒到点时模型正写表格，只留下「表头 + 分隔线」的空表。

    用户看到「传统技艺类项目数量」标题下挂一张空表，会理解成「该类没有项目」
    或「表格渲染坏了」—— 比不给答案更误导。截断时必须把残表整块剪掉。
    """
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    text = (
        "### 四川国家级非遗中传统技艺类项目数量\n"
        "| 类别 | 数量 | 来源 |\n"
        "|----------|------|----------------|\n"
        "|"
    )
    out = trim_truncated_tail(text)
    assert "|" not in out, "残表（只有表头/分隔线）没有被剪掉：%r" % out
    assert "传统技艺类项目数量" in out, "标题属于有效内容，不该被连带删掉"


def test_trim_truncated_tail_drops_empty_heading_and_bullet():
    """真机（2026-12-10）：结论写完后接「## 名录」，到点，页面以空标题 + 一个 `-` 结尾。

        四川共有 7 个文化生态保护区，其中国家级 1 个、省级 6 个。
        ## 名录
        -

    空标题后面没有内容就没有存在价值，列表符同理，必须一起剪掉。
    """
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    text = ("四川共有 7 个文化生态保护区，其中国家级 1 个、省级 6 个。\n"
            "\n## 名录\n\n-")
    out = trim_truncated_tail(text)
    assert "## 名录" not in out, out
    assert out.strip().endswith("省级 6 个。"), out


def test_trim_truncated_tail_drops_header_only_table():
    """真机（2026-12-09，关闭思考）：只剩表头、连分隔线都没写出来。

    页面实际显示：

        四川省国家级非遗代表性项目共 153 项，按十大类分布如下：
        | 类别 | 数量 |
        （回答已简化）

    既没有分隔线也没有数据行 ⇒ 不是合法 Markdown 表格，渲染成一行字面 `| 类别 | 数量 |`，
    比空表更像「表格坏了」。整块必须删掉，只留前面那句结论。
    """
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    text = (
        "四川省国家级非遗代表性项目共 153 项，按十大类分布如下：\n"
        "\n"
        "| 类别 | 数量 |"
    )
    out = trim_truncated_tail(text)
    assert "|" not in out, "只有表头的残表没被剪掉：%r" % out
    assert out.strip().endswith("按十大类分布如下："), out


def test_trim_truncated_tail_keeps_prose_with_pipes():
    """正文里出现竖线（如「A|B 两种口径」）不能被当成表格行删掉。"""
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    text = "口径 A|B 都能查到，A 更权威。"
    assert trim_truncated_tail(text) == text


def test_trim_truncated_tail_drops_half_row():
    """末尾没换行的半行（``| 传统技艺 | 12``）缺列，留着会渲染成怪表。"""
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    text = (
        "四川国家级非遗共 153 项。\n"
        "| 类别 | 数量 |\n"
        "|---|---|\n"
        "| 传统技艺 | 12"
    )
    out = trim_truncated_tail(text)
    assert out.endswith("四川国家级非遗共 153 项。"), "半行没剪干净：%r" % out
    assert "传统技艺" not in out


def test_trim_truncated_tail_keeps_complete_table():
    """完整的表格（有数据行）是有效内容，不能误剪。"""
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    text = (
        "| 类别 | 数量 |\n"
        "|---|---|\n"
        "| 传统技艺 | 12 |\n"
    )
    out = trim_truncated_tail(text)
    assert "传统技艺" in out, "完整表格被误剪：%r" % out
    assert out.strip().endswith("| 传统技艺 | 12 |"), out


def test_fast_rule_requires_answer_first():
    """快速模式必须「结论先行」：禁止先搭标题/表格骨架。

    真机缺陷：快速模式把预算花在标题和表头上，截断后用户一个字答案都没拿到。
    这条约束必须写进提示词，运行时无法替模型决定「先说什么」。
    """
    rule = builder._FAST_ANSWER_RULE
    assert "第一句" in rule and "核心答案" in rule
    assert "表格骨架" in rule


def test_trim_truncated_tail_drops_headerless_table_block():
    """真机：截断后只剩「分隔线 + 一行数据」，没有表头。

    渲染出来是一张没有列名的怪表（用户分不清 38 是数量还是占比），
    必须整块删掉，只留前面的结论句。
    """
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    text = (
        "四川省级及以上非遗项目共153项，按十大类别分布如下：\n"
        "|------|------------|----------------|\n"
        "| 传统技艺 | 38 | 占比24.8%（分母：153项） |\n"
    )
    out = trim_truncated_tail(text)
    assert "|" not in out, "无表头的表块没被删掉：%r" % out
    assert "共153项" in out, "前面的结论句不该被删"


def test_trim_truncated_tail_drops_dangling_table_lead_in():
    """2026-12-09 真机：结论先行生效后，模型改成「先给结论 + 以下为完整表格，」再写表。

    8 秒到点时表格还没开始写，页面只剩半句「以下为完整表格，」—— 比空表更像加载失败。
    """
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    text = (
        "中国共有34个省级行政区，包括23个省、5个自治区、4个直辖市、2个特别行政区。\n"
        "以下为完整表格，"
    )
    out = trim_truncated_tail(text)
    assert "以下为完整表格" not in out, "悬空引导句没删：%r" % out
    assert out.strip().endswith("2个特别行政区。"), out


def test_trim_truncated_tail_drops_dangling_see_below():
    """「详见下表：」同理，表格没跟上来就必须剪掉。"""
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    out = trim_truncated_tail("四川非遗共153项。\n详见下表：")
    assert "详见下表" not in out, out
    assert out.strip().endswith("153项。"), out


def test_trim_truncated_tail_keeps_lead_in_with_real_table():
    """引导句后面真有表格时不能删（它不在末尾，规则只看最后一行）。"""
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    text = "以下为完整表格：\n| 名称 | 简称 |\n|---|---|\n| 北京市 | 京 |\n"
    out = trim_truncated_tail(text)
    assert "以下为完整表格" in out and "北京市" in out, out


def test_trim_truncated_tail_keeps_non_table_lead_in():
    """「以下是三个要点：」不是表格引导句，不能误删。"""
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    out = trim_truncated_tail("以上是全部内容。\n以下是三个要点：")
    assert "以下是三个要点" in out, out


def test_trim_truncated_tail_drops_dangling_comma():
    """max_tokens 用尽时正文硬切在列举中间，末尾孤零零的「、」要去掉。"""
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    text = "中国共有34个省级行政区。\n直辖市：北京、天津、上海、"
    out = trim_truncated_tail(text)
    assert out.rstrip().endswith("上海"), out
    assert not out.rstrip().endswith("、"), out


def test_trim_truncated_tail_keeps_sentence_period():
    """正常以句号收尾的内容不能被动。"""
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    text = "四川非遗共153项。"
    assert trim_truncated_tail(text) == text


def test_trim_truncated_tail_drops_citation_lead_in():
    """「根据…（截至2026年），」被截断后只剩半句，整行删掉。"""
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    text = ("中国共有34个省级行政区。\n"
            "根据中华人民共和国官方行政区划（截至2026年），")
    out = trim_truncated_tail(text)
    assert "根据中华人民共和国" not in out, out
    assert out.strip().endswith("省级行政区。"), out


def test_trim_truncated_tail_keeps_complete_citation_sentence():
    """完整的「根据《简册》，…。」是有效句，不能删。"""
    from aios_ai.graph.answer_sanitize import trim_truncated_tail

    text = "根据《中华人民共和国行政区划简册》，四川有153项国家级非遗。"
    assert trim_truncated_tail(text) == text


# ---------------------------------------------------------------------------
# 快速模式「到点是否成形」判据（2026-12-10 八组合矩阵实测）
# ---------------------------------------------------------------------------
def test_answer_looks_formed_rejects_lead_in_only_body():
    """★ 真机：快速模式 + 连接器关 ⇒ web_search 吃掉 12.27s，到点正文只有
    76 字「目前能确认的只有零散信息：四川省」。旧判据只看长度（≥60 即成形），
    于是立刻截断、也不触发快模型兜底 ⇒ 用户拿到 70 字 + 「（回答已简化）」。
    """
    from aios_ai.graph.nodes import _answer_looks_formed
    assert not _answer_looks_formed("目前能确认的只有零散信息：四川省")
    assert not _answer_looks_formed(
        "目前能确认的只有零散信息，各市州的口径并不一致，需要先明确统计哪一级。")
    assert not _answer_looks_formed("共 1532 人。")          # 太短
    assert not _answer_looks_formed(
        "四川非遗代表性传承人数量前 10 名如下，其中甘孜州最多，共 263")  # 断在句中


def test_answer_looks_formed_rejects_lead_in_ending_with_colon():
    """★ 2026-12-11 生产同形态：引导语 + 冒号结尾被旧判据误判为「成形」。

    真机（思考关·知识库开·连接器关，run_...462120）：web_search 吃到 12.76s，
    到点正文是 66 字「…以下为已核实的项目与类别：」—— 冒号在旧 `_SENTENCE_END`
    里、正文又含数字 ⇒ 判成形 ⇒ 立刻截断，表格一行没写出来。
    冒号是「后面还有内容」的信号，必须判未成形（继续写到硬上限）。
    """
    from aios_ai.graph.nodes import _answer_looks_formed

    assert not _answer_looks_formed(
        "绵阳市共有国家级非遗代表性项目 7 项，其中「羌年」同时列入联合国教科文组织"
        "人类非物质文化遗产代表作名录。以下为已核实的项目与类别：")
    assert not _answer_looks_formed("统计口径说明如下（国家级 33 人、省级 1062 人）：")
    # 同样的句子写完（句号收尾且够长）才算成形 —— 判据没有被放宽，只是更严。
    # （注意长度门槛 `_FAST_MIN_ANSWER_CHARS=60` 仍在：上面那句只有 54 字，
    #   即使以句号收尾也不成形，这里补一句实质内容把长度带过门槛。）
    assert _answer_looks_formed(
        "绵阳市共有国家级非遗代表性项目 7 项，其中「羌年」同时列入联合国教科文组织"
        "人类非物质文化遗产代表作名录，传统技艺类 3 项、传统美术类 2 项。")


def test_fast_still_writing_detects_ongoing_output():
    """★ 2026-12-11 用户截图：表格只写了 1 行就被判「成形」收口。

    静态判据分不清「表格写完了」和「表格只写了 1 行」（末尾都是 `|`、都含数字），
    但产出速率能分清 —— 正在打字时截断必然不完整。
    """
    from aios_ai.graph.nodes import _FAST_STILL_WRITING_GAP, _fast_still_writing

    now = 1000.0
    # 正在高速出片（0.95s 前刚出过一片，本地实测的最大间隔）⇒ 还在写
    assert _fast_still_writing(now - 0.95, now)
    assert _fast_still_writing(now - 0.1, now)
    # 已经停笔超过阈值 ⇒ 没在写了
    assert not _fast_still_writing(now - (_FAST_STILL_WRITING_GAP + 0.1), now)
    # 本轮一个字都没产出（没有 last_delta）⇒ 不算「还在写」
    assert not _fast_still_writing(0.0, now)


def test_one_row_table_is_formed_but_still_writing_saves_it():
    """截图形态：静态判据放行，但只要还在写就不该截断 —— 两条判据必须**或**起来用。

    这条钉住的是「两者不是二选一」：`_answer_looks_formed` 单独用就会重现截图缺陷。
    """
    from aios_ai.graph.nodes import _answer_looks_formed, _fast_still_writing

    one_row = ("| 名称 | 级别 | 简介 |\n|---|---|---|\n"
               "| 羌族文化生态保护区 | 国家级 | "
               "四川唯一的国家级文化生态保护区，2019年入选首批国家级名单 |")
    assert _answer_looks_formed(one_row) is True   # 静态判据确实放行（缺陷现场）
    # 到点那一刻模型仍在出片 ⇒ 由 _fast_still_writing 兜住，继续写到硬上限
    assert _fast_still_writing(1000.0 - 0.2, 1000.0) is True


def test_answer_looks_formed_accepts_real_answers():
    from aios_ai.graph.nodes import _answer_looks_formed
    assert _answer_looks_formed(
        "四川非遗代表性传承人共 1532 人，其中国家级 33 人、省级 1062 人、"
        "市级 437 人、县级 0 人，四档不可混算。")
    assert _answer_looks_formed(
        "| 市州 | 传承人数 |\n|---|---|\n| 甘孜州 | 263 |\n| 凉山州 | 192 |\n| 阿坝州 | 166 |\n")


# —— 2026-12-10 连接器关 ⇒ 不得空手拒绝 ——

def test_has_data_table_requires_a_data_row():
    """表头 + 分隔行不算数据表（用户看到「本轮只列出了表头」就是这种）。"""
    from aios_ai.graph.nodes import _has_data_table

    assert _has_data_table("| 名称 | 级别 |\n|---|---|\n| 羌族 | 国家级 |") is True
    assert _has_data_table("| 名称 | 级别 |\n|---|---|") is False
    assert _has_data_table("没有任何表格的正文") is False
    assert _has_data_table("") is False


def test_refusal_phrases_are_recognized():
    """判据要与 scripts/_verify_conn_matrix.py 的 _REFUSE_RE 同源。"""
    from aios_ai.graph.nodes import _REFUSAL_RE

    for s in ("公开渠道未检索到该数据", "无法给出可靠的排名", "检索不到相关统计",
              "无法确认", "查不到"):
        assert _REFUSAL_RE.search(s), s
    assert not _REFUSAL_RE.search("已核实 7 个，其中国家级 1 个")
