# -*- coding: utf-8 -*-
"""非遗工具并发编排守卫（2026-12-08）。

锁定：最多 4 个只读接口并发执行、按 plan 顺序消费结果、单接口异常只降级不杀全轮。
用法：
    python scripts/_verify_heritage_concurrency.py
    python scripts/_verify_heritage_concurrency.py --selftest
"""
from __future__ import annotations

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "agent/aios_ai/tools/heritage_query.py"
MUST = (
    "import asyncio",
    "from types import SimpleNamespace",
    "async def _one(step: dict) -> Any:",
    "await asyncio.gather(*(_one(step) for step in plan))",
    "for step, outcome in zip(plan, outcomes):",
    'return SimpleNamespace(ok=False, data=None,',
    '"concurrent": True',
    "_MAX_CALLS = 4",
)


def check(text: str) -> list[str]:
    return [f"缺少 {m!r}" for m in MUST if m not in text]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        fails = check("")
        if len(fails) != len(MUST):
            print(f"[FAIL] 负向自检未全红：{len(fails)}/{len(MUST)}")
            return 1
        print(f"PASS 负向自检：{len(MUST)} 条判据全部报红（非恒绿）")
        return 0
    text = TARGET.read_text(encoding="utf-8") if TARGET.is_file() else ""
    fails = check(text)
    for f in fails:
        print("[FAIL]", f)
    if fails:
        return 1
    print(f"PASS 非遗并发编排守卫：{len(MUST)}/{len(MUST)} 条判据通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
