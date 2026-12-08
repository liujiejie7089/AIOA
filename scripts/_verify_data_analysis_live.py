# -*- coding: utf-8 -*-
"""严谨数据分析口径的真机验证（2026-12-08）。

走 :8080 建会话 → 发 run → SSE 全链路（与界面同源），问一个「类别分布 / 数量结构」问题，
检查回答是否按「口径说明 / 总量 / 分布 / 类别结构 / 矛盾局限 / 结论」组织，
并且没有把评优名单当总量、没有无分母百分比。

用法：agent/.venv/Scripts/python.exe scripts/_verify_data_analysis_live.py [model_ref]
"""
from __future__ import annotations

import json
import re
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import requests

API = "http://127.0.0.1:8080/api/v1"
USER, PWD, TENANT_NAME = "scfy", "000000", "四川非遗"
QUESTION = "四川非遗项目的类别分布和数量结构是怎样的？请说明统计口径和来源。"


def frames_of(resp_text: str):
    out, ev, buf = [], "", []
    for line in re.split(r"\r?\n", resp_text):
        if line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:"):
            buf.append(line[5:].lstrip())
        elif line.startswith(":"):
            continue
        elif line == "":
            if ev:
                out.append((ev, "\n".join(buf)))
            ev, buf = [], []
    return out


def main() -> int:
    started = time.monotonic()
    model_ref = sys.argv[1] if len(sys.argv) > 1 else None
    s = requests.Session()
    s.trust_env = False
    r = s.post(API + "/auth/login", json={"username": USER, "password": PWD,
                                          "tenantName": TENANT_NAME}, timeout=20)
    if r.status_code != 200 or r.json().get("code") != 0:
        print("SKIP 登录失败:", r.status_code, r.text[:200])
        return 2
    tok = r.json()["data"]["accessToken"]
    h = {"Authorization": "Bearer " + tok}
    conv = s.post(API + "/conversations", headers=h,
                  json={"title": "数据分析口径真机验收", "source": "aios-client"}, timeout=20)
    cid = (conv.json().get("data") or {}).get("id")
    if not cid:
        print("SKIP 建会话失败:", conv.text[:200])
        return 2
    print("convId=", cid)
    try:
        body = {"text": QUESTION, "context": {}, "kb_on": False}
        if model_ref:
            body["model_ref"] = model_ref
        rr = s.post(API + "/conversations/%s/runs" % cid, headers=h, json=body, timeout=30)
        d = rr.json()
        if d.get("code") == 403 and "额度" in str(d.get("message") or ""):
            print("SKIP 额度耗尽（环境限制）:", str(d.get("message"))[:120])
            return 2
        rid = (d.get("data") or {}).get("runId") or (d.get("data") or {}).get("id")
        if not rid:
            print("SKIP 发 run 失败:", rr.text[:250])
            return 2
        print("runId=", rid)
        with s.get(API + "/runs/%s/events" % rid, headers=h, stream=True,
                   timeout=(15, 300)) as resp:
            raw = resp.content.decode("utf-8", "replace")
        frames = frames_of(raw)
        completed = None
        for ev, payload in frames:
            if ev == "message.completed":
                try:
                    completed = json.loads(payload.replace("\n", ""))
                except Exception:
                    pass
        if completed is None:
            print("FAIL 未收到 message.completed；帧类型:", [e for e, _ in frames][:30])
            return 1
        content = completed.get("content") or ""
        cache_hit = False
        for ev, payload in frames:
            if ev == "run.completed":
                try:
                    cache_hit = bool(json.loads(payload.replace("\n", "")).get("answer_cache_hit"))
                except Exception:
                    pass
        print("elapsed_seconds=%.1f cache_hit=%s tool_calls=%s citations=%s" % (
            time.monotonic() - started, cache_hit,
            len(completed.get("tool_calls") or []),
            len(completed.get("citations") or [])))
        # 工具名要打出来：本轮「模型连查 5 轮仍不给正文」的排障完全依赖它
        # （只看到次数无法判断是查错工具还是查同一个工具反复重试）。
        for c in (completed.get("tool_calls") or []):
            if isinstance(c, dict):
                print("  tool %s ok=%s" % (c.get("name"), c.get("ok")))
        print("\n===== 回答正文 =====\n%s\n=================\n" % content[:4000])

        markers = ["口径", "总量", "分布", "类别", "局限", "结论"]
        hits = [m for m in markers if m in content]
        print("结构命中 %d/6: %s" % (len(hits), hits))
        bad = []
        if re.search(r"\d+(\.\d+)?\s*%", content) and not re.search(r"分母|占比分母|已归类", content):
            bad.append("出现百分比但未披露分母")
        if "评优" in content and not re.search(r"不是.{0,12}总数|非总量", content):
            bad.append("提到评优名单但未声明不是总量")
        for b in bad:
            print("FAIL", b)
        ok = len(hits) >= 4 and not bad
        print("结论:", "PASS" if ok else "FAIL")
        return 0 if ok else 1
    finally:
        try:
            s.delete(API + "/conversations/%s" % cid, headers=h, timeout=15)
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
