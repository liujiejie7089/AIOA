# -*- coding: utf-8 -*-
"""工坊底层工具旁路闸门验收（2026-12-11）。

★ 真机现象：同一个问句「四川非遗工坊的市州分布」，两次结果不同 ——
  第一次 4 个市州 / 店铺口径 / 合计 104；第二次 21 个市州 / 工坊口径 / 合计 338。

根因（三个缺陷叠加，全部可核对）：
  ① 旁路：内置 heritage_workshop_query 的四步原料工具（shop_pie_and_stores /
     shop_map_chart / shop_area_map_chart / shop_category_sum / shop_table）**同时**
     暴露给模型，模型可以绕过带 aggregates 确定性纠偏的内置工具；
  ② 口径：shop_pie_and_stores 的 stores 是**店铺数**（成都 58），工坊口径只有 32
     —— 第一次的「合计 104」用的就是 stores；
  ③ 覆盖：catalog 里这些工具的 cityName 是 **required**，而描述又写「不传表示全省」
     —— schema 自相矛盾，模型**无法一次查全省**，只能逐市州枚举，试几个就停。

修复：intent_filter 在内置工具在场时屏蔽这五个原料工具（hint 带 workshop-builtin-only）。

判据：
  T1 硬：本轮**没有**调用任何 mcp__scfy__shop_* 底层工具（旁路已封死）
  T2 硬：调用了内置 heritage_workshop_query
  T3 硬：数据行 ≥ 15（全省 21 个市州；只列 4 个就是覆盖不全）
  T4 硬：正文不出现店铺口径的「104」（口径错）
  T5 环境：cacheHit=False（真实链路，不是缓存回放）

用法：agent/.venv/Scripts/python.exe scripts/_verify_workshop_shadow.py [轮数=3]
前置：Java :8080 / agent :8000（**必须 AIOS_MCP_HUB=true**）/ hub :8099；账号 scfy/000000。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx

API = "http://127.0.0.1:8080/api/v1"
USER = ("scfy", "000000")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "docs/screenshots/workshop-shadow-2026-12-11")
ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 3

# 用户原问句（真机截图里就是这句）+ 两个等价说法，防止只在一种措辞下生效。
QUESTIONS = [
    ("原问句", "四川非遗工坊的市州分布"),
    ("表格版", "请用一张表列出四川非遗工坊的市州分布（数量从高到低）。"),
    ("口语版", "四川非遗工坊主要分布在哪些市州？按数量排个序。"),
]

_RAW_SHOP_RE = re.compile(r"mcp__scfy__shop_")
_TABLE_ROW_RE = re.compile(r"^\s*\|.+\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")

results: list[tuple[str, bool, str]] = []
skipped: list[str] = []


def chk(name: str, ok: bool, det: str = "") -> None:
    results.append((name, bool(ok), det))
    print(("  PASS " if ok else "  FAIL ") + name + ((" | " + det) if det else ""))


def data_rows(text: str) -> int:
    rows = 0
    for ln in text.split("\n"):
        if _TABLE_ROW_RE.match(ln) and not _TABLE_SEP_RE.match(ln):
            rows += 1
    return max(0, rows - 1)


def run_once(c: httpx.Client, q: str) -> dict:
    cid = c.post(API + "/conversations", json={"title": "workshop-shadow"}).json()["data"]["id"]
    body = {"text": q, "context": {}, "model_ref": None, "thinking": False,
            "kb_on": True, "disabled_connectors": []}
    t0 = time.time()
    r = c.post(f"{API}/conversations/{cid}/runs", json=body).json()
    if r.get("code") != 0:
        return {"_fail": json.dumps(r, ensure_ascii=False)[:200]}
    rid = r["data"].get("runId") or r["data"].get("id")
    txt, final, status, cache = "", "", "", False
    tools: list[str] = []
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
                    nm = p.get("name") or p.get("tool") or p.get("toolName") or ""
                    if nm:
                        tools.append(str(nm))
                elif ev == "run.completed":
                    status = p.get("status") or ""
                    cache = bool(p.get("answer_cache_hit"))
    return {"rid": rid, "total": round(time.time() - t0, 2), "status": status,
            "cache": cache, "text": final or txt, "tools": tools}


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    c = httpx.Client(trust_env=False, timeout=240)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    if r.get("code") != 0:
        print("登录失败", json.dumps(r, ensure_ascii=False)[:300])
        return 2
    c.headers["Authorization"] = "Bearer " + r["data"]["accessToken"]

    for rnd in range(ROUNDS):
        for qname, q in QUESTIONS:
            tag = f"[{qname}·第{rnd+1}轮]"
            print("=" * 78)
            print("▶", tag, q)
            res = run_once(c, q)
            if "_fail" in res:
                chk(tag + " 建 run", False, res["_fail"])
                continue
            text = res["text"]
            rows = data_rows(text)
            tools = res.get("tools") or []
            print(f"  run={res['rid']} total={res['total']}s status={res['status']} "
                  f"cache={res['cache']} 正文={len(text)}字 数据行={rows} 工具={tools}")

            # ★ 答案缓存回放**不产生 tool.call 事件**，T1/T2 在这种轮次里必然失败 ——
            #   那是判据前提不成立，不是产品缺陷（坑：先看 cacheHit 再看断言）。
            #   处理：记为无效轮次并重跑，**既不判 FAIL 也不判 PASS**。
            if res["cache"]:
                skipped.append(tag)
                print(f"  SKIP {tag} 命中答案缓存（回放无工具事件），重跑")
                # 零宽空格后缀改变问句文本 ⇒ 换缓存 key（坑：同问句重跑仍命中缓存）。
                for i in range(3):
                    res = run_once(c, q + "\u200b" * (i + 1))
                    if "_fail" in res or res["cache"]:
                        continue
                    break
                if "_fail" in res:
                    chk(tag + " 建 run", False, res["_fail"])
                    continue
                if res["cache"]:
                    chk(tag + " T5 连续 4 次都命中答案缓存（无法取得真实链路）", False,
                        "请用 AIOS_ANSWER_CACHE_TTL=0 重启 agent 再跑")
                    continue
                text = res["text"]
                rows = data_rows(text)
                tools = res.get("tools") or []
                print(f"  重跑 run={res['rid']} total={res['total']}s "
                      f"正文={len(text)}字 数据行={rows} 工具={tools}")

            chk(tag + " T5 真实链路（未命中答案缓存）", not res["cache"],
                f"cacheHit={res['cache']}")
            raw = [t for t in tools if _RAW_SHOP_RE.search(t)]
            chk(tag + " T1 未调用任何底层 mcp__scfy__shop_* 工具", not raw, f"底层工具={raw}")
            chk(tag + " T2 调用了内置 heritage_workshop_query",
                any(t == "heritage_workshop_query" for t in tools), f"工具={tools}")
            chk(tag + " T3 覆盖全省（数据行 ≥ 15）", rows >= 15, f"数据行={rows}")
            chk(tag + " T4 未出现店铺口径合计 104", "104" not in text)

            with open(os.path.join(OUT, f"answer-{qname}-{rnd+1}.md"), "w",
                      encoding="utf-8") as f:
                f.write(f"# {tag}\n\n问句：{q}\n\nrun={res['rid']} "
                        f"total={res['total']}s cache={res['cache']}\n\n"
                        f"工具={tools}\n\n---\n\n{text}\n")

    fails = [x for x in results if not x[1]]
    print("=" * 78)
    print(f"总判据 {len(results)} 项，失败 {len(fails)} 项")
    for n, _, d in fails:
        print("  ✗ " + n + (f" | {d}" if d else ""))
    if skipped:
        print(f"因命中答案缓存而重跑的轮次 {len(skipped)} 个：{skipped}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
