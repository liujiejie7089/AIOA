# -*- coding: utf-8 -*-
"""单问分段计时：把「用户等了 47 秒」拆成看得见的几段。

背景（2026-12-11 用户反馈）：同一道题 DeepSeek 官方 7 秒返回，我们 47 秒。
模型本身不是瓶颈 ⇒ 多出来的时间一定花在我们自己的链路上。这个脚本把一次
run 的 SSE 时间轴原样打出来，配合 agent 日志里的阶段行，定位哪一段最贵。

用法（仓库根目录）：
    ./agent/.venv/Scripts/python.exe scripts/_profile_answer_latency.py \
        --agent http://127.0.0.1:8000 --question "四川有多少国家级非遗项目？" --thinking deep
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from aios_ai.security.service_jwt import issue  # noqa: E402

JAVA = "http://127.0.0.1:8080"
ACC = {"username": "scfy", "password": "000000", "tenantName": "四川非遗"}
SERVICE_SECRET = "aios-dev-service-jwt-secret-please-change"


def login() -> tuple[str, dict]:
    r = httpx.post(JAVA + "/api/v1/auth/login", json=ACC, timeout=30, trust_env=False)
    body = r.json()
    if body.get("code") != 0:
        raise SystemExit(f"登录失败：{body}")
    data = body["data"]
    return data["accessToken"], data["user"]


def _text_of(obj: dict) -> str:
    d = obj.get("data") if isinstance(obj.get("data"), dict) else obj
    for key in ("content", "text", "delta"):
        v = d.get(key) if isinstance(d, dict) else None
        if isinstance(v, str):
            return v
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", default="http://127.0.0.1:8000")
    ap.add_argument("--question", required=True)
    ap.add_argument("--thinking", choices=["fast", "deep", "default"], default="deep")
    ap.add_argument("--kb", action="store_true", help="打开知识库（默认关，贴近真机快捷问）")
    ap.add_argument("--show-tool-result", action="store_true", help="打印 tool.result 原文")
    ap.add_argument("--show-answer", action="store_true", help="打印完成帧正文全文")
    args = ap.parse_args()
    thinking = {"fast": False, "deep": True, "default": None}[args.thinking]

    token, user = login()
    svc = issue("server", SERVICE_SECRET)
    run_id = f"prof-{int(time.time() * 1000)}"
    body = {
        "run_id": run_id,
        "conversation_id": 999001,
        "text": args.question,
        "user_context": {
            "user_id": user["id"], "tenant_id": user["tenantId"],
            "username": user.get("username"), "roles": user.get("roles") or [],
            "trace_id": run_id,
        },
        "user_token": token,
        "kb_on": bool(args.kb),
        "thinking": thinking,
    }
    headers = {"Authorization": "Bearer " + svc,
               "Content-Type": "application/json", "Accept": "text/event-stream"}

    print(f"run_id={run_id} mode={args.thinking} kb={args.kb}")
    print(f"Q: {args.question}\n")

    t0 = time.perf_counter()
    marks: dict[str, tuple[float, str]] = {}   # 事件名 → (首次到达秒, 摘要)
    counts: dict[str, int] = {}
    completed = ""
    usage: dict = {}
    # 思考片按「工具调用之前 / 之后」分两桶：最终轮思考是深度模式最大的一段开销，
    # 只有分开统计才知道该压哪一段（2026-12-11 剖析）。
    think_pre: list[str] = []
    think_post: list[str] = []
    saw_tool = False

    def mark(kind: str, note: str = "") -> None:
        counts[kind] = counts.get(kind, 0) + 1
        if kind not in marks:
            marks[kind] = (time.perf_counter() - t0, note)

    with httpx.stream("POST", args.agent + "/internal/v1/runs", json=body,
                      headers=headers, timeout=httpx.Timeout(300, connect=10),
                      trust_env=False) as resp:
        if resp.status_code != 200:
            print(f"HTTP {resp.status_code}")
            return 1
        kind = None
        for line in resp.iter_lines():
            if line.startswith("event:"):
                kind = line[6:].strip()
                continue
            if not line.startswith("data:"):
                continue
            try:
                obj = json.loads(line[5:].strip())
            except Exception:                      # noqa: BLE001
                continue
            if kind:
                obj.setdefault("type", kind)
            etype = str(obj.get("type") or kind or "")
            if etype == "run.started":
                mark("run.started", json.dumps(obj, ensure_ascii=False)[:120])
            elif etype == "think.delta":
                (think_post if saw_tool else think_pre).append(_text_of(obj))
                mark("think.delta 首片", _text_of(obj)[:40])
            elif etype == "message.delta":
                mark("message.delta 首片（正文 TTFB）", _text_of(obj)[:40])
            elif etype == "message.completed":
                completed = _text_of(obj)
                usage = obj.get("usage") or (obj.get("data") or {}).get("usage") or {}
                mark("message.completed", f"{len(completed)} 字")
            elif etype == "run.completed":
                mark("run.completed")
            elif etype == "tool.call":
                saw_tool = True
                mark(etype, json.dumps(obj, ensure_ascii=False)[:100])
            elif etype == "tool.result":
                mark(etype, json.dumps(obj, ensure_ascii=False)[:100])
                if args.show_tool_result:
                    print("\n—— tool.result 原文 ——")
                    print(json.dumps(obj, ensure_ascii=False)[:12000])
                    print()
            else:
                blob = json.dumps(obj, ensure_ascii=False)
                mark(etype or "?", blob[:100])

    total = time.perf_counter() - t0
    print("—— 时间轴（每类事件只记首片，括号内为该类帧数）——")
    for kind, (sec, note) in sorted(marks.items(), key=lambda kv: kv[1][0]):
        print(f"  {sec:7.2f}s  {kind:<34} x{counts[kind]:<5} {note}")
    print(f"\n总耗时 {total:.2f}s")
    if usage:
        print(f"usage（跨轮累加）：{json.dumps(usage, ensure_ascii=False)}")

    pre = "".join(think_pre).strip()
    post = "".join(think_post).strip()
    print(f"\n—— 思考分段 ——")
    print(f"  工具调用前：{len(think_pre)} 片 / {len(pre)} 字")
    print(f"  工具调用后（最终轮）：{len(think_post)} 片 / {len(post)} 字")
    if post:
        print(f"  最终轮思考开头：{post[:160]}")
        print(f"  最终轮思考结尾：{post[-160:]}")

    # 重复块自检：同一段落是否出现多次（用户 2026-12-11 截图的缺陷）
    if completed:
        if args.show_answer:
            print("\n—— 完成帧正文 ——")
            print(completed)
            print()
        paras = [p.strip() for p in completed.split("\n\n") if len(p.strip()) >= 40]
        dup = {p[:30] for p in paras if paras.count(p) > 1}
        print(f"\n完成帧正文 {len(completed)} 字 / {len(paras)} 个长块 / 重复块 {len(dup)} 个")
        for d in dup:
            print(f"  重复：{d}…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
