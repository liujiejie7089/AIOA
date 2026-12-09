# -*- coding: utf-8 -*-
"""排查「回答入库后 0 换行」：分辨是模型没吐换行，还是链路吃掉了。

判据设计：
  · 同一脚本内跑多组问句，分别统计 `message.completed.content` 的换行数/竖线数；
  · 每组同时打印**前 240 字 repr**（`\\n` 会显示成转义），肉眼可判；
  · 走 Java :8080 的正式链路（`/conversations/{id}/runs` + `/runs/{id}/events`），
    Java 侧只做 JSON 解析（`objectMapper.readValue`），不会吃换行 ⇒
    这里若拿到 0 换行，压平发生在 agent 侧或模型侧。

用法：agent/.venv/Scripts/python.exe scripts/_probe_answer_newlines.py
"""
from __future__ import annotations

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
TENANT = os.environ.get("AIOS_TENANT", "")
USER, PWD = os.environ.get("AIOS_USER", "zhangsan"), os.environ.get("AIOS_PWD", "User@123")

CASES = [
    ("A 非遗/数据类（走联网）", "四川有哪些文化生态保护区？", None),
    ("B 表格类（不联网）", "请用 markdown 表格列出四川省5个地级市，三列：市名、车牌、常住人口", None),
    ("C 表格类（点名 deepseek-reasoner）", "请用 markdown 表格列出四川省5个地级市，三列：市名、车牌、常住人口",
     "deepseek-reasoner"),
]


def login() -> str:
    r = httpx.post(BASE + "/api/v1/auth/login", timeout=30, trust_env=False,
                   json={"username": USER, "password": PWD}).json()
    assert r.get("code") == 0, r
    return r["data"]["accessToken"]


def one(tok: str, title: str, text: str, model_ref: str | None) -> None:
    h = {"Authorization": "Bearer " + tok}
    c = httpx.post(BASE + "/api/v1/conversations", headers=h, timeout=30,
                   trust_env=False, json={"title": title}).json()
    cid = (c.get("data") or {}).get("id")
    body: dict = {"text": text, "context": {}}
    if model_ref:
        body["modelRef"] = model_ref
    r = httpx.post("%s/api/v1/conversations/%s/runs" % (BASE, cid), headers=h,
                   timeout=30, trust_env=False, json=body).json()
    assert r.get("code") == 0, r
    rid = (r.get("data") or {}).get("runId")

    completed = None
    deltas: list[str] = []
    with httpx.stream("GET", "%s/api/v1/runs/%s/events" % (BASE, rid), headers=h,
                      timeout=180, trust_env=False) as resp:
        ev = None
        for line in resp.iter_lines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                raw = line[5:].strip()
                try:
                    data = json.loads(raw)
                except Exception:
                    continue
                if ev == "message.delta":
                    deltas.append(str(data.get("text") or ""))
                elif ev == "message.completed":
                    completed = data
                elif ev in ("run.completed", "run.failed", "error"):
                    print("      · 末帧 %s: %s" % (ev, json.dumps(data, ensure_ascii=False)[:160]))
                    if ev != "run.completed":
                        return
    content = (completed or {}).get("content") or ""
    joined = "".join(deltas)
    print("      content len=%d 换行=%d 竖线=%d | delta 合计 len=%d 换行=%d"
          % (len(content), content.count("\n"), content.count("|"),
             len(joined), joined.count("\n")))
    print("      repr: %r" % content[:240])


def main() -> int:
    tok = login()
    for name, text, ref in CASES:
        print("\n[" + name + "] " + text[:40])
        try:
            one(tok, "换行诊断-" + name[:1], text, ref)
        except Exception as exc:                       # noqa: BLE001
            print("      !! 失败：%r" % (exc,))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
