# -*- coding: utf-8 -*-
"""2026-12-06：验证扩充后的 scfy MCP 目录 —— 工具数 69→84，且 15 个新工具能真的返回数据。

两层验证（缺一层都不算通过）：
  L1 hub 进程内直调 `_call`（AIOS_SCFY_ACCESS_CHECK=0 跳过租户准入）—— 证明工具本身通、数据非空；
  L2 经 MCP 协议 tools/list —— 证明 agent 侧能看到 84 个工具（这才是用户端真正的口径）。

为什么必须两层：L1 只证明「接口能调」，L2 才证明「模型拿得到」。目录导出对了但 hub 没重启，
L2 会停在 69 —— 那种情况 L1 反而可能通过（若直接读 catalog.json）。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

os.environ["AIOS_SCFY_ACCESS_CHECK"] = "0"
os.environ.setdefault("AIOS_SCFY_BASE_URL", "http://192.168.0.205:16060/scfy")

sys.path.insert(0, str(Path("D:/aios/mcp-hub").resolve()))

from mcp_hub.scfy import catalog, server  # noqa: E402

NEW_TOOLS = [
    "learning_facilities_num",
    "learning_facilities_area_count",
    "rescue_num",
    "rescue_record_type_list",
    "rescue_people_and_fund",
    "rescue_object_data",
    "rescue_outcome_list",
    "image_video_inheritor_info",
    "image_video_platform_list",
    "image_video_platform_stats",
    "eco_pager_image",
    "health_base_detail",
    "inheritor_type_circular",
    "inheritor_type_circular_info_list",
    "nmch_project_type_circular_info_list",
]

# 真实 id（来自探测：image_stat_list / eco_area_top_list / health_base_list）
ARGS = {
    "image_video_inheritor_info": {"videoId": "1000002"},
    "image_video_platform_list": {"videoId": "1000002"},
    "image_video_platform_stats": {"videoId": "1000002"},
    "eco_pager_image": {"ecologicalAreaId": "5f199a336e2e44efab9c5541f4138fe9"},
    "health_base_detail": {"addrId": "1"},
    "inheritor_type_circular": {"area": "成都市"},
    "inheritor_type_circular_info_list": {"area": "成都市", "pageNum": 1, "pageSize": 3},
    "nmch_project_type_circular_info_list": {"area": "成都市", "pageNum": 1, "pageSize": 3},
}


def brief(data, limit=150):
    if isinstance(data, dict):
        return "{" + ", ".join(f"{k}={brief(v, 40)}" for k, v in list(data.items())[:6]) + "}"
    if isinstance(data, list):
        return f"list[{len(data)}]" + (f" {str(data[0])[:limit]}" if data else "")
    return str(data)[:limit]


async def main() -> int:
    print(f"[catalog] tool_count={catalog.tool_count()}  base={catalog.base_url()}")
    ok = True

    # ---------- L1：hub 进程内直调 ----------
    print("\n===== L1 进程内直调（真实数据）=====")
    for tid in NEW_TOOLS:
        if tid not in catalog.BY_NAME:
            print(f"  ✗ {tid}: 不在目录里")
            ok = False
            continue
        res = await server._call(tid, **ARGS.get(tid, {}))
        good = bool(res.get("ok")) and res.get("data") not in (None, [], {})
        mark = "✓" if good else "✗"
        if not good:
            ok = False
        print(f"  {mark} {tid}: ok={res.get('ok')} errors={res.get('errors')}")
        print(f"      data={brief(res.get('data'))}")
        if res.get("piiMasked"):
            print(f"      已脱敏 {res['piiMasked']} 处")

    # ---------- L2：MCP 协议 tools/list ----------
    print("\n===== L2 MCP 协议 tools/list =====")
    import httpx
    url = "http://127.0.0.1:8099/mcp/scfy"
    headers = {"Accept": "application/json, text/event-stream",
               "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18",
                               "capabilities": {},
                               "clientInfo": {"name": "verify", "version": "1"}}}
            r = await c.post(url, json=init, headers=headers)
            sid = r.headers.get("mcp-session-id")
            h2 = dict(headers)
            if sid:
                h2["mcp-session-id"] = sid
            await c.post(url, json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                         headers=h2)
            r = await c.post(url, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                             headers=h2)
            body = r.text
            if body.startswith("event:"):
                for line in body.splitlines():
                    if line.startswith("data:"):
                        body = line[5:].strip()
                        break
            payload = json.loads(body)
            names = [t["name"] for t in payload["result"]["tools"]]
            print(f"  tools/list 返回 {len(names)} 个工具")
            missing = [t for t in NEW_TOOLS if f"scfy__{t}" not in names
                       and t not in names]
            print(f"  新工具缺失：{missing or '无'}")
            if missing or len(names) < 84:
                ok = False
            # 抽查一个工具的 schema
            for t in payload["result"]["tools"]:
                if t["name"].endswith("eco_pager_image"):
                    print(f"  eco_pager_image schema={json.dumps(t['inputSchema'], ensure_ascii=False)[:220]}")
    except Exception as exc:  # noqa: BLE001
        print(f"  ✗ MCP tools/list 失败：{type(exc).__name__}: {exc}")
        ok = False

    print(f"\n[结果] {'全部通过' if ok else '存在失败项'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
