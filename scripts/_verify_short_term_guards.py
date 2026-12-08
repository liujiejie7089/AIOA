# -*- coding: utf-8 -*-
"""S8 / S10（docs/113）短期方案的安全与韧性回归守卫（静态、跨语言、零服务依赖）。

定位：Java 单测（H1/H2/M6）与 pytest 已覆盖行为层；本脚本是**快速静态哨兵**，
在 CI/改动后几秒内确认「12-07 修复的关键判据仍在源码里」，防止后续优化（提示词分层、
答案缓存）把安全边界改回去。判据全部带**负向自检**：把源码喂给同一判据必须报红，
避免出现「正则写错导致恒绿」。

覆盖：
  S8 安全  —— 出口清洗调用点、RESTRICTED fail-closed、幂等只回放成功、PII 数值脱敏
  S10 韧性 —— 多 Key 冷却、熔断、降级三条机制各自独立存在，且 key 不明文落日志

用法：
    python scripts/_verify_short_term_guards.py
    python scripts/_verify_short_term_guards.py --selftest
退出码：0 = 全 PASS；1 = 有 FAIL。
"""
from __future__ import annotations

try:
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (编号, 文件, 判据列表 —— 每项: (说明, 正则字符串))
CHECKS: list[tuple[str, str, list[tuple[str, str]]]] = [
    ("S8", "agent/aios_ai/graph/nodes.py", [
        ("流式出口无条件接清洗", r"strip_internal_jargon\("),
    ]),
    ("S8", "agent/aios_ai/graph/answer_sanitize.py", [
        ("L1-L4 来源等级不被当内部术语删掉", r"不再清洗 L1-L4"),
        ("工具名清洗仍在", r"_TOOL_NAME_RE"),
    ]),
    ("S8", "server/aios-resource/src/main/java/cn/aios/resource/connector/service/ConnectorTenantAccessService.java", [
        ("平台行停用时 fail-closed", r"hasDisabledPlatformDef"),
        ("拒绝文案统一", r"platformUnavailable"),
    ]),
    ("S8", "server/aios-bridge/src/main/java/cn/aios/bridge/service/ToolInvocationService.java", [
        ("幂等只回放成功行", r"replayable"),
        ("拒绝行不占幂等键", r"logDenied"),
    ]),
    ("S8", "mcp-hub/mcp_hub/scfy/server.py", [
        ("数值型 PII 先 str 再脱敏", r"_PII_KEY_RE\.search\(str\(k\)\)"),
        ("体积守卫按字符预算", r"_guard_payload"),
    ]),
    ("S10", "agent/aios_ai/llm/resilience.py", [
        ("Key 冷却独立于熔断", r"def mark_key_bad"),
        ("熔断按 provider 计数", r"class CircuitBreaker"),
        ("Key 只以指纹落日志", r"def fingerprint"),
    ]),
    ("S10", "agent/aios_ai/llm/upstream.py", [
        ("主模型失败后降级到备用模型", r"_fallback_provider"),
    ]),
    ("S10", "server/aios-org/src/main/java/cn/aios/org/service/QuotaService.java", [
        ("机构额度原子扣减", r"incrementUsed"),
    ]),
]

FAILS: list[str] = []


def _check(name: str, cond: bool, detail: str = "") -> None:
    line = ("PASS" if cond else "FAIL") + " " + name + (" " + detail if detail else "")
    print(line)
    if not cond:
        FAILS.append(name)


def run(overrides: dict[str, str] | None = None) -> None:
    for sid, rel, rules in CHECKS:
        text = (overrides or {}).get(rel)
        if text is None:
            p = ROOT / rel
            text = p.read_text(encoding="utf-8") if p.exists() else ""
        _check(f"[{sid}] {rel} 存在", bool(text))
        if not text:
            continue
        for desc, pattern in rules:
            import re
            _check(f"[{sid}] {desc}", bool(re.search(pattern, text)), pattern)


def selftest() -> int:
    """负向自检：喂占位源码（文件"存在"但无判据），判据必须全部报红（证明不是恒绿）。"""
    placeholder = {rel: "# placeholder: no rules here\n" for _, rel, _ in CHECKS}
    print("--- 负向自检：占位源码下所有判据应当 FAIL ---")
    global FAILS
    saved = FAILS
    FAILS = []
    run(placeholder)
    expected = sum(len(rules) for _, _, rules in CHECKS)
    _check("负向自检：占位源码下判据全报红", len(FAILS) == expected,
           f"FAIL={len(FAILS)} expected={expected}")
    ok = len(FAILS) == expected
    FAILS = saved
    print("\n结论：" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()
    run()
    print(f"\n结论：{'PASS' if not FAILS else 'FAIL'}（{len(FAILS)} 项失败）")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
