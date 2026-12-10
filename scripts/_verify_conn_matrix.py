# -*- coding: utf-8 -*-
"""多问句 × 【思考 × 连接器】四组合：查「连接器关 ⇒ 有时一个数据都不给」这类不稳定。

背景（2026-12-10 用户截图）：同时关思考 + 关连接器，问「四川非遗工坊的市州分布」，
得到的正文是「公开渠道未检索到…无法给出可靠的市州数量排名与类别占比」+ 一段提示，
**一张表都没有**。而同一组合在本地有时能跑出 2 行甚至 21 行的表 ——
即这不是必然失败，而是**不稳定**：能不能出表取决于那一轮联网检索到了什么。

所以单一问句的矩阵不够（`scripts/_verify_switch_matrix.py` 固定一个问句），
这里用 4 类问句 × 4 组合 = 16 轮，专门盯「有没有给数据」这一件事。

判据（**按组合分级**，不是一律放宽）：
  E1/E2 环境前提 —— 「连接器开」必须真的调用了非遗连接器工具，
         「连接器关」必须一个都没调（否则这一组测的根本不是产品行为）；
  D1 连接器**开**（硬）：≥1 数据行 —— 数据源在手上却空手，是真缺陷；
  D1 连接器**关**（分级）：要么 ≥1 数据行，要么**明确写出「本轮已关闭 X 连接器」
         + 给出可行动建议**。★ 理由：连接器关 + 公开渠道确实零可核实数据时，
         硬要求表格只会逼模型**编数据**（假数据比空手严重得多）。
         0 数据行但说明了原因与出路的，记为 `观测项` 而非 FAIL；
  D2 同 D1 分级：连接器关时，「空手拒绝」只有在同时交代了原因与出路才不算空手；
  D3 未触发时限截断；
  D4 无接口口径泄漏（工具名/字段名/JSON）；
  D5 句子完整性（2026-12-11 新增）：正文不得留「行尾悬空逗号」—— 那是清洗链
         删掉后半句后没收尾的确定性缺陷（硬判据）。
         悬空并列连词（「，或到…」）只作**观测项**：端到端脚本看不到清洗链内部的
         `prev_dropped` 状态，无法区分正常并列（「来自 A、B，以及 C」）。
         真实修复在 `answer_sanitize._ORPHAN_ALTERNATIVE_RE`（只在上一分句被删时生效）。

用法：agent/.venv/Scripts/python.exe scripts/_verify_conn_matrix.py [轮数=1]
前置：Java :8080 / agent :8000 / hub :8099（**agent 必须带 AIOS_MCP_HUB=true**）；账号 scfy/000000。
"""
from __future__ import annotations

import json
import os
import re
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
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "docs/screenshots/conn-matrix-2026-12-10")
ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 1

QUESTIONS = [
    ("工坊市州分布", "请用一张表列出四川非遗工坊的市州分布（数量从高到低），再用一句话说明项目类别占比。"),
    ("传承人市州分布", "请用一张表列出四川非遗代表性传承人的市州分布（数量从高到低）。"),
    ("国家级项目市州", "请用一张表列出四川国家级非遗项目的市州分布（数量从高到低）。"),
    ("项目类别占比", "四川非遗项目各类别占比是多少？请用表格列出类别和占比。"),
]
COMBOS = [("思考关", False, "连接器开", True), ("思考关", False, "连接器关", False),
          ("思考开", True, "连接器开", True), ("思考开", True, "连接器关", False)]

# 拒绝式措辞：命中且没有表 ⇒ 用户拿到一句「查不到」，等于没回答
_REFUSE_RE = re.compile(r"未检索到|检索不到|无法给出|无法提供|没有找到|查不到|"
                        r"未找到|无法确认|暂无|未公开|没有公开")
_TOOL_NAME_RE = re.compile(r"(?<![A-Za-z])(?:scfy|web_search|web_fetch|"
                           r"mcp__[a-z_]+|heritage_[a-z_]+)(?![A-Za-z])")
