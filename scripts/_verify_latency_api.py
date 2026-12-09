#!/usr/bin/env python3
"""docs/126 §2 耗时 SLA 的 API 层抽样（不经 H5 的自动换人重发路径）。

H5 量具在「intent 判定换人 → cancel + 重发」时会把两次 run 混成一次，
首轮抽样出现 30s 空样本（不是产品慢，是量具错配）。本脚本直接从 SSE 帧
取时间戳，口径与 docs/126 §0 的「SSE 帧」观测源一致。

指标：端到端 P95 ≤15s、首字 TTFB P95 ≤3s、同问句二次 ≤0.5s。
用法：agent/.venv/Scripts/python.exe scripts/_verify_latency_api.py
"""
from __future__ import annotations

import json
import statistics
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8080"
OUT = ROOT / "docs" / "screenshots" / "latency-sla-2026-12-09"
OUT.mkdir(parents=True, exist_ok=True)
QUESTIONS = [
    "四川省国家级非遗代表性项目一共有多少个？",
    "成都市有哪些国家级非遗项目",
    "四川非遗代表性传承人有多少位",
    "四川省非遗项目分几大类",
    "甘孜州有哪些非遗项目",
    "蜀锦是哪个级别的非遗项目",
]


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    pos = (len(v) - 1) * q
    lo, hi = int(pos), min(int(pos) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def login() -> str:
    with httpx.Client(timeout=15, trust_env=False) as c:
        r = c.post(BASE + "/api/v1/auth/login",
                   json={"username": "scfy", "password": "000000"})
        r.raise_for_status()
        body = r.json()
    if body.get("code") not in (0, None):
        raise RuntimeError(f"登录失败：{body}")
    return body["data"]["accessToken"]


def one_run(token: str, question: str) -> dict:
    """两阶段接口：POST /conversations/{id}/runs → GET /runs/{id}/events(SSE)。"""
    headers = {"Authorization": "Bearer " + token}
    with httpx.Client(timeout=20, trust_env=False) as c:
        cr = c.post(BASE + "/api/v1/conversations", headers=headers,
                    json={"title": "SLA 抽样", "appCode": "aios-client", "workerId": None})
        cr.raise_for_status()
        conv = cr.json().get("data")
        conv_id = conv if isinstance(conv, (int, str)) else (conv or {}).get("id")
        if not conv_id:
            return {"error": f"建会话无 id: {str(conv)[:120]}", "completed": False}
        body = {"text": question, "context": {}, "model_ref": "default", "thinking": False}
        rr = c.post(BASE + "/api/v1/conversations/" + str(conv_id) + "/runs",
                    headers=headers, json=body)
        if rr.status_code != 200:
            return {"error": f"建 run HTTP {rr.status_code}: {rr.text[:300]}",
                    "completed": False}
        rr.raise_for_status()
        rd = rr.json().get("data") or {}
        run_id = rd if isinstance(rd, (int, str)) else (rd.get("runId") or rd.get("run_id") or "")
        if not run_id:
            return {"error": f"建 run 无 id: {str(rd)[:120]}", "completed": False}

        t0 = time.perf_counter()
        first = None
        done = None
        chunks = 0
        with c.stream("GET", BASE + "/api/v1/runs/" + str(run_id) + "/events",
                      headers={**headers, "Accept": "text/event-stream"},
                      timeout=45) as resp:
            if resp.status_code != 200:
                return {"error": f"SSE HTTP {resp.status_code}", "completed": False}
            event = ""
            for line in resp.iter_lines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    if event == "message.delta":
                        if first is None:
                            first = time.perf_counter() - t0
                        chunks += 1
                    elif event == "message.completed":
                        done = time.perf_counter() - t0
                        break
    end = done if done is not None else time.perf_counter() - t0
    return {"total_s": round(end, 2), "ttfb_s": round(first or end, 2),
            "run_id": str(run_id), "chunks": chunks, "completed": done is not None}


def main() -> int:
    token = login()
    samples: list[dict] = []
    for q in QUESTIONS:
        for rnd in (1, 2):
            s = one_run(token, q)
            s.update({"q": q, "round": rnd})
            samples.append(s)
            if s.get("error"):
                print(f"  r{rnd} ERROR {s['error']}  {q}", flush=True)
            else:
                print(f"  r{rnd} {s.get('total_s', 0):>6.2f}s "
                      f"(首字 {s.get('ttfb_s', 0):.2f}s, {s.get('chunks', 0)} 片) {q}",
                      flush=True)

    ok = [s for s in samples if s.get("completed")]
    totals = [s["total_s"] for s in ok]
    ttfbs = [s["ttfb_s"] for s in ok]
    cached = [s for s in samples if s["round"] == 2 and s.get("total_s", 99) <= 0.5]
    report = {
        "source": "SSE /api/v1/runs (H5 自动换人路径之外)",
        "samples": samples,
        "summary": {
            "completed": len(ok), "planned": len(samples),
            "total_p50_s": round(pct(totals, 0.5), 2),
            "total_p95_s": round(pct(totals, 0.95), 2),
            "ttfb_p95_s": round(pct(ttfbs, 0.95), 2),
            "cache_hits": len(cached),
            "cold_avg_s": round(statistics.mean([s["total_s"] for s in ok if s["round"] == 1]), 2)
                          if any(s["round"] == 1 for s in ok) else 0,
            "warm_avg_s": round(statistics.mean([s["total_s"] for s in ok if s["round"] == 2]), 2)
                          if any(s["round"] == 2 for s in ok) else 0,
        },
    }
    (OUT / "api-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    s = report["summary"]
    checks = [
        ("A1 全部样本完成", s["completed"] == s["planned"], f"{s['completed']}/{s['planned']}"),
        ("A2 端到端 P95 ≤15s", s["total_p95_s"] <= 15, f"{s['total_p95_s']}s"),
        ("A3 首字 TTFB P95 ≤3s", s["ttfb_p95_s"] <= 3, f"{s['ttfb_p95_s']}s"),
        ("A4 至少一次缓存命中 ≤0.5s", s["cache_hits"] >= 1, f"{s['cache_hits']} 次"),
    ]
    for name, passed, detail in checks:
        print(("PASS  " if passed else "FAIL  ") + name + "  -- " + detail)
    print(f"\nP50={s['total_p50_s']}s P95={s['total_p95_s']}s "
          f"TTFB-P95={s['ttfb_p95_s']}s 冷/温均值={s['cold_avg_s']}/{s['warm_avg_s']}s")
    print(f"报告：{OUT / 'api-report.json'}")
    return 1 if any(not p for _, p, _ in checks) else 0


if __name__ == "__main__":
    raise SystemExit(main())
