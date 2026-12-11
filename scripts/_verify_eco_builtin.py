# -*- coding: utf-8 -*-
"""生态保护区内置编排工具验收（2026-12-11）。

★ 真机现象：同一问句「羌族保护区五县国家级/省级项目」首次查不到、再查就有。
根因：模型自选工具，选中 eco_road_data（按县编码恒返 0 行、code=0 不报错）就答
「未取得」，选中 eco_tourist_county_data 才有数据 —— 五轮复现黑水县反复缺失。

修复：内置 heritage_eco_query 确定性逐县查权威接口；intent_filter 在生态族问句
且内置工具在场时硬闸屏蔽 eco_road_data / eco_road_distribute。

判据（每轮、关缓存）：
  T1 调用了 heritage_eco_query
  T2 没有调用 mcp__scfy__eco_road_data / eco_road_distribute
  T3 正文五个县都不出现「未取得/暂无该维度数据」
  T4 五县国家级与省级都有数字（国内权威计数）

用法：agent/.venv/Scripts/python.exe scripts/_verify_eco_builtin.py [轮数=5]
前置：Java :8080 / agent :8000 / hub :8099；账号 scfy/000000。
"""
from __future__ import annotations

import json
import os
import re
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx

API = "http://127.0.0.1:8080/api/v1"
USER = ("scfy", "000000")
QUESTION = ("请整理羌族文化生态保护区内国家级与省级非遗项目，"
            "列出汶川县、松潘县、黑水县、茂县、理县各有几个。")
COUNTIES = ("汶川县", "松潘县", "黑水县", "茂县", "理县")
ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 5
GAP_RE = re.compile(r"未取得|暂无该维度数据|未获取|没有取得")
results: list[tuple[str, bool, str]] = []


def chk(name: str, ok: bool, det: str = "") -> None:
    results.append((name, bool(ok), det))
    print(("  PASS " if ok else "  FAIL ") + name + ((" | " + det) if det else ""))


def run_once(c: httpx.Client, q: str) -> dict:
    cid = c.post(API + "/conversations", json={"title": "eco-builtin-verify"}).json()["data"]["id"]
    body = {"text": q, "context": {}, "model_ref": None, "thinking": False,
            "kb_on": True, "disabled_connectors": []}
    r = c.post(f"{API}/conversations/{cid}/runs", json=body).json()
    if r.get("code") != 0:
        return {"_fail": json.dumps(r, ensure_ascii=False)[:200]}
    rid = r["data"].get("runId") or r["data"].get("id")
    txt, final, cache = "", "", False
    calls: list[str] = []
    with c.stream("GET", f"{API}/runs/{rid}/events",
                  headers={"Accept": "text/event-stream"}) as resp:
        buf = ""
        for chunk in resp.iter_text():
            buf += chunk
            while "\n\n" in buf:
                frame, buf = buf.split("\n\n", 1)
                ev, data = "", ""
                for ln in frame.split("\n"):
                    if ln.startswith("event:"):
                        ev = ln[6:].strip()
                    elif ln.startswith("data:"):
                        data += ln[5:].strip()
                if not ev:
                    continue
                try:
                    p = json.loads(data) if data else {}
                except Exception:
                    p = {}
                if ev == "message.delta":
                    txt += p.get("text") or ""
                elif ev == "message.completed":
                    final = p.get("content") or ""
                elif ev == "tool.call":
                    nm = p.get("name") or p.get("tool") or p.get("toolName")
                    if nm:
                        calls.append(str(nm))
                elif ev == "run.completed":
                    cache = bool(p.get("answer_cache_hit"))
    return {"rid": rid, "cache": cache, "text": final or txt, "calls": calls}


def main() -> int:
    c = httpx.Client(trust_env=False, timeout=300)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    if r.get("code") != 0:
        print("登录失败", json.dumps(r, ensure_ascii=False)[:300])
        return 2
    c.headers["Authorization"] = "Bearer " + r["data"]["accessToken"]

    done = 0
    for i in range(ROUNDS * 6):
        if done >= ROUNDS:
            break
        tag = "[第%d轮]" % (done + 1)
        q = QUESTION + ("\u200b" * (i + 1))  # 绕进程内答案缓存
        res = run_once(c, q)
        if "_fail" in res:
            print("  [跳过] 建 run 失败:", res["_fail"])
            continue
        if res["cache"]:
            print("  [跳过] cacheHit=True，回放无 tool.call")
            continue
        done += 1
        calls, text = res["calls"], res["text"]
        print("=" * 74)
        print("▶", tag, "run=" + res["rid"])
        print("  工具:", calls)
        chk(tag + " T1 调用内置 heritage_eco_query", "heritage_eco_query" in calls,
            "实际 %s" % calls)
        bad = [x for x in calls if "eco_road_data" in x or "eco_road_distribute" in x]
        chk(tag + " T2 未调用恒空的 eco_road_*", not bad, "违规 %s" % bad)
        misses = [x for x in COUNTIES if x in text and GAP_RE.search(
            text[text.index(x):text.index(x) + 120])]
        chk(tag + " T3 五县无「未取得」", not misses, "缺 %s" % misses)
        # 表格里每县应有两列数字（国家级/省级）
        row_ok = []
        for x in COUNTIES:
            m = re.search(r"^\|\s*" + x + r"\s*\|([^\n]*)", text, re.M)
            row_ok.append(bool(m and len(re.findall(r"\d+", m.group(1))) >= 2))
        chk(tag + " T4 五县国家级/省级都有数字", all(row_ok),
            "逐县 %s" % dict(zip(COUNTIES, row_ok)))

    bad = [r for r in results if not r[1]]
    print("=" * 74)
    print("总计 %d，通过 %d，失败 %d" % (len(results), len(results) - len(bad), len(bad)))
    for name, _, det in bad:
        print("  FAIL", name, det)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
