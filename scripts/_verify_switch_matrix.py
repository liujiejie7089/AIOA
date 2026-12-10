# -*- coding: utf-8 -*-
"""【思考 × 知识库 × 连接器】八组合矩阵验收（2026-12-10）。

用户诉求：不同开关组合下还有没有「格式展示 / 接口信息展示给用户 / 生成中断等待」三类问题。

三层判据：
  A. 接口层（SSE 时序）—— 抓 TTFT、最大事件间隔、总时长、是否收到 run.completed、
     有没有 error 帧、有没有「时限中断」兜底文案。
  B. 正文层（内容）—— 接口/字段/工具名/参数名/JSON 报文不得出现在给用户的正文里；
     Markdown 表格必须结构完整（表头 + 分隔线 + ≥1 数据行），不得压扁成 `||`。
  C. 渲染层（浏览器 375px）—— 把完成帧正文喂给前端排版函数，确认渲染成真表格、
     没有「本轮只列出了表头」、没有裸竖线、页面不横向溢出。

用法：agent/.venv/Scripts/python.exe scripts/_verify_switch_matrix.py [问句]
前置：Java :8080 / agent :8000 / hub :8099 / H5 :5181
账号必须是 scfy/000000（tenant 5，manifest 带 scfy）。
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
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "switch-matrix-2026-12-10")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
USER = ("scfy", "000000")

QUESTION = (sys.argv[1] if len(sys.argv) > 1 else
            "请用一张表列出四川各市州非遗代表性传承人数量前 10 名")

# —— 接口信息泄漏判据（给用户看的正文里不许出现）——
_TOOL_NAME_RE = re.compile(
    r"mcp__|scfy_|heritage_|shop_map_chart|shop_pie_and_stores|project_type_data|"
    r"inheritor_count_by_area|nmch_|web_search|web_fetch|function_call|DSML|"
    r"tools/call|/api/v1|/mcp/", re.I)
# 小写字段名（introduction / workshopByCity / tool_name …）
_FIELD_RE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b|\b[a-z]{2,}(?:[A-Z][a-z]{2,})+\b")
# ★ 2026-12-10 首轮矩阵实测修正：政府/门户站点 URL 里的文章编号
#   （`.../201111/t20111128_765151.html`）形似 snake_case，但它在**引用链接**里，
#   是公开来源标识、不是内部字段名。判据先把 Markdown 链接与裸 URL 摘掉再匹配。
_MD_LINK_RE = re.compile(r"\[[^\]\n]*\]\([^)\n]*\)")
_URL_RE = re.compile(r"https?://[^\s)\]，。；]+")
_JARGON_RE = re.compile(
    # ★ 2026-12-10 矩阵实测修正：裸「字段」过宽 —— 「含申报地区或单位字段」说的是
    #   政府公开名录表格里的**列**，是正常中文。单独「字段」不再判，
    #   只认「字段名」这类带"名"的、以及与内部语境共现的写法。
    r"字段名|键名|参数名|属性名|工具名|调用了?|"
    # 「返回」只在**接口/字段语境**里才算泄漏；「公开检索未返回」「检索返回的多是…」
    # 是描述联网搜索的正常中文，首轮矩阵把它们误判成泄漏（2026-12-10 实测）。
    r"(?:接口|字段|参数|属性|键名|工具)[^，。；\n]{0,6}返回|返回(?:值|结果|报文|体|字段|参数)|"
    r"(?:接口|参数|属性)[^，。；\n]{0,6}字段|"
    r"该字段|此字段|取自[^，。；\n]{0,12}字段")
_JSON_DUMP_RE = re.compile(r"^\s*[\[{].*[\]}]\s*$", re.M)

# —— 表格结构判据 ——
_TABLE_SEP_RE = re.compile(r"^\|[\s:|-]+\|$")


def parse_tables(text: str) -> list[dict]:
    """把正文里的 Markdown 表格块解析出来，逐块判结构是否完整。"""
    lines = text.split("\n")
    tables, i, n = [], 0, len(lines)
    while i < n:
        if lines[i].strip().startswith("|"):
            j = i
            while j < n and lines[j].strip().startswith("|"):
                j += 1
            block = [x.strip() for x in lines[i:j] if x.strip()]
            sep_at = next((k for k, x in enumerate(block) if _TABLE_SEP_RE.match(x)), -1)
            tables.append({
                "lines": len(block),
                "sep_at": sep_at,
                "data_rows": (len(block) - sep_at - 1) if sep_at >= 0 else 0,
                "head": block[0] if block else "",
            })
            i = j
        else:
            i += 1
    return tables


def check_content(text: str) -> list[tuple[str, bool, str]]:
    """正文层判据。返回 (名称, 是否通过, 细节)。"""
    out: list[tuple[str, bool, str]] = []
    if not text.strip():
        return [("B0 正文非空", False, "空正文")]

    hits = sorted(set(_TOOL_NAME_RE.findall(text)))
    out.append(("B1 无工具名/内部路径", not hits, ",".join(hits)[:160]))

    # 字段名判据：先摘掉 Markdown 链接与裸 URL（文章编号不是字段名，见 _MD_LINK_RE 注释）
    _for_field = _URL_RE.sub(" ", _MD_LINK_RE.sub(" ", text))
    fields = sorted(set(_FIELD_RE.findall(_for_field)))
    # 白名单：常见英文缩写不是字段名
    fields = [f for f in fields if f.lower() not in ("n/a", "e_mail")]
    out.append(("B2 无字段名（snake_case/camelCase）", not fields, ",".join(fields)[:160]))

    jar = sorted(set(_JARGON_RE.findall(text)))
    out.append(("B3 无「接口/字段/调用/返回」话术", not jar, ",".join(jar)[:160]))

    out.append(("B4 无 JSON 报文", not _JSON_DUMP_RE.search(text),
                (_JSON_DUMP_RE.search(text) or [""])[0][:120] if _JSON_DUMP_RE.search(text) else ""))

    out.append(("B5 表格未压扁（无 `||`）", "||" not in text, ""))

    tables = parse_tables(text)
    bad = [t for t in tables if t["sep_at"] < 0 or t["data_rows"] <= 0]
    out.append((f"B6 表格结构完整（共 {len(tables)} 张）", not bad,
                json.dumps(bad, ensure_ascii=False)[:200]))

    # ★ 2026-12-10 矩阵实测修正：「（回答已简化）」是**诚实标注**，本身不是缺陷
    #   （与 scripts/_verify_fast_mode_shot.py 的 F4 同口径）。真正要抓的是
    #   「标注前面没有实质内容」—— 那才是「生成不完整」。
    #   观测项 truncated 只记录是否发生，不判红。
    truncated = "回答已简化" in text or "时限中断" in text
    if truncated:
        pre = text.split("（回答已简化）")[0].split("本次生成被时限中断")[0]
        out.append(("B7 出现截断标注时正文有实质内容（≥100 字或含表格）",
                    len(pre.strip()) >= 100 or "|" in pre,
                    f"preLen={len(pre.strip())} hasTable={'|' in pre}"))
    else:
        out.append(("B7 未触发时限截断", True, ""))

    # ★ 2026-12-10 矩阵实测发现的真实缺陷：占比列 `7.8%→5.1%`（自我纠正痕迹）。
    #   已加出口清洗 drop_self_correction_arrows，这里作为回归判据钉住。
    arrow = re.search(r"\d+(?:\.\d+)?\s*%\s*(?:→|->|⇒|=>)\s*\d+(?:\.\d+)?\s*%", text)
    out.append(("B8 无自我纠正箭头（`7.8%→5.1%`）", not arrow, arrow.group(0) if arrow else ""))

    # ★ 2026-12-10 矩阵实测发现的遗留：截断后正文末尾停在半个词上
    #   （「…以及各市州文旅局的分」）。`trim_dangling_sentence` 的悬空词表不认
    #   「分」这种单字，判定「半句」缺乏可靠判据，误伤风险高于收益 ⇒ 记为观测项。
    if truncated:
        tail = text.split("（回答已简化）")[0].rstrip().split("\n")[-1].strip()
        mid_word = bool(tail) and tail[-1] not in "。！？!?）」』”\"'：:；;"
        out.append(("B9 截断末尾未停在半个词上（观测）", not mid_word, f"tail={tail[-40:]!r}"))
    return out


def run_once(c: httpx.Client, combo: dict, q: str) -> dict:
    """跑一个组合，返回时序与正文。"""
    conv = c.post(API + "/conversations", json={"title": "matrix"}).json()
    cid = conv["data"]["id"]
    body = {"text": q, "context": {}, "model_ref": None,
            "thinking": combo["thinking"],
            "kb_on": combo["kb"],
            "disabled_connectors": (["scfy"] if not combo["conn"] else [])}
    t0 = time.time()
    r = c.post(f"{API}/conversations/{cid}/runs", json=body).json()
    if r.get("code") != 0:
        return {"_fail": "建 run 失败 " + json.dumps(r, ensure_ascii=False)[:300]}
    rid = r["data"].get("runId") or r["data"].get("id")

    events: list[tuple[float, str]] = []
    stream_body, think_body, final, status, err = "", "", "", "", ""
    cache_hit = False
    deadline = time.time() + 180
    try:
        with c.stream("GET", f"{API}/runs/{rid}/events",
                      headers={"Accept": "text/event-stream"}) as resp:
            buf = ""
            for chunk in resp.iter_text():
                if time.time() > deadline:
                    events.append((time.time() - t0, "__TIMEOUT__"))
                    break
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
                    events.append((time.time() - t0, ev))
                    try:
                        p = json.loads(data) if data else {}
                    except Exception:
                        p = {}
                    if ev == "message.delta":
                        stream_body += p.get("text") or ""
                    elif ev == "think.delta":
                        think_body += p.get("text") or ""
                    elif ev == "message.completed":
                        final = p.get("content") or ""
                    elif ev == "error":
                        err = json.dumps(p, ensure_ascii=False)[:300]
                    elif ev == "run.completed":
                        status = p.get("status") or ""
                        cache_hit = bool(p.get("answer_cache_hit"))
    except Exception as exc:  # noqa: BLE001
        err = "流读取异常 " + str(exc)[:200]

    total = time.time() - t0
    times = [t for t, _ in events]
    gaps = [round(b - a, 2) for a, b in zip(times, times[1:])] or [0.0]
    first_delta = next((t for t, e in events if e in ("message.delta", "think.delta")), None)
    return {
        "run_id": rid, "total": round(total, 2),
        "ttft": round(first_delta, 2) if first_delta is not None else None,
        "max_gap": max(gaps), "events": len(events),
        "has_completed": any(e == "run.completed" for _, e in events),
        "status": status, "err": err, "cache_hit": cache_hit,
        "stream_body": stream_body, "think": think_body,
        "final": final or stream_body,
    }


def check_timing(res: dict, combo: dict) -> list[tuple[str, bool, str]]:
    """接口层判据：生成中断 / 等待。"""
    out = []
    out.append(("A1 收到 run.completed（未中断）", res["has_completed"],
                f"status={res['status']} events={res['events']}"))
    out.append(("A2 无 error 帧", not res["err"], res["err"][:160]))
    out.append(("A3 无 180s 硬超时", not any(e == "__TIMEOUT__" for _, e in []) and res["total"] < 180,
                f"total={res['total']}s"))
    # 深度模式有 60s 软截止 + 15s grace；快速模式 12s + 24s 硬上限。留足余量。
    bound = 100 if combo["thinking"] else 45
    out.append((f"A4 总时长 < {bound}s", res["total"] < bound, f"total={res['total']}s"))
    out.append(("A5 最大事件间隔 < 30s（无卡死等待）", res["max_gap"] < 30, f"maxGap={res['max_gap']}s"))
    out.append(("A6 有首字（TTFT）", res["ttft"] is not None, f"ttft={res['ttft']}"))
    # 思考开关语义
    if combo["thinking"]:
        out.append(("A7 思考开 ⇒ 有 think.delta", len(res["think"]) > 0, f"think={len(res['think'])} 字"))
    else:
        out.append(("A7 思考关 ⇒ 无 think.delta", len(res["think"]) == 0, f"think={len(res['think'])} 字"))
    return out


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    c = httpx.Client(trust_env=False, timeout=120)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    if r.get("code") != 0:
        print("登录失败", json.dumps(r, ensure_ascii=False)[:300])
        return 2
    tok = r["data"]["accessToken"]
    c.headers["Authorization"] = "Bearer " + tok
    session = json.dumps({"token": tok, "user": r["data"]["user"]}, ensure_ascii=False)

    combos = []
    for th in (False, True):
        for kb in (True, False):
            for cn in (True, False):
                combos.append({"thinking": th, "kb": kb, "conn": cn,
                               "name": f"思考{'开' if th else '关'}·知识库{'开' if kb else '关'}"
                                       f"·连接器{'开' if cn else '关'}"})

    results: list[tuple[str, str, bool, str]] = []
    captured: list[tuple[str, str]] = []

    print(f"问句：{QUESTION}\n")
    for combo in combos:
        print("=" * 78)
        print("▶", combo["name"])
        res = run_once(c, combo, QUESTION)
        if "_fail" in res:
            print("  失败：", res["_fail"])
            results.append((combo["name"], "建 run", False, res["_fail"][:160]))
            continue
        print(f"  run={res['run_id']} total={res['total']}s ttft={res['ttft']}s "
              f"maxGap={res['max_gap']}s events={res['events']} status={res['status']} "
              f"cacheHit={res['cache_hit']} think={len(res['think'])}字 "
              f"stream={len(res['stream_body'])}字 final={len(res['final'])}字")

        for nm, ok, det in check_timing(res, combo):
            results.append((combo["name"], nm, ok, det))
            print(("  PASS " if ok else "  FAIL ") + nm + ((" | " + det) if det else ""))
        for nm, ok, det in check_content(res["final"]):
            results.append((combo["name"], nm, ok, det))
            print(("  PASS " if ok else "  FAIL ") + nm + ((" | " + det) if det else ""))
        # 思考块同样不许漏接口口径
        if combo["thinking"] and res["think"]:
            th_hits = sorted(set(_TOOL_NAME_RE.findall(res["think"])))
            th_jar = sorted(set(_JARGON_RE.findall(res["think"])))
            ok = not th_hits and not th_jar
            det = ",".join(th_hits + th_jar)[:160]
            results.append((combo["name"], "B8 思考块无接口口径", ok, det))
            print(("  PASS " if ok else "  FAIL ") + "B9 思考块无接口口径"
                  + ((" | " + det) if det else ""))
        captured.append((combo["name"], res["final"]))
        _safe = re.sub(r"[^\w一-鿿]+", "_", combo["name"])
        with open(os.path.join(OUT, f"answer-{_safe}.md"), "w", encoding="utf-8") as fh:
            fh.write(res["final"] or "")
        print("  ---- 正文（前 260 字）----")
        print("  " + (res["final"][:260] or "（空）").replace("\n", "\n  "))

    # —— 渲染层：把每份正文喂给前端排版函数 ——
    print("=" * 78)
    print("▶ 渲染层（375px）")
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 375, "height": 812}, device_scale_factor=2,
                            is_mobile=True, has_touch=True)
        ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(session))
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        ctx.add_init_script("localStorage.setItem('aios_think_mode','0');")
        pg = ctx.new_page()
        pg.route("**/fonts.googleapis.com/**", lambda rt: rt.abort())
        pg.route("**/fonts.gstatic.com/**", lambda rt: rt.abort())
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaInput", timeout=30_000)
        pg.wait_for_timeout(1200)

        for name, text in captured:
            pg.evaluate("""(text) => {
                const old = document.getElementById('probe');
                if(old) old.remove();
                const wrap = document.createElement('div');
                wrap.id = 'probe';
                wrap.className = 'bubble ans';
                wrap.style.cssText = 'position:fixed;left:0;top:0;right:0;z-index:99999;'
                                    + 'background:#fff;padding:12px;max-height:100vh;overflow:auto';
                wrap.innerHTML = '<span class="tx"></span>';
                document.body.appendChild(wrap);
                setAnswerContent(wrap.querySelector('.tx'), text, true);
            }""", text)
            pg.wait_for_timeout(350)
            dom = pg.evaluate("""() => {
                const el = document.getElementById('probe');
                const tbs = el.querySelectorAll('table.ans-table');
                let rows = 0;
                tbs.forEach(t => { rows += t.querySelectorAll('tbody tr').length; });
                const txt = el.innerText || '';
                return {
                    tables: tbs.length, rows: rows,
                    emptyNote: el.querySelectorAll('.ans-empty-table').length,
                    rawPipes: txt.split('|').length - 1,
                    docW: document.documentElement.scrollWidth
                };
            }""")
            md_tables = len(parse_tables(text))
            ok_tbl = (dom["tables"] == md_tables and dom["emptyNote"] == 0
                      and (md_tables == 0 or dom["rows"] >= 1))
            ok_pipe = dom["rawPipes"] == 0
            ok_w = dom["docW"] <= 376
            for nm, ok, det in (
                    (f"C1 渲染出 {md_tables} 张真表格", ok_tbl,
                     f"domTables={dom['tables']} rows={dom['rows']} emptyNote={dom['emptyNote']}"),
                    ("C2 无裸竖线（表格源码没当纯文本显示）", ok_pipe, f"rawPipes={dom['rawPipes']}"),
                    ("C3 375px 不横向溢出", ok_w, f"scrollWidth={dom['docW']}")):
                results.append((name, nm, ok, det))
                print(("  PASS " if ok else "  FAIL ") + f"[{name}] " + nm
                      + ((" | " + det) if det else ""))
            pg.screenshot(path=os.path.join(OUT, f"render-{len(captured) and captured.index((name, text)) + 1:02d}.png"))
        pg.close(); ctx.close(); b.close()

    # —— 汇总 ——
    print("=" * 78)
    failed = [(a, b_, d) for a, b_, ok, d in results if not ok]
    print(f"总判据 {len(results)} 项，失败 {len(failed)} 项")
    for a, b_, d in failed:
        print(f"  ✗ [{a}] {b_} | {d}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
