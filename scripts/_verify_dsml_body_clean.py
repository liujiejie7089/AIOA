# -*- coding: utf-8 -*-
"""验收「回答正文不出现 DSML 工具调用块 / 参数碎片」（2026-11-28 二次截图「数据返回格式问题」）。

真机现场（message.delta 聚合约 479 字，整段无自然语言）：
    <｜｜DSML｜｜ calls> ... </｜｜DSML｜｜ calls>
全角双竖线 + 参数值（10 / URL / 查询词）全部外泄，用户「回答」里没有一句人话。

修复分层（agent/aios_ai/graph/nodes.py + dsml_sieve.py）：
  L1 _CALL_TEXT_SIG_RE 认出 DSML → 流式 suppress，本轮正文不再外发；
  L2 增量下发扣住未闭合 `<...` 半截 + strip_dsml，跨片切断的标记不直发；
  L3 收口 / 非流式 _drop_dsml_blocks 整块删（连参数值），再逐标记兜底。

判据（铁律 7/12：回真机 SSE 原文，不靠代码同源推断）：
  B1 think.delta / message.delta 聚合均无 DSML 标记（紧凑 / 空格 / 全角双竖线三形态）；
  B2 message.delta 无 DSML 词汇与参数值碎片；
  B3 本轮 agent **新增日志**出现 suppress 告警（证明确实命中 DSML，
     而非「模型恰好没吐」造成的假绿）；未复现则如实 SKIP；
  B4 各端点健康。

用法：agent/.venv/Scripts/python.exe scripts/_verify_dsml_body_clean.py
产物：scripts/_verify_dsml_body_clean_result.txt
"""
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import httpx

BASE = "http://127.0.0.1:8080/api/v1"
AGENT_LOG = Path("D:/aios/logs/agent.log")
RESULT = Path(__file__).resolve().parent / "_verify_dsml_body_clean_result.txt"
_lines: list[str] = []
_fails: list[str] = []


def check(name, cond, detail=""):
    line = ("PASS" if cond else "FAIL") + " " + name + " " + str(detail)[:200]
    _lines.append(line)
    print(line, flush=True)
    if not cond:
        _fails.append(name)


DSML_RE = re.compile(
    r"<\s*/?\s*[|｜][^<>]{0,400}\b(?:DSML|calls|invoke|parameter)\b[^<>]{0,400}>",
    re.I | re.S)
# 只认纯 DSL 属性/前缀：正常回答引用来源 www.ihchina.cn 是合理内容，不能当碎片误判。
FRAG_RE = re.compile(r'site:|string="(?:true|false)"|<｜｜|\| DSML', re.I)

c = httpx.Client(trust_env=False, timeout=30)
tok = c.post(BASE + "/auth/login",
             json={"username": "fagai_li", "password": "User@123"}).json()["data"]["accessToken"]
H = {"Authorization": "Bearer " + tok}
cid = c.post(BASE + "/conversations", headers=H,
             json={"title": "dsml-body-clean-verify"}).json()["data"]["id"]

# 复现问题（用户二次截图同款：让模型联网查非遗数据，最容易吐 DSML 工具调用块）
QUESTION = "统计网上的非遗信息，从 www.ihchina.cn 查询"
log_before = AGENT_LOG.stat().st_size if AGENT_LOG.exists() else 0
run_id = c.post(BASE + f"/conversations/{cid}/runs", headers=H, json={
    "text": QUESTION, "model_ref": "deepseek-reasoner", "kbOn": True,
}).json()["data"]["runId"]

thinks: list[str] = []
deltas: list[str] = []
with c.stream("GET", BASE + f"/runs/{run_id}/events", headers=H, timeout=150) as resp:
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

full_think = "".join(thinks)
full_msg = "".join(deltas)
print(f"[diag] think_len={len(full_think)} msg_len={len(full_msg)} "
      f"msg_head={full_msg[:180]!r}", flush=True)

check("B1a 思考过程无 DSML 标记", not DSML_RE.search(full_think),
      f"len={len(full_think)} hits={DSML_RE.findall(full_think)[:2]}")
check("B1b 回答正文无 DSML 标记", not DSML_RE.search(full_msg),
      f"len={len(full_msg)} hits={DSML_RE.findall(full_msg)[:2]}")
check("B2a 回答正文无 DSML 词汇", "DSML" not in full_msg.upper(),
      f"head={full_msg[:80]!r}")
check("B2b 回答正文无参数值碎片", not FRAG_RE.search(full_msg),
      f"hits={FRAG_RE.findall(full_msg)[:3]}")

# B3：证明本轮真的命中了 DSML 抑制，而不是模型恰好没吐导致「假绿」
new_log = ""
if AGENT_LOG.exists():
    try:
        with AGENT_LOG.open("rb") as f:
            f.seek(log_before)
            new_log = f.read().decode("utf-8", "replace")
    except Exception:
        pass
if "本轮正文停止外发" in new_log:
    check("B3 本轮命中 DSML 抑制（agent 新日志有 suppress 告警）", True, "证据充分")
else:
    _lines.append("SKIP B3 本轮新日志无 suppress 告警：上游可能未吐 DSML，B1/B2 属弱证据（不伪造验收）")
    print("SKIP B3 本轮新日志无 suppress 告警：上游可能未吐 DSML，B1/B2 属弱证据（不伪造验收）",
          flush=True)

for name, url in [
    ("B4a agent :8000", "http://127.0.0.1:8000/health"),
    ("B4b Java :8080", "http://127.0.0.1:8080/actuator/health"),
    ("B4c hub :8099", "http://127.0.0.1:8099/health"),
    ("B4d H5 :5181", "http://127.0.0.1:5181/"),
    ("B4e 管理端 :5173", "http://127.0.0.1:5173/"),
]:
    try:
        code = c.get(url, timeout=5).status_code
    except Exception:
        code = 0
    check(name, code == 200, code)

RESULT.write_text("\n".join(_lines) + "\nRESULT: " +
                  ("ALL PASS" if not _fails else "FAIL " + ",".join(_fails)) + "\n",
                  encoding="utf-8")
print("\n=== " + ("ALL PASS" if not _fails else "FAIL " + ",".join(_fails)) + " ===")
sys.exit(0 if not _fails else 1)
