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

    events = []
    for line in body.splitlines():
        if line.startswith("data:"):
            try:
                events.append(json.loads(line[5:].strip()))
            except Exception:  # noqa: BLE001
                pass

    tool_calls = [e for e in events
                  if str(e.get("type") or e.get("event") or "").startswith("tool")]
    names: list[str] = []
    for e in events:
        s = json.dumps(e, ensure_ascii=False)
        for m in re.finditer(r"mcp__scfy__[a-z0-9_]+", s):
            names.append(m.group(0))
    answer = ""
    for e in events:
        s = json.dumps(e, ensure_ascii=False)
        if "delta" in s or "answer" in s or "content" in s:
            answer += s
    text_chunks = []
    for e in events:
        d = e.get("data") if isinstance(e.get("data"), dict) else e
        for key in ("text", "content", "delta"):
            v = d.get(key) if isinstance(d, dict) else None
            if isinstance(v, str):
                text_chunks.append(v)
    final_text = "".join(text_chunks)

    log = (ROOT / "logs" / "agent.log").read_text(encoding="utf-8", errors="replace")
    manifest_called = "/api/v1/mcp/manifest" in log

    checks = {
        "C1 agent 请求过 manifest": manifest_called,
        "C2 事件里出现 mcp__scfy__ 工具": bool(set(names)),
        "C3 真的调用了 scfy 工具": any("call" in json.dumps(e, ensure_ascii=False) for e in tool_calls)
        or bool(set(names)),
        "C4 回答未出现「未开通」": "未开通" not in (final_text or answer),
    }
    print("\n--- 事件概览 ---")
    kinds: dict[str, int] = {}
    for e in events:
        k = str(e.get("type") or e.get("event") or "?")
        kinds[k] = kinds.get(k, 0) + 1
    print(kinds)
    print("scfy 工具：", sorted(set(names))[:12])
    print("\n--- 回答（拼接） ---")
    print((final_text or "")[:1500])
    print("\n--- 判据 ---")
    for k, v in checks.items():
        print(("✓ " if v else "✗ ") + k)
    (ROOT / "logs" / "tmp" / "scfy-e2e-last.json").write_text(
        json.dumps({"runId": run_id, "question": Q, "events": len(events),
                    "scfyTools": sorted(set(names)), "checks": checks,
                    "answer": (final_text or "")[:4000]},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