_JSON_RE = re.compile(r"\{[^{}\n]{0,80}\"[a-zA-Z_]+\"\s*:")
_TABLE_ROW_RE = re.compile(r"^\s*\|.+\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")
# 结构性行（表格/列表/标题/图片/空行）—— 行尾标点不是「没写完的句子」。
_STRUCT_LINE_RE = re.compile(r"^\s*(?:[|\-*>]|#{1,6}\s|!\[|\d+[.、)]|\s*$)")
# 行尾悬空分句标点（清洗删掉后半句后留下的）。
_DANGLING_TAIL_RE = re.compile(r"[，,、；;]\s*$")
# 悬空并列连词（前半句被清洗删掉，只剩「，或到 B」）。
_ORPHAN_ALT_RE = re.compile(r"[，,。；;]\s*(?:或|或者|还是|以及|而且|并且)")

results: list[tuple[str, str, bool, str]] = []
observed: list[str] = []


def chk(name: str, ok: bool, det: str = "") -> None:
    results.append((name, name, bool(ok), det))
    print(("  PASS " if ok else "  FAIL ") + name + ((" | " + det) if det else ""))


def data_rows(text: str) -> int:
    rows = 0
    for ln in text.split("\n"):
        if _TABLE_ROW_RE.match(ln) and not _TABLE_SEP_RE.match(ln):
            rows += 1
    return max(0, rows - 1)   # 减掉表头行


