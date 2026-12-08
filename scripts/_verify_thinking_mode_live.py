# -*- coding: utf-8 -*-
"""对话级「思考」开关真机验收（2026-12-08）。

走真实链路：:8080 建会话 → 发 run（带 thinking）→ SSE 全链路，检查

  思考关（thinking=false）：
    · 一帧 think.delta 都不能有（用户明确要求「不展示任何思考过程」）；
    · 必须有正文；effective_params.thinkingMode == "fast"；
    · 正文长度受控（≤ 900 字，粗判「不展开完整论证」）。
  思考开（thinking=true）：
    · effective_params.thinkingMode == "deep"；
    · 必须有正文（思考通道内容取决于模型是否返回 reasoning_content，
      这里只断言「模式正确 + 有答案」，不把模型能力当成本次改动的判据）。

用法：agent/.venv/Scripts/python.exe scripts/_verify_thinking_mode_live.py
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
QUESTION = "四川非遗国家级项目里，传统技艺类大概有多少项？"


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


def run_once(s, h, thinking: bool, model_ref: str | None = None) -> dict:
    conv = s.post(API + "/conversations", headers=h,
                  json={"title": "思考开关验收", "source": "aios-client"}, timeout=20)
    cid = (conv.json().get("data") or {}).get("id")
    if not cid:
        raise RuntimeError("建会话失败：" + conv.text[:200])
    started = time.monotonic()
    try:
        body = {"text": QUESTION, "context": {}, "kb_on": False, "thinking": thinking}
        if model_ref:
            body["model_ref"] = model_ref
        rr = s.post(API + "/conversations/%s/runs" % cid, headers=h,
                    json=body, timeout=30)
        d = rr.json()
        rid = (d.get("data") or {}).get("runId") or (d.get("data") or {}).get("id")
        if not rid:
            raise RuntimeError("发 run 失败：" + rr.text[:250])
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
            raise RuntimeError("未收到 message.completed；帧类型：%s" % [e for e, _ in frames][:20])
        think_text = "".join(
            (json.loads(p.replace("\n", "")).get("text") or "")
            for ev, p in frames if ev == "think.delta"
        )
        return {
            "thinking": thinking,
            "elapsed": round(time.monotonic() - started, 1),
            "think_frames": sum(1 for ev, _ in frames if ev == "think.delta"),
            "think_chars": len(think_text),
            "content": completed.get("content") or "",
            "mode": (completed.get("effective_params") or {}).get("thinkingMode"),
            "citations": len(completed.get("citations") or []),
        }
    finally:
        try:
            s.delete(API + "/conversations/%s" % cid, headers=h, timeout=15)
        except Exception:
            pass


def main() -> int:
    model_ref = sys.argv[1] if len(sys.argv) > 1 else None
    if model_ref:
        print("model_ref =", model_ref)
    s = requests.Session()
    s.trust_env = False
    r = s.post(API + "/auth/login", json={"username": USER, "password": PWD,
                                          "tenantName": TENANT_NAME}, timeout=20)
    if r.status_code != 200 or r.json().get("code") != 0:
        print("SKIP 登录失败:", r.status_code, r.text[:200])
        return 2
    h = {"Authorization": "Bearer " + r.json()["data"]["accessToken"]}

    fails = []
    off = run_once(s, h, False, model_ref)
    print("思考关：elapsed=%.1fs mode=%s think_frames=%d think_chars=%d 正文=%d 字" % (
        off["elapsed"], off["mode"], off["think_frames"], off["think_chars"], len(off["content"])))
    if off["think_frames"] != 0:
        fails.append("思考关闭仍下发了 %d 帧 think.delta" % off["think_frames"])
    if off["mode"] != "fast":
        fails.append("思考关闭时 thinkingMode=%r（应为 fast）" % off["mode"])
    if len(off["content"].strip()) < 10:
        fails.append("思考关闭时正文为空/过短")
    if len(off["content"]) > 900:
        fails.append("思考关闭时正文 %d 字，超出快速模式的长度约束" % len(off["content"]))

    on = run_once(s, h, True, model_ref)
    print("思考开：elapsed=%.1fs mode=%s think_frames=%d think_chars=%d 正文=%d 字" % (
        on["elapsed"], on["mode"], on["think_frames"], on["think_chars"], len(on["content"])))
    if on["mode"] != "deep":
        fails.append("思考开启时 thinkingMode=%r（应为 deep）" % on["mode"])
    if len(on["content"].strip()) < 10:
        fails.append("思考开启时正文为空/过短（答案必须独立可读）")

    print("\n===== 思考关 正文 =====\n%s" % off["content"][:600])
    if fails:
        for f in fails:
            print("[FAIL]", f)
        print("\n结论：FAIL（%d 项）" % len(fails))
        return 1
    print("\n结论：PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
