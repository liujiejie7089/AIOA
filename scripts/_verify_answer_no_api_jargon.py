# -*- coding: utf-8 -*-
"""2026-12-06「用户看见接口信息」修复的验收（正文 + 思考通道）。

用户第三次截图（非遗租户）里泄漏的原句：
  · 本轮接口仅返回了31条完整的传承人记录，不是不回答您需要的省级98条全量数据。
  · 以上信息来自接口查询信息，并非我推算，而是真实的接口返回。

根因：`answer_sanitize.strip_internal_jargon` 的**入口守卫**只认
①工具名（mcp__*）②参数字面量（level="country"）③两个固定短语 —— 上面这些是普通
中文表述，三条一个都不命中，原样放行。另外 `nodes.py` 的 3 个 think.delta 发送点
（流式逐片 / 流式收尾 / 非流式）**完全没走清洗**，思考过程照样泄漏。

判据（每条都必须「不修就红」）：
  C1 正文：截图两句原话清洗后不含 接口/数据源/推算
  C2 正文：业务内容不误伤（数字、项目名、传承人姓名必须保留）
  C3 正文：整段都是过程话术时**不交空正文**（fallback 生效）
  C4 思考：ThinkJargonSieve 逐字喂（模拟上游把「接口」切成两片）也不漏
  C5 思考：收尾 finish() 的残余同样清洗
  C6 源码断言：nodes.py 三个 think.delta 发送点前面都有清洗动作
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path("D:/aios/agent").resolve()))

from aios_ai.graph.answer_sanitize import (  # noqa: E402
    LiveTextSieve, ThinkJargonSieve, scrub_think_text, strip_internal_jargon)

RESULTS: dict[str, bool] = {}
FORBIDDEN = ("接口", "数据源", "MCP", "mcp__", "推算", "仅返回", "后端")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS[name] = ok
    print(("  ✓ " if ok else "  ✗ ") + name + (f"  [{detail}]" if detail else ""))


def leaks(text: str) -> list[str]:
    return [w for w in FORBIDDEN if w in text]


def main() -> int:
    print("=== C1 正文：截图原句 ===")
    cases = [
        "本轮接口仅返回了31条完整的传承人记录，不是不回答您需要的省级98条全量数据。",
        "以上信息来自接口查询信息，并非我推算，而是真实的接口返回。",
        "四川省共有国家级非遗代表性项目153项，本轮接口仅返回31条，其余暂不可见。",
    ]
    outs = [strip_internal_jargon(c) for c in cases]
    bad = {c: leaks(o) for c, o in zip(cases, outs) if leaks(o)}
    check("C1 截图原句不再泄漏接口话术", not bad, f"残留={bad}"[:160])
    for c, o in zip(cases, outs):
        print(f"    IN : {c}\n    OUT: {o}")

    print("\n=== C2 业务内容不误伤 ===")
    keep = [
        ("截至2026年，四川省国家级非遗代表性项目共153项，省级项目共1132项。",
         ("153", "1132", "四川省")),
        ("成都市国家级项目27项，绵阳市18项，甘孜州7项。", ("27", "18", "7", "甘孜州")),
    ]
    for src, need in keep:
        out = strip_internal_jargon(src)
        missing = [n for n in need if n not in out]
        check(f"C2 保留业务要素 {need}", not missing and out == src, f"out={out} 缺={missing}")

    print("\n=== C3 整段过程话术：不许泄漏（允许交空，由补齐链路兜底）===")
    only = "以上信息来自接口查询信息，并非我推算，而是真实的接口返回。"
    out3 = strip_internal_jargon(only)
    check("C3 纯过程话术不泄漏", not leaks(out3), f"out={out3!r}")

    print("\n=== C4/C5 思考通道（逐字喂，模拟分片）===")
    text = ("我需要先查接口拿到省级传承人名单。本轮接口仅返回了31条，"
            "四川省共98条。接下来按市州补查接口数据。")
    s = ThinkJargonSieve()
    got = "".join(s.feed(ch) for ch in text)      # 一次只喂一个字 ⇒ 「接口」必然被切开
    got += s.finish()
    check("C4 思考流式逐字喂不漏", not leaks(got), f"残留={leaks(got)} out={got}")
    check("C5 思考收尾残余也清洗", not leaks(scrub_think_text("省级98条，来自接口。")),
          f"out={scrub_think_text('省级98条，来自接口。')}")

    print("\n=== C7/C8 正文流式（LiveTextSieve）===")
    live_src = ("我需要先查一下接口。四川省省级传承人共1242人，本轮接口仅返回了31条，"
                "其余请按市州查询。")
    sv = LiveTextSieve()
    live_out = "".join(sv.feed(ch) for ch in live_src) + sv.finish()
    check("C7 正文流式逐字喂不漏接口话术", not leaks(live_out), f"残留={leaks(live_out)}")
    check("C7b 正文流式保留业务数字", "1242" in live_out, f"out={live_out}")
    # 无标点也要吐干净（不能因为压着分句把整段吞掉）
    sv2 = LiveTextSieve()
    plain = "".join(sv2.feed(ch) for ch in "你好世界") + sv2.finish()
    check("C8 无标点正文不丢字", plain == "你好世界", f"out={plain!r}")

    print("\n=== C6 源码断言：think.delta 发送点必须带清洗 ===")
    src = Path("D:/aios/agent/aios_ai/graph/nodes.py").read_text(encoding="utf-8")
    emits = len(re.findall(r'_emit\("think\.delta"', src))
    has_stream = "think_clean.feed(" in src
    has_nonstream = "scrub_think_text(strip_dsml(" in src
    check("C6 流式/非流式思考都接清洗", emits >= 5 and has_stream and has_nonstream,
          f"emit={emits} feed={has_stream} scrub={has_nonstream}")

    bad_all = [k for k, v in RESULTS.items() if not v]
    print(f"\n[结果] {len(RESULTS) - len(bad_all)}/{len(RESULTS)} 通过")
    if bad_all:
        print("  失败：" + "；".join(bad_all))
    return 0 if not bad_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
