# -*- coding: utf-8 -*-
"""思考通道真机观测：一轮真跑的 think.delta 原文 + 清洗后对照。

用户口径（2026-12-09）：「思考过程尽量用中文，然后屏蔽可能会暴露系统后台信息的信息」。

只读：跑一轮、打印 think.delta 聚合原文，并统计内部词命中。

用法：agent/.venv/Scripts/python.exe scripts/_probe_think_live.py "问句"
"""
from __future__ import annotations

import json
import re
import sys

import httpx

BASE = "http://127.0.0.1:8080/api/v1"
TEXT = sys.argv[1] if len(sys.argv) > 1 else "查看网上的省考信息"
MODEL = sys.argv[2] if len(sys.argv) > 2 else "deepseek-reasoner"

INTERNAL = ("接口", "数据源", "mcp__", "API", "schema", "字段", "level=",
            "工具调用", "调用工具", "工具返回", "http://", "https://")


def main() -> int:
    c = httpx.Client(trust_env=False, timeout=120)
    tok = c.post(BASE + "/auth/login",
                 json={"username": "fagai_li", "password": "User@123"}
                 ).json()["data"]["accessToken"]
    H = {"Authorization": "Bearer " + tok}
    cid = c.post(BASE + "/conversations", headers=H,
                 json={"title": "think-live-probe"}).json()["data"]["id"]
    r = c.post(BASE + f"/conversations/{cid}/runs", headers=H, json={
        "text": TEXT, "model_ref": MODEL, "kbOn": True}).json()
    if not r.get("data"):
        print(f"建 run 失败：{r}")
        return 1
    run_id = r["data"]["runId"]

    thinks: list[str] = []
    deltas: list[str] = []
    done = ""
    with c.stream("GET", BASE + f"/runs/{run_id}/events", headers=H, timeout=180) as resp:
        event = None
        for line in resp.iter_lines():
            if not line:
                continue
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:") and event == "think.delta":
                try:
                    thinks.append(json.loads(line[5:].strip()).get("text", ""))
                except Exception:
                    pass
            elif line.startswith("data:") and event == "message.delta":
                try:
                    deltas.append(json.loads(line[5:].strip()).get("text", ""))
                except Exception:
                    pass
            elif line.startswith("data:") and event == "message.completed":
                try:
                    done = json.loads(line[5:].strip()).get("content", "")
                except Exception:
                    pass

    think = "".join(thinks)
    body = "".join(deltas)
    print(f"\n=== 问句：{TEXT}（{MODEL}）")
    print(f"think.delta 片数 {len(thinks)}，合计 {len(think)} 字")
    print(f"--- 思考原文 ---\n{think}\n--- 结束 ---")
    hit = [k for k in INTERNAL if k in think]
    print(f"内部词命中: {hit or '无'}")
    latin = len(re.findall(r"[A-Za-z]", think))
    cjk = len(re.findall(r"[\u4e00-\u9fff]", think))
    print(f"字母 {latin} / 汉字 {cjk}")
    print(f"\n正文 {len(body)} 字，首 120 字：{body[:120]!r}")
    final = done or body
    print(f"\n收口正文 {len(final)} 字；换行 {final.count(chr(10))} 个")
    print(f"收口命中内部词: {[k for k in INTERNAL if k in final] or '无'}")
    print(f"收口命中检索词回显: {'有' if '检索词为' in final or '检索关键词' in final else '无'}")
    print(f"--- 收口正文前 400 字 ---\n{final[:400]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
