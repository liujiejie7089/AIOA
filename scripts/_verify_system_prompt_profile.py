# -*- coding: utf-8 -*-
"""系统提示按需注入守卫（2026-12-08）。

锁定「默认全量、判不准不裁」的边界，以及三段可裁规则必须真的接线到 nodes.prepare。
用法：
    python scripts/_verify_system_prompt_profile.py
    python scripts/_verify_system_prompt_profile.py --selftest
"""
from __future__ import annotations

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = {
    "routing": "agent/aios_ai/prompt/routing.py",
    "builder": "agent/aios_ai/prompt/builder.py",
    "nodes": "agent/aios_ai/graph/nodes.py",
}
MUST = {
    "routing": (
        "class SystemPromptProfile",
        "FULL_SYSTEM = SystemPromptProfile(\"full\")",
        "LEAN_SCFY = SystemPromptProfile(\"lean_scfy\", drop_web=True)",
        "LEAN_LOCAL = SystemPromptProfile(\"lean_local\", drop_web=True, drop_heritage=True, drop_data=True)",
        "def choose_system_profile(req: Any) -> SystemPromptProfile:",
        "判不准不裁",
        "_WEB_CUE_RE",
    ),
    "builder": (
        "system_profile=None) -> list[dict]",
        "_web_rules = (",
        "not getattr(system_profile, \"drop_web\", False)",
        "_heritage_rules = (",
        "not getattr(system_profile, \"drop_heritage\", False)",
        "not getattr(system_profile, \"drop_data\", False)",
    ),
    "nodes": (
        "choose_profile, choose_system_profile",
        "system_profile = choose_system_profile(req)",
        'effective["systemPromptProfile"] = system_profile.name',
        "profile=profile, system_profile=system_profile",
    ),
}
FORBIDDEN = {
    "builder": ('if profile is None or not getattr(profile, "drop_web", False)',),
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
    for key, markers in FORBIDDEN.items():
        text = sources.get(key, "")
        for marker in markers:
            total += 1
            if (not text) or marker in text:
                fails.append(f"{FILES[key]} 仍含旧接线 {marker!r}")
        total += 1
        if not text:
            fails.append(f"{FILES[key]} 不可读")
    return fails, total


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        fails, total = check({k: "" for k in FILES})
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
    print(f"PASS 系统提示按需注入守卫：{total}/{total} 条判据通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
