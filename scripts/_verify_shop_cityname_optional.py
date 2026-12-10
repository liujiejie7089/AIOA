# -*- coding: utf-8 -*-
"""工坊 cityName 放开后的 hub 层验收（2026-12-11，坑 208）。

为什么要在 hub 层再验一次：上游能不能省参（`_probe_shop_cityname.py` 已实测）和
**模型层面能不能省参**是两件事 —— 中间隔着 FastMCP 按签名生成的 inputSchema。
`_make_tool_fn` 用 catalog 的 `required` 决定参数有没有默认值，required ⇒ 无默认值
⇒ schema 强制模型必须传。所以只有真调一次 hub 的 `call_tool` 且**不传 cityName**，
才能证明「模型现在真的可以一次查全省」。

判据：
  C1 12 个可选工具：不传 cityName 也能调通（不抛校验错）且 data 非空
  C2 shop_area_map_chart：不传 cityName **必须被拦住**（它是唯一实测必填的）
  C3 带 id 的 5 个详情工具：只传 id、不传 cityName 也能调通

用法：agent/.venv/Scripts/python.exe scripts/_verify_shop_cityname_optional.py
（进程内起 hub 的 scfy server，不依赖 :8099；会真实打上游公网）
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "mcp-hub"))
os.environ.setdefault("AIOS_SCFY_BASE_URL", "https://szbhpt.tsichuan.com/scfy")
# 进程内没有 Java 回调端点与用户 token，跳过按租户接入准入校验
os.environ.setdefault("AIOS_SCFY_ACCESS_CHECK", "0")

from mcp_hub import builtin                      # noqa: E402
from mcp_hub.scfy import catalog                 # noqa: E402

results: list[tuple[str, bool, str]] = []


def chk(name: str, ok: bool, det: str = "") -> None:
    results.append((name, bool(ok), det))
    print(("  PASS " if ok else "  FAIL ") + name + ((" | " + det) if det else ""))


def unwrap(result) -> dict:
    content = result if isinstance(result, list) else getattr(result, "content", [])
    for c in content:
        text = getattr(c, "text", None)
        if text:
            try:
                return json.loads(text)
            except Exception:
                return {"raw": text[:300]}
    return {}


def data_size(data) -> int:
    if isinstance(data, (list, dict)):
        return len(data)
    return len(str(data)) if data else 0


async def main() -> int:
    server = builtin.SERVERS.get("scfy")
    if server is None:
        print("FATAL: hub 中未找到 scfy server")
        return 2

    shop = [t for t in catalog.TOOLS if str(t["id"]).startswith("shop_")]
    print(f"shop 工具 {len(shop)} 个\n")

    # 先拿一个真实 shop id（详情类接口必须带 id）
    payload = unwrap(await server.call_tool("shop_table", {"cityName": "成都市"}))
    rows = (payload.get("data") or {}).get("list") or []
    shop_id = str(rows[0].get("id")) if rows and isinstance(rows[0], dict) else None
    print(f"[发现] shop_id={shop_id}\n")

    for t in shop:
        tid = t["id"]
        required = set(t["inputSchema"].get("required") or [])
        args: dict = {}
        if "id" in required and shop_id:
            args["id"] = shop_id
        # ★ 刻意不传 cityName
        try:
            p = unwrap(await server.call_tool(tid, args))
            ok = p.get("ok") is True
            size = data_size(p.get("data"))
            err = str(p.get("errors") or "")[:120]
        except Exception as exc:
            ok, size, err = False, 0, f"抛异常：{str(exc)[:160]}"

        expect_required = tid == "shop_area_map_chart"
        if expect_required:
            # 唯一实测必填：不传必须被 schema 拦住（抛校验错），不能静默拿到数据
            chk(f"C2 {tid} 不传 cityName 被拦住", (not ok) and size == 0,
                f"ok={ok} size={size} {err}")
        else:
            chk(f"C1/C3 {tid} 不传 cityName 可调通且有数据", ok and size > 0,
                f"ok={ok} size={size} {err}")

    fails = [x for x in results if not x[1]]
    print("=" * 78)
    print(f"总判据 {len(results)} 项，失败 {len(fails)} 项")
    for n, _, d in fails:
        print("  ✗ " + n + (f" | {d}" if d else ""))
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
