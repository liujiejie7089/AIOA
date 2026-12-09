# -*- coding: utf-8 -*-
"""思考通道清洗探针（2026-12-09）。

用户口径：「思考过程尽量用中文，然后屏蔽可能会暴露系统后台信息的信息，如接口信息」。

本探针只做**只读观测**：把真实形态的思考文本喂给
`scrub_think_text` / `ThinkJargonSieve`，看漏什么。

用法：
    agent/.venv/Scripts/python.exe scripts/_probe_think_channel.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

from aios_ai.graph.answer_sanitize import (  # noqa: E402
    ThinkJargonSieve,
    scrub_think_text,
)

CASES = [
    (
        "E1 英文复述内部规则（2026-12-07 真机原句）",
        "I've confirmed that the explicit rule for tool unavailability takes higher priority, "
        "so I will still follow the requirement to honestly inform the user that the connector "
        "is not available.",
    ),
    (
        "E2 英文普通推理（不含规则词）",
        "The user wants the count of national-level heritage projects in Sichuan. "
        "Let me think about which source to use. The official list should be authoritative, "
        "so I will summarize by prefecture and give the total.",
    ),
    (
        "E3 英文推理 + 工具名/参数",
        "I need to call mcp__scfy__heritage_query with level=\"country\" and area=\"成都市\" "
        "to get the rows. The API returned 31 records, which looks paginated.",
    ),
    (
        "E4 中文 + 接口话术",
        "本轮接口仅返回了 31 条，我先按市州汇总，稍后再补全。"
        "让我先查询全省传承人名录的分页列表。",
    ),
    (
        "E5 中文 + 字段名/URL",
        "分类基于数据库返回的 `countAndCategory/pieChartList` 字段，"
        "详见 http://10.0.0.12:8080/api/scfy/query?level=country 。",
    ),
    (
        "E6 正常中文思考（不该被改）",
        "用户问的是四川国家级非遗项目的数量。先确认口径：国家级指名录中的国家级项目，"
        "不含省级。再按市州拆分核对，最后给出合计。",
    ),
    (
        "E7 中英混杂的业务内容（不该被删业务名）",
        "UNESCO 名录里的「羌年」属于急需保护的非物质文化遗产，"
        "这条要单独说明，不能和国家级项目混在一起统计。",
    ),
]


def show(title: str, text: str) -> None:
    out = scrub_think_text(text)
    changed = "  ← 有改动" if out != text else "  （原样放行）"
    print(f"\n=== {title}{changed}")
    print(f"  IN : {text!r}")
    print(f"  OUT: {out!r}")
    # 残留探测
    resid = []
    for kw in ("接口", "mcp__", "API", "schema", "level=", "http", "字段"):
        if kw in out:
            resid.append(kw)
    if resid:
        print(f"  ⚠ 残留内部词: {resid}")
    if _has_long_english(out):
        print("  ⚠ 残留整段英文")


def _has_long_english(t: str) -> bool:
    import re
    for m in re.finditer(r"[A-Za-z][A-Za-z ,.'\"\-]{40,}", t or ""):
        if len(m.group(0).split()) >= 8:
            return True
    return False


def probe_fragment_split() -> None:
    """验证「接口」跨片是否漏 —— 上游把两个字切到两片里。"""
    print("\n=== F1 跨片切分：接口 / mcp__ / level=")
    pieces = [
        "本轮接", "口仅返回了 31 条，", "我需要调 mcp_", "_scfy__heritage_query 拿全量，",
        "参数 level=", "\"country\"，", "先按市州汇总。",
    ]
    sieve = ThinkJargonSieve()
    out = []
    for p in pieces:
        got = sieve.feed(p)
        out.append(got)
        print(f"  feed({p!r}) -> {got!r}")
    tail = sieve.finish()
    print(f"  finish() -> {tail!r}")
    joined = "".join(out) + tail
    print(f"  合并结果: {joined!r}")
    for kw in ("接口", "mcp__", "level="):
        print(f"  {'⚠ 漏' if kw in joined else '✓ 已清'}: {kw}")


def probe_english_stream() -> None:
    """整轮英文思考按真实分片喂进去，看是否只补一句中文说明。"""
    print("\n=== F2 整轮英文思考（分片）")
    text = (
        "The user is asking for the total number of national-level heritage projects "
        "in Sichuan. I should first check whether the connector is available. "
        "If it is not, I will explain that the data source is not enabled. "
        "Then I can summarize what I know from general knowledge."
    )
    pieces = [text[i:i + 18] for i in range(0, len(text), 18)]
    sieve = ThinkJargonSieve()
    out = []
    for p in pieces:
        got = sieve.feed(p)
        if got:
            out.append(got)
            print(f"  feed({p!r}) -> {got!r}")
    tail = sieve.finish()
    if tail:
        out.append(tail)
        print(f"  finish() -> {tail!r}")
    joined = "".join(out)
    print(f"  下发合计 {len(joined)} 字: {joined!r}")
    print(f"  说明句出现 {joined.count('英文，已省略')} 次（应为 1）")


def probe_english_body() -> None:
    """正文通道不能被「英文」误杀（用户可能就用英文提问）。"""
    from aios_ai.graph.answer_sanitize import LiveTextSieve
    print("\n=== F3 正文通道：英文答案必须原样保留")
    body = ("Sichuan has 153 national-level intangible cultural heritage projects. "
            "They are spread across 21 prefectures, with Chengdu leading at 26.")
    sieve = LiveTextSieve()
    out = []
    for i in range(0, len(body), 20):
        out.append(sieve.feed(body[i:i + 20]))
    out.append(sieve.finish())
    joined = "".join(out)
    print(f"  OUT: {joined!r}")
    print(f"  {'⚠ 被误删' if len(joined) < len(body) * 0.9 else '✓ 完整保留'}")


def main() -> int:
    for title, text in CASES:
        show(title, text)
    probe_fragment_split()
    probe_english_stream()
    probe_english_body()
    print("\n—— 探针结束（只读，不改任何东西）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
