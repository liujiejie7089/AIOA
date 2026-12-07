# -*- coding: utf-8 -*-
"""L2（full-audit-2026-12-07）哨兵：scfy MCP inputSchema 与 catalog.json 逐字段一致。

背景：旧 `_param_annotation` 只把 integer 映射成 int、其余一律 str，导致 catalog 声明为
boolean 的 `opinion_top_keywords.showUser` 在运行时生成 string schema —— 模型按契约传 true
会被 pydantic 校验拒绝，probe 结论也随之失真。本脚本用 FastMCP **真实注册后**的 schema
逐字段核对类型与描述，而不是只测 `_param_annotation` 的返回值。

用法：
    agent/.venv/Scripts/python.exe scripts/_verify_scfy_param_schema.py
退出码 0 = 全 PASS。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "mcp-hub"))
# 只生成 schema、不发起调用；仍显式关掉准入回调，避免环境里缺 Java 端点影响导入。
os.environ.setdefault("AIOS_SCFY_ACCESS_CHECK", "0")

from mcp_hub.scfy import catalog, server  # noqa: E402

FAILS: list[str] = []

_TYPE_TO_JSON = {
    "integer": "integer",
    "number": "number",
    "boolean": "boolean",
    "string": "string",
}


def check(name: str, ok: bool, detail: object = "") -> None:
    line = ("PASS" if ok else "FAIL") + " " + name + " " + str(detail)[:300]
    print(line)
    if not ok:
        FAILS.append(name)


def main() -> int:
    # ① 基础类型映射（含未知类型回落 str）
    for py_type, expected in (("boolean", bool), ("integer", int),
                              ("number", float), ("string", str), ("mystery", str)):
        ann = server._param_annotation({"type": py_type, "description": "d"})
        actual = getattr(ann, "__origin__", ann)
        check(f"annotation {py_type} -> {expected.__name__}", actual is expected, actual)

    # ② FastMCP 真实注册后的 schema
    mcp = server.build_server()
    tools = {t.name: t for t in mcp._tool_manager.list_tools()}
    check("tool count == catalog", len(tools) == catalog.tool_count(),
          f"mcp={len(tools)} catalog={catalog.tool_count()}")

    mismatches: list[str] = []
    missing_desc: list[str] = []
    total = 0
    for name, spec in catalog.BY_NAME.items():
        tool = tools.get(name)
        if tool is None:
            mismatches.append(f"{name}: 工具未注册")
            continue
        declared = (spec.get("inputSchema") or {}).get("properties") or {}
        generated = (tool.parameters or {}).get("properties") or {}
        for pname, pspec in declared.items():
            total += 1
            expected = _TYPE_TO_JSON.get(str(pspec.get("type") or "").lower(), "string")
            got = generated.get(pname, {}).get("type")
            if got != expected:
                mismatches.append(f"{name}.{pname}: catalog={expected} schema={got}")
            desc = (pspec.get("description") or "").strip()
            if desc and not (generated.get(pname, {}).get("description") or "").strip():
                missing_desc.append(f"{name}.{pname}")

    check(f"all {total} params type match", not mismatches, mismatches[:10])
    check("descriptions preserved", not missing_desc, missing_desc[:10])
    check("boolean field is boolean",
          (tools["opinion_top_keywords"].parameters or {})
          .get("properties", {}).get("showUser", {}).get("type") == "boolean",
          (tools["opinion_top_keywords"].parameters or {}).get("properties", {}).get("showUser"))

    print(f"\n结论：{'PASS' if not FAILS else 'FAIL'}（{len(FAILS)} 项失败）")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
