# -*- coding: utf-8 -*-
"""出口质量硬校验守卫（2026-12-08）。

锁定「无分母百分比必删 / 有分母保留 / 缺口径来源只加诚实说明 / 不误伤非数据问句」。
用法：
    python scripts/_verify_answer_quality_guard.py
    python scripts/_verify_answer_quality_guard.py --selftest
"""
from __future__ import annotations

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = {
    "quality": "agent/aios_ai/graph/answer_quality.py",
    "nodes": "agent/aios_ai/graph/nodes.py",
}
MUST = {
    "quality": (
        "def is_data_question",
        "def audit(",
        "def repair_clause",
        "class LiveQualitySieve",
        "def enforce(",
        "pct_without_denominator",
        "missing_caliber",
        "missing_source",
        "本回答未完整披露统计口径或来源",
        "_PERSONAL_RE",
        "不能**收「多少 / 几个」",
    ),
    "nodes": (
        "from aios_ai.graph.answer_quality import LiveQualitySieve, enforce, is_data_question",
        "LiveQualitySieve(enabled=is_data_question(req.text))",
        "quality_clean.feed(chunk)",
        "enforce(cleaned, data_question=is_data_question(req.text))",
        '"answerQuality": quality_report',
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
    print(f"PASS 出口质量硬校验守卫：{total}/{total} 条判据通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
