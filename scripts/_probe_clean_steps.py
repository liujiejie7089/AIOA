# -*- coding: utf-8 -*-
"""分步定位：把一轮真实回答的 delta 原文逐步过清洗链，打印每一步的差异。

用法：agent/.venv/Scripts/python.exe scripts/_probe_clean_steps.py "你的问题"
"""
from __future__ import annotations

import difflib
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx

BASE = "http://127.0.0.1:8080"
USER = os.environ.get("AIOS_USER", "zhangsan")
PWD = os.environ.get("AIOS_PWD", "User@123")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agent"))


def login() -> str:
    r = httpx.post(BASE + "/api/v1/auth/login", timeout=30, trust_env=False,
                   json={"username": USER, "password": PWD}).json()
    assert r.get("code") == 0, r
    return r["data"]["accessToken"]


def run_once(tok: str, text: str) -> tuple[str, str]:
    h = {"Authorization": "Bearer " + tok}
    c = httpx.post(BASE + "/api/v1/conversations", headers=h, timeout=30,
                   trust_env=False, json={"title": "清洗分步诊断"}).json()
    cid = (c.get("data") or {}).get("id")
    r = httpx.post("%s/api/v1/conversations/%s/runs" % (BASE, cid), headers=h,
                   timeout=30, trust_env=False, json={"text": text, "context": {}}).json()
    rid = (r.get("data") or {}).get("runId")
    deltas: list[str] = []
    completed = ""
    with httpx.stream("GET", "%s/api/v1/runs/%s/events" % (BASE, rid), headers=h,
                      timeout=240, trust_env=False) as resp:
        ev = None
        for line in resp.iter_lines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                try:
                    data = json.loads(line[5:].strip())
                except Exception:
                    continue
                if ev == "message.delta":
                    deltas.append(str(data.get("text") or ""))
                elif ev == "message.completed":
                    completed = str(data.get("content") or "")
    return "".join(deltas), completed


def main() -> int:
    q = sys.argv[1] if len(sys.argv) > 1 else "四川有哪些文化生态保护区？"
    tok = login()
    delta, done = run_once(tok, q)
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "_probe_delta.txt"), "w", encoding="utf-8") as f:
        f.write(delta)
    with open(os.path.join(OUT, "_probe_done.txt"), "w", encoding="utf-8") as f:
        f.write(done)
    print("delta len=%d 换行=%d | completed len=%d 换行=%d"
          % (len(delta), delta.count("\n"), len(done), done.count("\n")))

    from aios_ai.graph import answer_sanitize as S
    from aios_ai.graph import answer_quality as Q
    from aios_ai.graph import nodes as N
    from aios_ai.graph.dsml_sieve import strip_dsml as _sd

    steps = [
        ("_drop_dsml_blocks", lambda t: N._drop_dsml_blocks(t)),
        ("_strip_call_text", lambda t: N._strip_call_text(t)),
        ("strip_dsml", lambda t: _sd(t)),
        ("strip_internal_jargon", lambda t: S.strip_internal_jargon(t)),
        ("strip_internal_rules", lambda t: S.strip_internal_rules(t)),
        ("strip_process_recap", lambda t: S.strip_process_recap(t)),
        ("enforce", lambda t: Q.enforce(t, data_question=True)[0]),
    ]
    # 逐步串联，打印每一步相对上一步的删除片段
    cur = delta
    print("\n== 逐步串联（delta 原文为起点）==")
    for name, fn in steps:
        try:
            nxt = fn(cur)
        except Exception as exc:                       # noqa: BLE001
            print("  %-24s !! %r" % (name, exc))
            continue
        removed = [d for d in difflib.ndiff([cur], [nxt]) if d.startswith("- ")]
        print("  %-24s len %d -> %d | 换行 %d -> %d" % (name, len(cur), len(nxt),
                                                        cur.count("\n"), nxt.count("\n")))
        if nxt != cur:
            sm = difflib.SequenceMatcher(None, cur, nxt)
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag in ("delete", "replace"):
                    print("       [%s] 删=%r 增=%r" % (tag, cur[i1:i2][:200], nxt[j1:j2][:120]))
        cur = nxt
    print("\n串联后与入库文本是否一致：%s" % (cur == done))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
