# -*- coding: utf-8 -*-
"""答案缓存启用与隔离守卫（2026-12-08）。

确认 start-all.sh 默认开 10 分钟 TTL、模板同步、缓存键仍含租户/模型/凭证/
连接器开关/数据源版本，且只写成功且工具全成功的非遗答案。
用法：
    python scripts/_verify_answer_cache_enabled.py
    python scripts/_verify_answer_cache_enabled.py --selftest
"""
from __future__ import annotations

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = {
    "start": "start-all.sh",
    "example": "agent/.env.example",
    "cache": "agent/aios_ai/answer_cache.py",
    "entry": "agent/aios_ai/entry.py",
}
MUST = {
    "start": ('export AIOS_ANSWER_CACHE_TTL="${AIOS_ANSWER_CACHE_TTL:-600}"',),
    "example": ("AIOS_ANSWER_CACHE_TTL=600", "AIOS_ANSWER_CACHE_VERSION"),
    "cache": (
        'os.environ.get("AIOS_ANSWER_CACHE_TTL", "0")',
        "def eligible(req: Any) -> bool:",
        # forms 必须被忽略：Java 每个 run 都下发 available_forms，
        # 不 ignore 的话 eligible() 恒 False，缓存永远不命中（2026-12-08 真机）。
        "is_fact_question(req, ignore_forms=True)",
        '"forms": forms_marker,',
        '"tenant": tenant,',
        '"cred": cred_marker,',
        '"disabled": disabled,',
        '"data": current_data_version() if data_version is None else data_version,',
        "def storeable(completed: dict | None, run_completed: dict | None) -> bool:",
        # 引用按来源判定，不再一刀切拦：非遗工具的条目级引用必须放行，
        # 否则唯一可缓存题类永远写不进去（2026-12-08 真机）。
        '_CACHEABLE_CITATION_SOURCES = frozenset({"scfy"})',
        "if src not in _CACHEABLE_CITATION_SOURCES:",
        # 碎片（半句话）不许固化：回退兜底产出的独白尾巴会污染整段 TTL。
        "_FRAGMENT_HEAD_RE",
        "def ineligible_reason(req: Any) -> str:",
    ),
    "entry": (
        "answer_cache.cache_key(req) if answer_cache.eligible(req) else None",
        "answer_cache.get(key)",
        "answer_cache.storeable(completed_payload, run_payload)",
        '"answer_cache_hit": True',
        # 引用要随答案固化并在命中时回放，否则来源区会空
        'list((completed_payload or {}).get("citations") or [])',
        "answer cache SKIP reason=",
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
    print(f"PASS 答案缓存守卫：{total}/{total} 条判据通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
