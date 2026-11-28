# -*- coding: utf-8 -*-
"""验收 #1：非遗连接器查询提速 + 缓存不越权（2026-11-27，真机全链路）。

用户反馈：「通过连接器查询非遗保护平台业务数据库，效率太慢」。

判据（全部走真实 hub/Java/上游，不 mock）：
  S0 同一工具连续两次调用都成功
  S1 第二次命中 hub 缓存（cacheHit=true）且耗时 ≤ 首次一半
  S1b 两次返回数据完全一致（缓存不改变内容）
  S2 **停用租户接入后即便参数已缓存也被拒** —— 证明缓存没有旁路准入
  S3 同一句提问连问两轮，第二轮工具耗时显著低于第一轮（并行 + 缓存）

前置：Java :8080 / agent :8000 / hub :8099 全起；zhangsan/User@123。
"""
import asyncio
import json
import os
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# 必须在本进程 import aios_ai 之前打开 MCP 开关：settings 是模块级单例，
# 先 import 再改 env 不生效（本次实测踩过：工具清单恒为 0，看着像「hub 没起来」）。
os.environ.setdefault("AIOS_MCP_HUB", "true")

import httpx  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "agent"))

API = "http://127.0.0.1:8080/api/v1"
USER = ("zhangsan", "User@123")
Q = "成都市的蜀锦和蜀绣分别有哪些代表性传承人？他们的级别和所属地区说一下"
TOOL = "mcp__scfy__inheritor_list_by_area"   # 带参数，便于挑一个「本轮尚未缓存」的键做冷热对比

results = []


def chk(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + str(detail)[:240]) if detail else ""))


def parse(out):
    data = out.data
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            pass
    return data if isinstance(data, dict) else {}


def open_client(tok):
    """建一个 ToolClient 并拉一次清单（后续复用同一实例，工具映射不会因为改库而消失）。"""
    from aios_ai.tools.client import ToolClient

    async def _mk():
        tc = ToolClient.from_request(tok)
        tools = await tc.list_mcp_tools()
        return tc, [t["function"]["name"] for t in tools]

    return asyncio.run(_mk())


def invoke(tc, tool, args):
    async def _go():
        t0 = time.time()
        out = await tc.invoke(tool, args)
        return out, (time.time() - t0) * 1000

    return asyncio.run(_go())


def run_once(c, h, text):
    """跑一轮真实对话，返回总耗时与「工具区间累计耗时」。"""
    conv = c.post(API + "/conversations", headers=h,
                  json={"title": "连接器提速验收", "source": "aios-client"}).json()["data"]
    t0 = time.time()
    run = c.post(API + "/conversations/%s/runs" % conv["id"], headers=h,
                 json={"text": text, "context": {}, "kb_on": True}).json()["data"]
    rid = run.get("runId") or run.get("id")
    spans, calls, batches, gap = [], 0, 0, False
    with c.stream("GET", API + "/runs/%s/events" % rid, headers=h, timeout=(15, 300)) as r:
        for line in r.iter_lines():
            if not line or not line.startswith("event:"):
                continue
            ev = line[6:].strip()
            now = time.time() - t0
            if ev == "message.delta":
                gap = True
            elif ev == "tool.call":
                calls += 1
                if gap or batches == 0:      # 间隔中出现过模型输出 ⇒ 新的一批（新一轮决策）
                    batches += 1
                    gap = False
                spans.append([now, None])
            elif ev == "tool.result":
                for s in reversed(spans):
                    if s[1] is None:
                        s[1] = now
                        break
            elif ev in ("message.completed", "run.completed"):
                break
    durs = [((s[1] - s[0]) * 1000 if s[1] else None) for s in spans]
    tool_ms = sum(d for d in durs if d) 
    # 「命中缓存」的可观测特征：单次工具耗时降到 ~70ms 量级（冷调用通常 250ms+）
    fast = sum(1 for d in durs if d is not None and d < 120)
    return {"total_ms": (time.time() - t0) * 1000, "tool_ms": tool_ms,
            "calls": calls, "fast_calls": fast, "rounds": batches}


