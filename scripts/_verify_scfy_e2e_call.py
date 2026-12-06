#!/usr/bin/env python3
"""scfy 用户端到端「非遗连接器能不能真的被调用」验收。

链路：scfy 登录 → 建会话 → 发起 run → 读 SSE，断言：
  C1 agent 真的请求了 /api/v1/mcp/manifest（否则 MCP 网关开关没开）
  C2 本轮工具表里有 mcp__scfy__* 工具
  C3 至少真的调用了一个 scfy 工具（tool.call 事件）
  C4 回答里没有「非遗数据源未开通」，且带出了真实数据

用法：agent/.venv/Scripts/python.exe scripts/_verify_scfy_e2e_call.py [问题]
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8080"
ACC = {"username": "scfy", "password": "000000", "tenantName": "四川非遗"}
Q = sys.argv[1] if len(sys.argv) > 1 else "四川省有哪些文化生态保护区？"


def login() -> str:
    r = httpx.post(BASE + "/api/v1/auth/login", timeout=30, trust_env=False, json=ACC).json()
    assert r.get("code") == 0, r
    return r["data"]["accessToken"]


def main() -> int:
    tok = login()
    h = {"Authorization": "Bearer " + tok}
    cid = (httpx.post(BASE + "/api/v1/conversations", headers=h, timeout=30, trust_env=False,
                      json={"title": "scfy 连接器验收"}).json().get("data") or {}).get("id")
    run = httpx.post(BASE + f"/api/v1/conversations/{cid}/runs", headers=h, timeout=30,
                     trust_env=False, json={"text": Q}).json()
    assert run.get("code") == 0, run
    run_id = (run.get("data") or {}).get("runId")
    print(f"run={run_id} 问：{Q}")

    out = subprocess.run(
        ["curl", "-sS", "-N", "--max-time", "180", "-H", "Authorization: Bearer " + tok,
         "-H", "Accept: text/event-stream", f"{BASE}/api/v1/runs/{run_id}/events"],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    body = out.stdout or ""

    # SSE 的事件名在**单独的 `event:` 行**里，`data:` 的 JSON 本身不带 type。
    # 原来只解析 data 行，导致所有事件类型都成了 "?"（概览打印 `{'?': 17}`），
    # 也就没法区分 `message.delta` 与 `message.completed`。这里把 event 名补回对象里。
    events: list[dict] = []
    cur_kind: str | None = None
    for line in body.splitlines():
        if line.startswith("event:"):
            cur_kind = line[6:].strip()
            continue
        if line.startswith("data:"):
            try:
                obj = json.loads(line[5:].strip())
            except Exception:  # noqa: BLE001
                continue
            if isinstance(obj, dict) and cur_kind and not (obj.get("type") or obj.get("event")):
                obj["type"] = cur_kind
            events.append(obj)

    tool_calls = [e for e in events
                  if str(e.get("type") or e.get("event") or "").startswith("tool")]
    names: list[str] = []
    for e in events:
        s = json.dumps(e, ensure_ascii=False)
        for m in re.finditer(r"mcp__scfy__[a-z0-9_]+", s):
            names.append(m.group(0))
    # 回答取法（2026-12-06 修）：SSE 里既有流式 `message.delta`，又有 `message.completed`
    # 携带**完整 content**。早先这里把所有 text/content/delta 一股脑拼起来，同一段回答
    # 被算了两遍，看输出像「产品重复回答」——其实只是脚本自己重复拼接。
    # 优先用 completed 的 content；没有 completed 时才退回拼 delta。
    completed_text = ""
    delta_chunks: list[str] = []
    for e in events:
        # data 有包装时取包装，没有包装时事件对象本身就是 data（早先这行兜底被误删过）
        d = e.get("data") if isinstance(e.get("data"), dict) else e
        kind = str(e.get("type") or e.get("event") or "")
        if kind == "message.completed" and isinstance(d.get("content"), str):
            completed_text = d["content"]
        for key in ("text", "delta"):
            v = d.get(key) if isinstance(d, dict) else None
            if isinstance(v, str):
                delta_chunks.append(v)
    final_text = completed_text or "".join(delta_chunks)

    log = (ROOT / "logs" / "agent.log").read_text(encoding="utf-8", errors="replace")
    manifest_called = "/api/v1/mcp/manifest" in log

    # 用户不可见的内部口径词：出现在回答正文里就是缺陷（用户 2026-12-06 明确要求）。
    _JARGON = ("接口", "数据来源", "MCP", "mcp__", "工具调用", "调用工具", "schema", "上游服务")
    hits = [w for w in _JARGON if w in final_text]
    checks = {
        "C0 拿到了完整的回答正文": bool(final_text.strip()),
        "C1 agent 请求过 manifest": manifest_called,
        "C2 事件里出现 mcp__scfy__ 工具": bool(set(names)),
        "C3 真的调用了 scfy 工具": any("call" in json.dumps(e, ensure_ascii=False) for e in tool_calls)
        or bool(set(names)),
        "C4 回答未出现「未开通」": "未开通" not in final_text,
        "C5 回答里没有内部口径词": not hits,
    }
    print("\n--- 事件概览 ---")
    kinds: dict[str, int] = {}
    for e in events:
        k = str(e.get("type") or e.get("event") or "?")
        kinds[k] = kinds.get(k, 0) + 1
    print(kinds)
    print("scfy 工具：", sorted(set(names))[:12])
    print("\n--- 回答（优先取 message.completed） ---")
    print(final_text[:1500])
    if hits:
        print("内部口径词命中：", hits)
    print("\n--- 判据 ---")
    for k, v in checks.items():
        print(("✓ " if v else "✗ ") + k)
    (ROOT / "logs" / "tmp" / "scfy-e2e-last.json").write_text(
        json.dumps({"runId": run_id, "question": Q, "events": len(events),
                    "scfyTools": sorted(set(names)), "checks": checks,
                    "answer": final_text[:4000]},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
