"""验证：AI 回答内容优化（来源权重 / 事实校验 / 定向检索 / 口径声明 / 链接图片）。

用户要求（2026-12-05）：
  1. 来源优先级：政府官网 > 协会白皮书 > 主流媒体原创 > 企业官网 > 百科 > 自媒体转载；
     回答中必须标注每条事实的来源等级；百科/企业宣传稿不能作唯一权威证据。
  2. 重要事实校验：政策批次/官方名单/报告数据/标准定义只有摘要或转载时，优先抓原文；
     抓不到要标「仅来自转载摘要，未核验原文」。
  3. 定向检索：官方文件/专项报告/标准定义自动补 site 定向检索，最多两轮。
  4. 口径声明：行业预测/媒体统计要写「非官方统计口径，仅供参考」；区分
     「已正式发布 / 公示草案 / 企业商业概念」；禁止把企业发布会当行业标准定义。

判据（本脚本只做判据，不改配置）：
  S1 产出正文、无 error
  S2 正文里出现来源等级标注（来源等级 / L1~L6 / 政府官网正式发文 …）
  S3 正文里出现来源主体或 Markdown 链接（不是裸网址）
  S4 联网检索链路真的跑了（search.eval 或 web_search tool.call）
  S5 口径区分：出现「正式发布 / 征求意见稿 / 草案 / 公示」之类的状态词
"""
from __future__ import annotations

import json
import re
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx

API = "http://127.0.0.1:8080/api/v1"
# 政策/标准类问题：必须触发来源等级 + 定向检索 + 口径区分
QUESTION = "预制菜国家标准现在是什么状态？有没有正式发布？"
MODEL_REF = "deepseek-reasoner"

LEVEL_RE = re.compile(r"来源等级|L[1-6]\b|政府官网正式发文|权威行业协会|官方白皮书|"
                      r"权威主流媒体|企业官网产品页|百科词条|自媒体|转载")
LINK_RE = re.compile(r"\[[^\]]+\]\(https?://[^)]+\)")
STATUS_RE = re.compile(r"正式发布|征求意见稿|草案|公示|尚未发布|即将出台|已发布|实施日期")


def main() -> int:
    s = httpx.Client(base_url=API, timeout=60)
    r = s.post("/auth/login", json={"username": "admin", "password": "Admin@123"})
    r.raise_for_status()
    tok = (r.json().get("data") or {})["accessToken"]
    h = {"Authorization": "Bearer " + tok}

    conv = s.post("/conversations", headers=h, json={"title": "复测-来源等级"})
    conv.raise_for_status()
    cid = (conv.json().get("data") or {}).get("id")
    if not cid:
        print("FAIL: 建会话失败", conv.text[:300]); return 1

    run = s.post(f"/conversations/{cid}/runs", headers=h,
                 json={"text": QUESTION, "model_ref": MODEL_REF, "kb_on": False})
    run.raise_for_status()
    run_id = (run.json().get("data") or {}).get("runId")
    print(f"runId={run_id} modelRef={MODEL_REF}\n问题：{QUESTION}")

    events: list[tuple[str, str]] = []
    body_parts: list[str] = []
    final_content = ""
    search_eval: list[dict] = []
    errors: list[str] = []
    t0 = time.time()

    with httpx.stream("GET", f"{API}/runs/{run_id}/events", headers=h, timeout=300) as resp:
        cur = ""
        for line in resp.iter_lines():
            if time.time() - t0 > 280:
                print("WARN: 超过 280s，主动收尾"); break
            if not line:
                continue
            if line.startswith("event:"):
                cur = line[6:].strip(); continue
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            events.append((cur, raw))
            try:
                p = json.loads(raw)
            except Exception:
                continue
            if cur in ("answer.delta", "message.delta") and isinstance(p, dict) and p.get("text"):
                body_parts.append(str(p.get("text") or ""))
            if cur == "message.completed":
                final_content = str((p or {}).get("content") or "")
            if cur == "search.eval":
                search_eval.append(p)
            if cur in ("run.error", "error") or (isinstance(p, dict) and p.get("error")):
                errors.append(raw[:400])
            if cur in ("run.completed", "done", "run.done"):
                break

    body = final_content or "".join(body_parts)
    print(f"\n事件数={len(events)} 耗时={time.time()-t0:.1f}s 正文长度={len(body)} "
          f"search.eval={len(search_eval)} errors={len(errors)}")
    if errors:
        print("错误事件：")
        for e in errors[:5]:
            print("  ", e)
    print("\n===== 正文全文 =====\n" + (body or "(空)") + "\n===== 正文结束 =====")

    checks = {
        "S1 产出正文且无 error": len(body) > 80 and not errors,
        "S2 正文标注了来源等级": bool(LEVEL_RE.search(body)),
        "S3 正文有 Markdown 链接（非裸网址）": bool(LINK_RE.search(body)),
        "S4 联网检索链路真的跑了": len(search_eval) > 0 or any(
            e == "tool.call" and "web_search" in d for e, d in events),
        "S5 区分了发布状态口径": bool(STATUS_RE.search(body)),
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