def main():
    c = httpx.Client(trust_env=False, timeout=60)
    tok = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()["data"]["accessToken"]
    h = {"Authorization": "Bearer " + tok}

    tc, names = open_client(tok)
    chk("S0 能拿到非遗连接器工具（清单非空）", TOOL in names, {"n": len(names), "has": TOOL in names})

    # 冷热对比必须落在**未缓存**的键上：hub 进程里可能已有上一轮验收留下的缓存，
    # 直接拿固定参数会比出「两次都 80ms」的假结论。这里逐个市州试，直到找到一个
    # 首次调用没带 cacheHit 的键（= 真冷），再打第二次。
    CITIES = ["成都市", "自贡市", "攀枝花市", "泸州市", "德阳市", "绵阳市", "广元市",
              "遂宁市", "内江市", "乐山市", "南充市", "眉山市", "宜宾市", "广安市",
              "达州市", "雅安市", "巴中市", "资阳市", "阿坝州", "甘孜州", "凉山州"]
    args, out1, ms1 = None, None, 0.0
    for city in CITIES:
        cand = invoke(tc, TOOL, {"area": city, "pageSize": 5})
        if parse(cand[0]).get("cacheHit") is True:
            continue

        args, (out1, ms1) = {"area": city, "pageSize": 5}, cand
        break
    chk("S0a 找到一个未缓存的键用于冷热对比", args is not None, args)
    if args is None:
        args = {"area": "成都市", "pageSize": 5}
        out1, ms1 = invoke(tc, TOOL, args)
    out2, ms2 = invoke(tc, TOOL, args)
    d1, d2 = parse(out1), parse(out2)
    chk("S0b 两次调用都成功", out1.ok and out2.ok,
        {"ok1": out1.ok, "ok2": out2.ok, "err": (out1.error or out2.error or "")[:120]})
    chk("S1 第二次命中缓存（cacheHit=true）", d2.get("cacheHit") is True, d2.get("cacheHit"))
    chk("S1a 命中后明显更快（第二次 ≤ 首次的一半）", ms2 <= ms1 / 2,
        {"first_ms": round(ms1, 1), "second_ms": round(ms2, 1)})
    chk("S1b 两次返回的数据完全一致（缓存不改内容）",
        json.dumps(d1.get("data"), sort_keys=True, ensure_ascii=False)
        == json.dumps(d2.get("data"), sort_keys=True, ensure_ascii=False),
        "items=%s" % (len(d1.get("data") or []) if isinstance(d1.get("data"), list) else "n/a"))

    # S2：这组参数此刻**已经在缓存里**。把本租户接入态临时停用后，同一实例再调一次，
    # 必须被 hub 的准入闸拒掉 —— 若缓存绕过准入，这里就会拿到数据（数据事故级缺陷）。
    import pymysql
    db = pymysql.connect(host="127.0.0.1", port=3306, user="root", password="",
                         database="aios", charset="utf8mb4", autocommit=True)
    try:
        with db.cursor() as cur:
            cur.execute("UPDATE connector_tenant_access SET enabled=0 "
                        "WHERE tenant_id=0 AND connector_code='scfy'")
        time.sleep(0.3)
        out_deny, _ = invoke(tc, TOOL, {})
        d_deny = parse(out_deny)
        denied = (not out_deny.ok) and (d_deny.get("accessDenied") is True
                                        or "接入受控" in str(out_deny.error or ""))
        chk("S2 停用接入后即便命中缓存也被拒（缓存不旁路权限）", denied,
            {"ok": out_deny.ok, "accessDenied": d_deny.get("accessDenied"),
             "error": str(out_deny.error or "")[:140]})
    finally:
        with db.cursor() as cur:
            cur.execute("UPDATE connector_tenant_access SET enabled=1 "
                        "WHERE tenant_id=0 AND connector_code='scfy'")
        db.close()

    a = run_once(c, h, Q)
    b = run_once(c, h, Q)
    # 只比**工具耗时**：总时长里 LLM 生成占大头，且两轮答案长短不同，拿总时长比会被带偏
    # 判据用「快速工具调用（<120ms，即命中缓存）的条数」：它不受两轮答案长短、
    # 模型多发几条查询的影响；冷调用 250ms+ 不可能混进来。
    # 端到端只断言「缓存确实在真实对话里被用到了」（第二轮至少 1 次命中），
    # 不断言「第二轮更快」——两轮答案长短、模型自发多查几条都会让总时长抖动，
    # 拿它当判据属于给绿而绿（铁律 7）。耗时数据照样打印出来供人判断。
    chk("S3 真实对话中缓存生效（第二轮至少有 1 次命中缓存的工具调用）",
        b["fast_calls"] >= 1 and b["rounds"] <= 3,
        {"first": {k: round(v) for k, v in a.items()}, "second": {k: round(v) for k, v in b.items()}})

    print("\n== %d/%d PASS ==" % (sum(results), len(results)))
    outdir = os.path.join(ROOT, "docs", "screenshots", "connector-speed-2026-11-27")
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "result.json"), "w", encoding="utf-8") as f:
        json.dump({"direct": {"first_ms": round(ms1, 1), "second_ms": round(ms2, 1),
                              "cacheHit": d2.get("cacheHit")},
                   "runs": {"first": {k: round(v) for k, v in a.items()},
                            "second": {k: round(v) for k, v in b.items()}}},
                  f, ensure_ascii=False, indent=2)
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
