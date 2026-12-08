# -*- coding: utf-8 -*-
"""对话级「思考」开关守卫（2026-12-08）。

守住三件事，缺一条就会出现「按钮点了没用」或「关了思考还在想」：

1. **契约贯通**：H5 下发 → Java 透传 → agent RunRequest 三处键名一致，
   且 null 必须原样（不能补默认值，否则旧前端被静默降级成短答案）；
2. **两套策略**：提示词有深度/快速两段，快速段保留口径纪律（不得为短而失真）；
3. **运行时配套**：快速模式禁 think 通道、限 max_tokens、8 秒收口且不补齐。

用法：
    python scripts/_verify_thinking_mode.py
    python scripts/_verify_thinking_mode.py --selftest
"""
from __future__ import annotations

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = {
    "h5": "user-client/index.html",
    "dto": "server/aios-chat/src/main/java/cn/aios/chat/dto/CreateRunRequest.java",
    "agent_dto": "server/aios-chat/src/main/java/cn/aios/chat/dto/AgentRunRequest.java",
    "svc": "server/aios-chat/src/main/java/cn/aios/chat/service/RunService.java",
    "ctl": "server/aios-chat/src/main/java/cn/aios/chat/controller/ConversationController.java",
    "contracts": "agent/aios_ai/contracts.py",
    "builder": "agent/aios_ai/prompt/builder.py",
    "nodes": "agent/aios_ai/graph/nodes.py",
    "config": "agent/aios_ai/config.py",
    "sanitize": "agent/aios_ai/graph/answer_sanitize.py",
}
MUST = {
    "h5": (
        "body.thinking = thinkEnabled();",
    ),
    "dto": (
        '@JsonProperty("thinking")',
        "private Boolean thinking;",
    ),
    "agent_dto": (
        '@JsonProperty("thinking")',
        "private Boolean thinking;",
    ),
    "svc": (
        'context.put("thinking", thinking);',
        "request.setThinking(thinking);",
        # null 不得补默认值：旧前端没有这个开关
        "if (thinking == null && context != null)",
    ),
    "ctl": (
        "request.getThinking()",
    ),
    "contracts": (
        "thinking: bool | None = None",
    ),
    "builder": (
        "_DEEP_THINK_RULE",
        "_FAST_ANSWER_RULE",
        "elif thinking is False:",
        # 快速模式不得为短而省略关键限定
        "简短不等于不准确",
        "此问题开启思考可获得更完整分析",
        # 结论先行：快速模式不许把预算花在标题/表格骨架上（真机截断后一个字答案都没有）
        "第一句就必须给出核心答案",
        # 禁大表格：表格最容易截成残表
        "不要输出大表格",
    ),
    "nodes": (
        "fast_mode = think_mode is False",
        "fast_max_tokens",
        "fast_deadline",
        "（回答已简化）",
        # 快速模式不外发思考：三处 think.delta 都必须在 fast_mode 下被挡住
        "if visible and not fast_mode:",
        "if _tail and not fast_mode:",
        "if not fast_mode:",
        "if delivery_pending and fast_mode:",
        # 截断时先剪掉写了一半的表格片段，再标注「回答已简化」
        "trim_truncated_tail(",
    ),
    "config": (
        "AIOS_FAST_MAX_TOKENS",
        "AIOS_FAST_DEADLINE_SECONDS",
    ),
    "sanitize": (
        "def trim_truncated_tail(",
        # 只碰表格：按「无换行结尾」整行丢弃会删掉完整的结论句（单测抓到过）
        "_is_table_separator(",
        "_is_table_row(",
    ),
}
# 反向判据：这些写法一旦出现就是回退（思考关掉却还在发思考内容）
# 反向判据：`_emit("think.delta", ...)` 必须被 fast_mode 挡住。
# 不能只查「这行不存在」—— 守卫是写在**上一行**的，同一行子串必然还在；
# 要查的是「这行之前 200 字符内有没有 fast_mode 判定」。
FORBIDDEN = {
    "nodes": (
        ('_emit("think.delta", {"text": visible})', "not fast_mode"),
        ('_emit("think.delta", {"text": _tail})', "not fast_mode"),
        ('_emit("think.delta", {"text": _clean_reason})', "not fast_mode"),
    ),
}


def check(sources: dict[str, str]) -> tuple[list[str], int]:
    fails: list[str] = []
    total = 0
    for key, markers in MUST.items():
        text = sources.get(key, "")
        for marker in markers:
            total += 1
            if marker not in text:
                fails.append(f"{FILES[key]} 缺少 {marker!r}")
    for key, pairs in FORBIDDEN.items():
        text = sources.get(key, "")
        for marker, guard in pairs:
            total += 1
            if not text:
                fails.append(f"{FILES[key]} 为空，无法确认 {marker!r} 已被门控")
                continue
            idx = text.find(marker)
            if idx < 0:
                continue                      # 已改名/删除，不算回退
            if guard not in text[max(0, idx - 200):idx]:
                fails.append(f"{FILES[key]} 的 {marker!r} 未被 {guard!r} 门控")
    return fails, total


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        fails, total = check({})
        if len(fails) != total:
            print(f"[FAIL] 负向自检未全红：{len(fails)}/{total}")
            return 1
        print(f"PASS 负向自检：{total} 条判据全部报红（非恒绿）")
        return 0
    sources = {}
    for key, rel in FILES.items():
        p = ROOT / rel
        sources[key] = p.read_text(encoding="utf-8") if p.is_file() else ""
    fails, total = check(sources)
    for f in fails:
        print("[FAIL]", f)
    if fails:
        print(f"\n结论：FAIL（{len(fails)}/{total}）")
        return 1
    print(f"PASS 思考开关守卫：{total}/{total} 条判据通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
