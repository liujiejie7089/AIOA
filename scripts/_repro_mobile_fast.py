# -*- coding: utf-8 -*-
"""复现：关闭思考（快速模式）时「（回答已简化）」+ 生成不完整。

用法：
    agent/.venv/Scripts/python.exe scripts/_repro_mobile_fast.py [问句]
账号必须是 scfy/000000（tenant 5，manifest 带 scfy），用 zhangsan 会走联网、测错路径。
"""
from __future__ import annotations

import json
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

Q = sys.argv[1] if len(sys.argv) > 1 else "请直接输出一张表，列出四川国家级非遗代表性项目"


def main() -> int:
    c = httpx.Client(trust_env=False, timeout=120)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    if r.get("code") != 0:
        print("登录失败", json.dumps(r, ensure_ascii=False)[:400])
        return 2
    tok = r["data"]["accessToken"]
    c.headers["Authorization"] = "Bearer " + tok

    conv = c.post(API + "/conversations", json={"title": "repro-mobile-fast"}).json()
    if conv.get("code") != 0:
        print("建会话失败", json.dumps(conv, ensure_ascii=False)[:400])
        return 2
    cid = conv["data"]["id"]

    t0 = time.time()
    run = c.post(f"{API}/conversations/{cid}/runs",
                 json={"text": Q, "context": {}, "model_ref": None,
                       "thinking": False}).json()
    if run.get("code") != 0:
        print("建 run 失败", json.dumps(run, ensure_ascii=False)[:600])
        return 2
    rid = run["data"]["runId"] if "runId" in run["data"] else run["data"].get("id")
    print(f"run={rid}  建 run 用时 {time.time()-t0:.2f}s")

    body = ""
    think = ""
    final = ""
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
                    p = {"_raw": data}
                if ev == "message.delta":
                    body += p.get("text") or ""
                elif ev == "think.delta":
                    think += p.get("text") or ""
                elif ev == "message.completed":
                    final = p.get("content") or ""
                elif ev in ("error", "run.failed"):
                    print(f"[{ev}] {json.dumps(p, ensure_ascii=False)[:400]}")
                elif ev == "run.completed":
                    print(f"[run.completed] {json.dumps(p, ensure_ascii=False)[:200]}")
    total = time.time() - t0
    print(f"\n== 总用时 {total:.2f}s ==")
    print(f"think 字数={len(think)}  流式正文={len(body)}  完成帧正文={len(final)}")
    print("---- 流式正文 ----")
    print(body)
    print("---- 完成帧正文 ----")
    print(final or body)
    print("---- /正文 ----")
    print("含『回答已简化』：", "回答已简化" in (final or body))
    print("流式与完成帧是否一致：", body.strip() == (final or "").strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
