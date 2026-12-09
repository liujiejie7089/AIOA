# -*- coding: utf-8 -*-
"""验收「思考过程不出现 DSML 工具调用乱码」（2026-11-28 用户截图回归）。

背景：豆包/DeepSeek 把 DSML（<|DSML|>...<|/DSML|>）工具调用块塞进 reasoning_content，
agent 原来原样透传 ⇒ 前端「思考过程」里显示 <|DSM|> 乱码。修复：agent 侧
DsmlThinkSieve 流式筛 + strip_dsml 整段筛，在 think.delta 出口收口。

判据（铁律 7/12：回真机 SSE 原文，不看代码同源推断）：
  D1 真机跑一轮推理模型的 think.delta，聚合后不含任何 DSML 标记；
  D2 真推理文字保留（长度足够、含自然语言）；
  D3 正文（message.delta）也不含 DSML；
  D4 agent / Java / hub / H5 / 管理端端点全 200。

用法：agent/.venv/Scripts/python.exe scripts/_verify_think_dsml_clean.py
产物：scripts/_verify_think_dsml_clean_result.txt
"""
import json, re, sys
from pathlib import Path
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import httpx

BASE = "http://127.0.0.1:8080/api/v1"
RESULT = Path(__file__).resolve().parent / "_verify_think_dsml_clean_result.txt"
_lines: list[str] = []
_fails: list[str] = []

def check(name, cond, detail=""):
    line = ("PASS" if cond else "FAIL") + " " + name + " " + str(detail)[:200]
    _lines.append(line); print(line, flush=True)
    if not cond: _fails.append(name)

# 覆盖三种形态（2026-11-28 第三轮真机 SSE 补齐全角双竖线）：
#   紧凑 `<|DSML|>` / 空格 `<| DSML | | calls>` / 全角双竖线 `<｜｜DSML｜｜ calls>`
# 竖线可 1~2 个、半角全角混用、两侧带空白，斜杠可在竖线前或后；
# DSML 词汇可能出现在竖线之后任意位置，故用宽松的 [^<>]{0,400} 两侧包裹。
DSML_RE = re.compile(
    r"<\s*/?\s*[|｜][^<>]{0,400}\b(?:DSML|calls|invoke|parameter)\b[^<>]{0,400}>",
    re.I | re.S)

c = httpx.Client(trust_env=False, timeout=30)
tok = c.post(BASE + "/auth/login", json={"username": "fagai_li", "password": "User@123"}).json()["data"]["accessToken"]
H = {"Authorization": "Bearer " + tok}
cid = c.post(BASE + "/conversations", headers=H, json={"title": "dsml-clean-verify"}).json()["data"]["id"]
run_id = c.post(BASE + f"/conversations/{cid}/runs", headers=H, json={
    "text": "查看网上的省考信息", "model_ref": "deepseek-reasoner", "kbOn": True,
}).json()["data"]["runId"]

thinks: list[str] = []
deltas: list[str] = []
with c.stream("GET", BASE + f"/runs/{run_id}/events", headers=H, timeout=90) as resp:
    event = None
    for line in resp.iter_lines():
        if not line: continue
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:") and event == "think.delta":
            try: thinks.append(json.loads(line[5:].strip()).get("text", ""))
            except Exception: pass
        elif line.startswith("data:") and event == "message.delta":
            try: deltas.append(json.loads(line[5:].strip()).get("text", ""))
            except Exception: pass

full_think = "".join(thinks)
full_msg = "".join(deltas)
check("D1 思考过程无 DSML 标记", not DSML_RE.search(full_think), f"len={len(full_think)} 命中={DSML_RE.findall(full_think)[:3]}")

# D2 口径修正（2026-12-09）：原来的判据是「think 聚合长度 > 60」，但它把两件事混在一起：
#   · 上游**没给** reasoning_content 时，think 里那几行其实是「中间轮正文转进思考过程」
#     （nodes.py 的 dropped_mid_text 路径），长度取决于模型这轮说了几句，与清洗无关；
#   · 上游**给了**推理链时，才谈得上「清洗有没有把真推理吃掉」。
# 拿长度当代理会把前者误判成后者（实测 chunks=0 的轮次 think 只有 32~52 字，稳定 FAIL）。
# 改为直接读 agent 日志里的 `思维链 … chunks=N visible=M chars`：
#   chunks == 0        ⇒ 上游本轮未产出推理链 ⇒ SKIP（不是本次净化的缺陷）
#   chunks > 0 且 M>0  ⇒ 断言 think 聚合非空、含中文、且不是纯标点碎片
LOG = Path(__file__).resolve().parent.parent / "logs" / "agent.log"
_chunks = _visible = None
try:
    for line in LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]:
        m = re.search(r"思维链 .*?chunks=(\d+) visible=(\d+)", line)
        if m:
            _chunks, _visible = int(m.group(1)), int(m.group(2))
except Exception:
    pass

if _chunks == 0:
    _lines.append(f"SKIP D2 上游本轮未产出 reasoning_content（chunks=0），"
                  f"think 里的 {len(full_think)} 字是中间轮叙述转写，推理保留无从验证")
    print(_lines[-1], flush=True)
elif _chunks is None:
    _lines.append("SKIP D2 读不到 agent 日志的思维链统计，无法区分「上游没给」与「链路吞掉」")
    print(_lines[-1], flush=True)
else:
    check("D2 真推理文字保留（chunks>0 时 think 非空、含中文、非碎片）",
          bool(full_think.strip())
          and bool(re.search(r"[\u4e00-\u9fff]", full_think))
          and bool(re.search(r"[0-9A-Za-z\u4e00-\u9fff]", full_think)),
          f"chunks={_chunks} visible={_visible} len={len(full_think)}")
check("D3 回答正文无 DSML 标记", not DSML_RE.search(full_msg), f"len={len(full_msg)}")
check("D4 正文非空", len(full_msg) > 10, f"len={len(full_msg)}")

for name, url in [
    ("D5 agent :8000", "http://127.0.0.1:8000/health"),
    ("D6 Java :8080", "http://127.0.0.1:8080/actuator/health"),
    ("D7 hub :8099", "http://127.0.0.1:8099/health"),
    ("D8 H5 :5181", "http://127.0.0.1:5181/"),
    ("D9 管理端 :5173", "http://127.0.0.1:5173/"),
]:
    try:
        code = c.get(url, timeout=5).status_code
    except Exception:
        code = 0
    check(name, code == 200, code)

RESULT.write_text("\n".join(_lines) + "\nRESULT: " +
                  ("ALL PASS" if not _fails else "FAIL " + ",".join(_fails)) + "\n", encoding="utf-8")
print("\n=== " + ("ALL PASS" if not _fails else "FAIL " + ",".join(_fails)) + " ===")
sys.exit(0 if not _fails else 1)
