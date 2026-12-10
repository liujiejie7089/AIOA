# -*- coding: utf-8 -*-
"""验收本地非遗索引（Phase 1）：

  1. 索引存在且条数对齐上游（项目 1411 / 传承人 1644 / 工坊 492）；
  2. 第 101 条之后的真实名称仍能命中；
  3. 单次本地检索 <50ms；
  4. 地区/级别过滤生效。

运行（仓库根目录）：
    ./agent/.venv/Scripts/python.exe scripts/_verify_ich_index.py
"""
from __future__ import annotations

import asyncio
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
from aios_ai.tools import ich_search  # noqa: E402

_FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS " if cond else "FAIL ") + name + (" " + str(detail) if detail else ""))
    if not cond:
        _FAILS.append(name)


async def main() -> int:
    path = ich_index.resolve_path()
    meta = ich_index.load_meta(path)
    check("index available", ich_index.available(path), str(path))
    check("project_count == 1411", meta.get("project_count") == 1411,
          meta.get("project_count"))
    check("inheritor_count == 1644", meta.get("inheritor_count") == 1644,
          meta.get("inheritor_count"))
    check("shop_count == 492", meta.get("shop_count") == 492,
          meta.get("shop_count"))
    check("project_inheritor relations", int(meta.get("project_inheritor_count") or 0) > 0,
          meta.get("project_inheritor_count"))
    check("shop_project relations", int(meta.get("shop_project_count") or 0) > 0,
          meta.get("shop_project_count"))

    cases = [
        ("甲搓", "project", "", "第 101 条之后的项目"),
        ("谭万里", "inheritor", "", "第 101 条之后的传承人"),
        ("蜀锦", "project", "", "精确项目"),
        ("自贡彩灯", "project", "", "前缀项目"),
        ("钱棍", "inheritor", "", "简历关键词"),
        ("糖画", "inheritor", "", "2 字简历关键词"),
    ]
    for query, kind, area, label in cases:
        started = time.perf_counter()
        rows = ich_index.search(path, query, kind=kind, area=area, limit=5)
        elapsed = (time.perf_counter() - started) * 1000
        check(f"{label}: 命中", bool(rows), f"{query} -> {len(rows)} 条")
        check(f"{label}: <50ms", elapsed < 50, f"{elapsed:.1f}ms")
        if rows:
            first = rows[0]
            print(f"       {query}: {first.get('project_name') or first.get('name')} "
                  f"({first.get('level_name')}, {first.get('area')}, "
                  f"{first.get('match')}) {elapsed:.1f}ms")

    rows = ich_index.search(path, "蜀锦", kind="project", area="成都")
    check("地区过滤：成都命中蜀锦", bool(rows), len(rows))
    rows = ich_index.search(path, "蜀锦", kind="project", area="自贡")
    check("地区过滤：自贡不命中蜀锦", not rows, len(rows))
    rows = ich_index.search(path, "蜀锦", kind="project", level="country")
    check("级别过滤：国家级蜀锦", bool(rows) and all(
        "国家" in str(r.get("level_name") or "") for r in rows), len(rows))

    rows = ich_index.search(path, "蜀锦", kind="project")
    related = (rows[0] if rows else {}).get("related") or {}
    check("项目关联：传承人", bool(related.get("inheritors")),
          len(related.get("inheritors") or []))
    check("项目关联：工坊", bool(related.get("shops")),
          len(related.get("shops") or []))
    sources = {r.get("source") for r in related.get("inheritors") or []}
    check("项目关联：来源标注", bool(sources & {"stat_circular", "resume_mention"}),
          sources)

    rows = ich_index.search(path, "蜀锦", kind="project", level="country")
    related_country = (rows[0] if rows else {}).get("related") or {}
    check("级别过滤后仍有关联", bool(related_country.get("inheritors")),
          len(related_country.get("inheritors") or []))

    rows = ich_index.search(path, "樊德然", kind="inheritor")
    related = (rows[0] if rows else {}).get("related") or {}
    check("传承人关联：项目", bool(related.get("projects")),
          len(related.get("projects") or []))

    rows = ich_index.search(path, "成都漆艺", kind="shop")
    related = (rows[0] if rows else {}).get("related") or {}
    check("工坊关联：项目", bool(related.get("project")),
          (related.get("project") or {}).get("project_name"))

    out = await ich_search.invoke({"query": "甲搓", "kind": "project"})
    check("ich_search 工具走本地", out.get("ok") is True and out.get("mode") == "local",
          out.get("error", ""))
    check("ich_search 返回索引元数据", bool(out.get("index")),
          out.get("index", {}))

    if _FAILS:
        print(f"\nFAILED: {len(_FAILS)} 项 -> {_FAILS}")
        return 1
    print("\nALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
