# -*- coding: utf-8 -*-
"""真实环境验收：服务端分页搜索能命中「第 101 条之后」的项目/传承人。

做法：
  1. 直接拉第 1、2 页（100/页），从第 2 页挑一个第 1 页没有的名称；
  2. 用 hub 的 project_search / inheritor_search 搜索该名称；
  3. 断言命中、scannedCount > 100，并打印请求页数与耗时。

运行（仓库根目录）：
    ./agent/.venv/Scripts/python.exe scripts/_verify_scfy_pagination.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp-hub"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

# 纯 hub 进程内验收：没有 Java 回调、也没有用户 token，跳过租户准入校验。
os.environ.setdefault("AIOS_SCFY_ACCESS_CHECK", "0")
os.environ.setdefault("SCFY_CACHE_TTL", "0")
os.environ.setdefault("AIOS_SCFY_BASE_URL", "https://szbhpt.tsichuan.com/scfy")

from mcp_hub.scfy import catalog, server  # noqa: E402

_FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS " if cond else "FAIL ") + name + (" " + str(detail) if detail else ""))
    if not cond:
        _FAILS.append(name)


async def _pick_name(kind: str, area: str = "四川省") -> str:
    """从第 2 页挑一个第 1 页没有的名称（确保目标确实在第 101 条之后）。"""
    base = catalog.base_url()
    path = server._SEARCH_PATHS[kind]
    key = "project_name" if kind == "project" else "name"

    first = await server._fetch_search_page(base, path, area, 1, 100)
    second = await server._fetch_search_page(base, path, area, 2, 100)
    first_names = {str(r.get(key) or "") for r in (first.get("dataList") or [])}
    for row in second.get("dataList") or []:
        name = str(row.get(key) or "").strip()
        if name and name not in first_names:
            return name
    # 极端情况下退化：仍用第 2 页第一条，但打印提示。
    rows = second.get("dataList") or []
    if rows:
        print(f"[warn] {kind}: 第 2 页没有与第 1 页不同的名称，退化为第 2 页第一条")
        return str(rows[0].get(key) or "").strip()
    raise RuntimeError(f"{kind}: 第 2 页为空，无法取样")


async def _verify(kind: str, tool_id: str) -> None:
    keyword = await _pick_name(kind)
    check(f"{kind}: 取到第 101 条之后的样本", bool(keyword), keyword[:30])
    if not keyword:
        return

    started = time.perf_counter()
    out = await server._run_search(
        None, tool_id, kind, keyword, "四川省", "", "", 20)
    elapsed = time.perf_counter() - started

    data = out.get("data") if isinstance(out, dict) else None
    rows = (data or {}).get("dataList") or []
    scanned = int((data or {}).get("scannedCount") or 0)
    total = int((data or {}).get("totalCount") or 0)
    pages = int((data or {}).get("pages") or 0)
    truncated = bool((data or {}).get("truncated"))

    check(f"{kind}: 搜索成功", out.get("ok") is True, out.get("errors", ""))
    check(f"{kind}: 命中目标", any(
        keyword.lower() in str(r.get("project_name" if kind == "project" else "name", "")).lower()
        for r in rows), f"keyword={keyword}")
    check(f"{kind}: 扫描超过 100 条", scanned > 100, f"scanned={scanned}")
    check(f"{kind}: 未截断（预算内扫完）", not truncated,
          f"pages={pages} truncated={truncated} total={total}")
    check(f"{kind}: 时延在验收线内",
          elapsed <= (1.5 if kind == "project" else 4.0),
          f"{elapsed:.2f}s")

    print(f"       keyword={keyword} | hits={len(rows)} scanned={scanned} "
          f"total={total} pages={pages} elapsed={elapsed:.2f}s")


async def main() -> int:
    print(f"数据源：{catalog.base_url()}  |  catalog tools={catalog.tool_count()}")
    await _verify("project", "project_search")
    await _verify("inheritor", "inheritor_search")
    if _FAILS:
        print(f"\nFAILED: {len(_FAILS)} 项 -> {_FAILS}")
        return 1
    print("\nALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
