# -*- coding: utf-8 -*-
"""端到端 AI 问答测速/测质（本地联调）。

链路：Java 登录 scfy 账号 → 直连 agent /internal/v1/runs（服务 JWT）→ 解析 SSE。
用法（仓库根目录）：
    ./agent/.venv/Scripts/python.exe scripts/_eval_ai_answers.py --agent http://127.0.0.1:8001
    ./agent/.venv/Scripts/python.exe scripts/_eval_ai_answers.py --agent http://127.0.0.1:8001 --thinking deep
"""
from __future__ import annotations

import argparse
import json
import re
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

# 用户明确要求（2026-12-10）：这些不确定性/来源过程说明不得出现在用户答案里。
FORBIDDEN = ("本次未命中", "未经非遗库核验", "未经四川非遗数据库核验",
             "以下内容来自公开检索", "联网资料未经")

QUESTIONS = [
    ("工坊分布与类别", "四川非遗工坊的分布和类别情况怎么样？",
     ("工坊", "分布", "类别")),
    ("蜀锦传承人", "蜀锦是谁在传？", ("蜀锦", "传承人")),
    ("自贡彩灯工坊", "自贡彩灯有哪些相关工坊？", ("自贡", "彩灯", "工坊")),
    ("樊德然的项目", "樊德然是哪项非遗的传承人？", ("樊德然", "糖")),
    ("泸州国家级项目", "泸州有哪些国家级非遗项目？", ("泸州", "国家级")),
    ("国家级项目数量", "四川有多少国家级非遗项目？", ("153", "国家级")),
    ("成都漆艺关系", "成都漆艺有哪些工坊和传承人？", ("成都漆艺", "工坊")),
    ("库外问题（兜底）", "四川非遗里有三星堆相关的项目吗？", ()),
]


def login() -> tuple[str, dict]:
    r = httpx.post(JAVA + "/api/v1/auth/login", json=ACC, timeout=30,
                   trust_env=False)
    body = r.json()
    if body.get("code") != 0:
        raise SystemExit(f"登录失败：{body}")
    data = body["data"]
    return data["accessToken"], data["user"]


def _text_of(obj: dict) -> str:
    d = obj.get("data") if isinstance(obj.get("data"), dict) else obj
    for key in ("content", "text", "delta"):
        value = d.get(key) if isinstance(d, dict) else None
        if isinstance(value, str):
            return value
    return ""


def run_one(agent: str, token: str, svc: str, user: dict, idx: int,
            title: str, question: str, expect: tuple[str, ...],
            thinking: bool | None) -> dict:
    run_id = f"eval-{int(time.time() * 1000)}-{idx}"
    body = {
        "run_id": run_id,
        "conversation_id": idx + 1,
        "text": question,
        "user_context": {
            "user_id": user["id"],
            "tenant_id": user["tenantId"],
            "username": user.get("username"),
            "roles": user.get("roles") or [],
            "trace_id": run_id,
        },
        "user_token": token,
        "kb_on": False,
        "thinking": thinking,
    }
    headers = {"Authorization": "Bearer " + svc,
               "Content-Type": "application/json",
               "Accept": "text/event-stream"}

    started = time.perf_counter()
    ttfb = None
    events = 0
    completed = ""
    deltas: list[str] = []
    tools: set[str] = set()
    kinds: dict[str, int] = {}

    with httpx.stream("POST", agent + "/internal/v1/runs", json=body,
                      headers=headers, timeout=httpx.Timeout(240, connect=10),
                      trust_env=False) as resp:
        if resp.status_code != 200:
            return {"title": title, "question": question, "error": f"HTTP {resp.status_code}",
                    "elapsed": time.perf_counter() - started}
        kind = None
        for line in resp.iter_lines():
            if line.startswith("event:"):
                kind = line[6:].strip()
                kinds[kind] = kinds.get(kind, 0) + 1
                continue
            if not line.startswith("data:"):
                continue
            try:
                obj = json.loads(line[5:].strip())
            except Exception:  # noqa: BLE001
                continue
            events += 1
            if kind:
                obj.setdefault("type", kind)
            chunk = _text_of(obj)
            if chunk:
                if ttfb is None:
                    ttfb = time.perf_counter() - started
                if (obj.get("type") or kind) == "message.completed":
                    completed = chunk
                elif "delta" in str(obj.get("type") or kind) or "message.delta" == kind:
                    deltas.append(chunk)
                elif not completed:
                    deltas.append(chunk)
            blob = json.dumps(obj, ensure_ascii=False)
            for m in re.finditer(
                    r"heritage_workshop_query|heritage_query|ich_search|"
                    r"mcp__scfy__[a-z0-9_]+", blob):
                tools.add(m.group(0))

    elapsed = time.perf_counter() - started
    answer = completed or "".join(deltas)
    hits = [word for word in expect if word in answer]
    forbidden = [word for word in FORBIDDEN if word in answer]
    quality = len(hits) == len(expect) and not forbidden
    return {
        "title": title, "question": question, "elapsed": elapsed,
        "ttfb": ttfb, "events": events, "kinds": kinds,
        "tools": sorted(tools), "answer": answer,
        "expect": list(expect), "hits": hits,
        "forbidden": forbidden, "quality": quality,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", default="http://127.0.0.1:8001")
    ap.add_argument("--thinking", choices=["fast", "deep", "default"], default="fast")
    ap.add_argument("--only", type=int, default=None, help="只跑第 N 个问题（从 0 开始）")
    ap.add_argument("--question", default="", help="只问这一句（覆盖内置问题集）")
    args = ap.parse_args()
    thinking = {"fast": False, "deep": True, "default": None}[args.thinking]

    token, user = login()
    svc = issue("server", SERVICE_SECRET)
    print(f"agent={args.agent} mode={args.thinking} user={user.get('username')} "
          f"tenant={user.get('tenantId')}")

    if args.question:
        cases = [("自定义问题", args.question, ())]
    else:
        cases = QUESTIONS if args.only is None else [QUESTIONS[args.only]]
    rows = []
    for i, (title, question, expect) in enumerate(cases):
        row = run_one(args.agent, token, svc, user, i, title, question, expect, thinking)
        rows.append(row)
        if row.get("error"):
            print(f"\n[FAIL] {title}: {row['error']}")
            continue
        ttfb = f"{row['ttfb'] * 1000:.0f}ms" if row["ttfb"] is not None else "-"
        print(f"\n[{title}] total={row['elapsed']:.2f}s ttfb={ttfb} "
              f"events={row['events']} tools={row['tools']}")
        print("quality:", "PASS" if row["quality"] else "FAIL",
              f"hits={row['hits']} expect={row['expect']} "
              f"forbidden={row.get('forbidden')}")
        print("answer:", row["answer"][:1200].replace("\n", " "))

    out = ROOT / "logs" / "tmp" / f"ai_eval_{args.thinking}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    ok = [r for r in rows if not r.get("error")]
    if not ok:
        print("\nALL REQUESTS FAILED")
        return 1
    avg = sum(r["elapsed"] for r in ok) / len(ok)
    ttfbs = [r["ttfb"] for r in ok if r["ttfb"] is not None]
    print(f"\nSUMMARY n={len(ok)} avg={avg:.2f}s "
          f"avg_ttfb={(sum(ttfbs)/len(ttfbs)):.2f}s" if ttfbs else
          f"\nSUMMARY n={len(ok)} avg={avg:.2f}s")
    print("saved:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