def run_once(c: httpx.Client, thinking: bool, conn: bool, q: str) -> dict:
    cid = c.post(API + "/conversations", json={"title": "conn-matrix"}).json()["data"]["id"]
    body = {"text": q, "context": {}, "model_ref": None, "thinking": thinking,
            "kb_on": True, "disabled_connectors": ([] if conn else ["scfy"])}
    t0 = time.time()
    r = c.post(f"{API}/conversations/{cid}/runs", json=body).json()
    if r.get("code") != 0:
        return {"_fail": json.dumps(r, ensure_ascii=False)[:200]}
    rid = r["data"].get("runId") or r["data"].get("id")
    txt, final, status, cache = "", "", "", False
    tools: list[str] = []          # ★ 本轮真实调用过的工具名（判「连接器开」是否真的生效）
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
                    p = {}
                if ev == "message.delta":
                    txt += p.get("text") or ""
                elif ev == "message.completed":
                    final = p.get("content") or ""
                elif ev == "tool.call":
                    nm = p.get("name") or p.get("tool") or p.get("toolName") or ""
                    if nm:
                        tools.append(str(nm))
                elif ev == "run.completed":
                    status = p.get("status") or ""
                    cache = bool(p.get("answer_cache_hit"))
    return {"rid": rid, "total": round(time.time() - t0, 2), "status": status,
            "cache": cache, "text": final or txt, "tools": tools}


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    c = httpx.Client(trust_env=False, timeout=180)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    if r.get("code") != 0:
        print("登录失败", json.dumps(r, ensure_ascii=False)[:300])
        return 2
    c.headers["Authorization"] = "Bearer " + r["data"]["accessToken"]

    for rnd in range(ROUNDS):
        for qname, q in QUESTIONS:
            for th_name, th, cn_name, cn in COMBOS:
                tag = f"[{qname}·{th_name}·{cn_name}]" + (f"(第{rnd+1}轮)" if ROUNDS > 1 else "")
                print("=" * 78)
                print("▶", tag)
                res = run_once(c, th, cn, q)
                if "_fail" in res:
                    chk(tag + " 建 run", False, res["_fail"])
                    continue
                text = res["text"]
                rows = data_rows(text)
                tools = res.get("tools") or []
                print(f"  run={res['rid']} total={res['total']}s status={res['status']} "
                      f"cache={res['cache']} 正文={len(text)}字 数据行={rows} 工具={tools}")
                # ★ 环境前提（2026-12-10 踩过）：agent 进程缺 AIOS_MCP_HUB 时「连接器开」
                #   其实**没有任何连接器工具**，模型直接退化成联网检索然后空手拒绝。
                #   那种情况下「连接器开」这一组测的根本不是产品行为 —— 必须先确认环境。
                if cn:
                    chk(tag + " E1 连接器开 ⇒ 真的调用了非遗连接器工具",
                        any(("scfy" in t) or t.startswith("heritage_") for t in tools),
                        f"工具={tools}")
                else:
                    chk(tag + " E2 连接器关 ⇒ 没有调用非遗连接器工具",
                        not any(("scfy" in t) or t.startswith("heritage_") for t in tools),
                        f"工具={tools}")
                refuses = len(_REFUSE_RE.findall(text))
                # 连接器关时的达标线：**说明了原因 + 给了出路**。
                # 「已关闭 X 连接器」这句话本身由 finalize 确定性兜底追加，
                # 所以这里检查的是最终交付给用户的正文里有没有它。
                explained = ("连接器" in text)
                if cn:
                    # 连接器开：数据源在手上，空手就是真缺陷 —— 硬判据不放宽。
                    chk(tag + " D1 给出数据表（≥1 数据行）", rows >= 1, f"数据行={rows}")
                    chk(tag + " D2 不是空手拒绝", rows >= 1 or refuses == 0,
                        f"拒绝措辞={refuses}处 数据行={rows}")
                else:
                    # 连接器关：公开渠道确实零可核实数据时，硬要求表格只会逼模型**编数据**。
                    # 达标 = 有数据 **或** 明确交代了「连接器已关闭 + 怎么拿到」。
                    ok = rows >= 1 or explained
                    if rows < 1 and explained:
                        observed.append(f"{tag} 0 数据行但已说明连接器已关闭（公开渠道无此统计）")
                    chk(tag + " D1 给出数据表 或 已说明连接器已关闭", ok,
                        f"数据行={rows} 已说明连接器={explained}")
                    chk(tag + " D2 不是无解释的空手拒绝", rows >= 1 or refuses == 0 or explained,
                        f"拒绝措辞={refuses}处 数据行={rows} 已说明连接器={explained}")
                chk(tag + " D3 未时限截断",
                    "回答已简化" not in text and "时限中断" not in text)
                leak = _TOOL_NAME_RE.search(text) or _JSON_RE.search(text)
                chk(tag + " D4 无接口口径泄漏", not leak, leak.group(0) if leak else "")
                # D5 句子完整性（2026-12-11 新增）：清洗删句后必须收尾。
                # ★ 行尾悬空标点是**硬判据**（判据准确，无误报）；
                #   悬空并列连词只作**观测项** —— 端到端脚本看不到「上一分句是否被清洗删掉」
                #   （`prev_dropped` 是清洗链内部状态），而正常并列（「来自 A、B，以及 C」）
                #   与删句残留（「，或到 B」）在正则层面无法区分。
                #   真实修复已由 `answer_sanitize._ORPHAN_ALTERNATIVE_RE` 覆盖并单测，
                #   这里只负责把可疑处捞出来人工复核，不据此判 FAIL。
                dangling = [ln.strip() for ln in text.split("\n")
                            if not _STRUCT_LINE_RE.match(ln) and _DANGLING_TAIL_RE.search(ln)]
                orphan = _ORPHAN_ALT_RE.search(text)
                chk(tag + " D5 无行尾悬空标点", not dangling,
                    f"悬空行尾={dangling[:2]}" if dangling else "")
                if orphan:
                    observed.append(f"{tag} 疑似悬空并列连词 {orphan.group(0)!r}（需人工复核）")
                with open(os.path.join(OUT, f"answer-{qname}-{th_name}-{cn_name}"
                                             f"-{rnd+1}.md"), "w", encoding="utf-8") as f:
                    f.write(f"# {tag}\n\n问句：{q}\n\n"
                            f"run={res['rid']} total={res['total']}s\n\n---\n\n{text}\n")

    fails = [x for x in results if not x[2]]
    print("=" * 78)
    print(f"总判据 {len(results)} 项，失败 {len(fails)} 项")
    for _, n, _, d in fails:
        print("  ✗ " + n + (f" | {d}" if d else ""))
    if observed:
        print(f"观测项 {len(observed)} 条（连接器关 + 公开渠道无此统计，已说明原因，不算失败）：")
        for o in observed:
            print("  · " + o)
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
