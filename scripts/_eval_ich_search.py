# -*- coding: utf-8 -*-
"""Phase 4：本地非遗检索的最小评测集。

目的：用一组真实查询量化 hit@1 / hit@5 / 时延，判断是否真的需要 Phase 3 向量检索。
运行（仓库根目录，索引已构建）：
    ./agent/.venv/Scripts/python.exe scripts/_eval_ich_search.py
"""
from __future__ import annotations

import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from aios_ai.knowledge import ich_index  # noqa: E402

# query, kind, expected name（期望出现在 top-k）
CASES = [
    ("蜀锦织造技艺", "project", "蜀锦织造技艺"),
    ("甲搓", "project", "甲搓"),
    ("自贡彩灯", "project", "自贡彩灯传统制作工艺"),
    ("格萨", "project", "格萨（斯）尔"),
    ("灯会", "project", "灯会（自贡灯会）"),
    ("成都漆艺", "shop", "成都漆艺"),
    ("建新手工茶", "shop", "建新手工茶传统制作技艺"),
    ("樊德然", "inheritor", "樊德然"),
    ("谭万里", "inheritor", "谭万里"),
    ("张贵飞", "inheritor", "张贵飞"),
    ("糖画", "inheritor", "樊德然"),
    ("钱棍", "inheritor", "张贵飞"),
]


def _norm(value) -> str:
    return re.sub(r"\s+", "", str(value or "")).lower()


def _name(row: dict) -> str:
    return str(row.get("project_name") or row.get("name")
               or row.get("subject_name") or "")


def main() -> int:
    path = ich_index.resolve_path()
    meta = ich_index.load_meta(path)
    print(f"索引：{path} | 工具数 schema={meta.get('schema_version')} "
          f"项目={meta.get('project_count')} 传承人={meta.get('inheritor_count')} "
          f"工坊={meta.get('shop_count')} 关系={meta.get('project_inheritor_count')}")

    hits1 = hits5 = exact1 = no_result = 0
    latencies: list[float] = []

    for query, kind, expected in CASES:
        started = time.perf_counter()
        rows = ich_index.search(path, query, kind=kind, limit=5)
        elapsed = (time.perf_counter() - started) * 1000
        latencies.append(elapsed)
        names = [_norm(_name(r)) for r in rows]
        exp = _norm(expected)
        hit1 = bool(names) and (exp in names[0] or names[0] in exp)
        hit5 = any(exp in name or name in exp for name in names)
        exact = bool(names) and names[0] == exp
        hits1 += hit1
        hits5 += hit5
        exact1 += exact
        no_result += not names
        print(f"[{'OK ' if hit5 else 'MISS':4}] {kind:9} {query:14} "
              f"{elapsed:6.1f}ms top={_name(rows[0]) if rows else '-'}")

    n = len(CASES)
    p95 = sorted(latencies)[max(0, int(0.95 * (n - 1)))]
    print("\nSUMMARY")
    print(f"  cases={n} hit@1={hits1}/{n} hit@5={hits5}/{n} "
          f"exact@1={exact1}/{n} no_result={no_result}")
    print(f"  latency avg={statistics.mean(latencies):.1f}ms "
          f"p95={p95:.1f}ms max={max(latencies):.1f}ms")

    ok = hits5 >= int(0.9 * n) and p95 <= 50
    print("\n" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
