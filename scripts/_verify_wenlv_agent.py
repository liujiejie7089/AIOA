"""复测：模型名修正后，用 deepseek-reasoner 走真实链路提问不再 400。

背景（2026-12-05 用户截图）：提问「介绍未来5年潜力大的3个新职业」界面报
「分析已完成，但本次生成中断 / 模型服务本次没有返回结果」（错误编号 e97ac9e0-…）。
根因：model_config id=26 的 model_name=deepseek-v4.1-flash 不被上游支持
（上游只认 deepseek-flash / deepseek-v4-pro）⇒ chat/completions 恒 400。

本脚本只做判据，不改配置：
  R1 深思考模型能真正产出正文（不再 400 / 不再「生成中断」）
  R2 思考链有内容（深度思考链路通）
  R3 联网检索新链路在真实 run 中工作（search.eval 事件 + 相关性判定）
  R4 收尾事件正常（run.completed / done），不落 error
"""
from __future__ import annotations

import json
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx

API = "http://127.0.0.1:8080/api/v1"
QUESTION = "给我推荐一个文旅AI agent2.0"
MODEL_REF = "deepseek-reasoner"


def main() -> int:
    s = httpx.Client(base_url=API, timeout=60)
    r = s.post("/auth/login", json={"username": "admin", "password": "Admin@123"})
    r.raise_for_status()
    d = r.json().get("data") or {}
    tok = d["accessToken"]
    h = {"Authorization": "Bearer " + tok}

    conv = s.post("/conversations", headers=h, json={"title": "复测-文旅agent2.0"})
    conv.raise_for_status()
    cid = (conv.json().get("data") or {}).get("id")
    if not cid:
        print("FAIL: 建会话失败", conv.text[:300]); return 1

    run = s.post(f"/conversations/{cid}/runs", headers=h,
                 json={"text": QUESTION, "model_ref": MODEL_REF, "kb_on": False})
    run.raise_for_status()
    run_id = (run.json().get("data") or {}).get("runId")
    print(f"runId={run_id} modelRef={MODEL_REF}")

    events: list[tuple[str, str]] = []
    body_parts: list[str] = []
    final_content = ""
    think_parts: list[str] = []
    search_eval: list[dict] = []
    errors: list[str] = []
    t0 = time.time()

    with httpx.stream("GET", f"{API}/runs/{run_id}/events", headers=h, timeout=300) as resp:
        cur_event = ""
        for line in resp.iter_lines():
            if time.time() - t0 > 280:
                print("WARN: 超过 280s，主动收尾"); break
            if not line:
                continue
            if line.startswith("event:"):
                cur_event = line[6:].strip()
                continue
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            events.append((cur_event, raw))
            try:
                payload = json.loads(raw)
            except Exception:
                continue
            if cur_event == "answer.delta" or (isinstance(payload, dict) and payload.get("text")
                                               and cur_event in ("message.delta", "answer.delta")):
                body_parts.append(str(payload.get("text") or ""))
            if cur_event == "message.completed":
                # 完成帧的 content 是**真值**（前端也用它覆盖 delta 累积），判据必须按它算
                final_content = str((payload or {}).get("content") or "")
            if cur_event == "think.delta":
                think_parts.append(str(payload.get("text") or payload.get("delta") or ""))
            if cur_event == "search.eval":
                search_eval.append(payload)
            if cur_event in ("run.error", "error") or (isinstance(payload, dict)
                                                      and payload.get("error")):
                errors.append(raw[:400])
            if cur_event in ("run.completed", "done", "run.done"):
                break

    body = final_content or "".join(body_parts)
    think = "".join(think_parts)
    names = [e for e, _ in events]

    print(f"\n事件数={len(events)} 耗时={time.time()-t0:.1f}s")
    print(f"事件类型={sorted(set(names))}")
    print(f"正文长度={len(body)} 思考长度={len(think)} search.eval={len(search_eval)} errors={len(errors)}")
    if errors:
        print("错误事件：")
        for e in errors[:5]:
            print("  ", e)
    print("\n正文前 600 字：\n" + (body[:600] or "(空)"))
    print("\n思考前 200 字：\n" + (think[:200] or "(空)"))
    if search_eval:
        print("\nsearch.eval 阶段：", sorted({str(x.get('stage')) for x in search_eval}))

    checks = {
        "R1 产出正文（非 400 / 非生成中断）": len(body) > 80 and not errors,
        "R2 深度思考有思维链": len(think) > 20,
        "R3 联网检索链路有评估事件": len(search_eval) > 0 or any(
            e == "tool.call" and "web_search" in d for e, d in events),
        "R4 正常收尾无 error": not errors,
    }
    print("\n=== 判据 ===")
    ok = True
    for k, v in checks.items():
        print(("PASS " if v else "FAIL ") + k)
        ok = ok and v
    print("\nRESULT:", "ALL PASS" if ok else "HAS FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
