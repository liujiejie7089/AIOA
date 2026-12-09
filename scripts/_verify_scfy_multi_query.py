#!/usr/bin/env python3
"""非遗多维查询的**真实数据**验收（公网只读接口，带常规浏览器 UA）。

不是复制响应做桩：所有 API 结果都来自 ``https://szbhpt.tsichuan.com/scfy`` 的
真实 GET；MCP 调用由 ``invoke_fn`` 映射到同一批真实 HTTP 响应（hub 的租户闸门在
单测里另测）。联网兜底直接调用真实 ``web_search``。

同时记录「改动前」的证据：单接口不带过滤条件时返回全量，且 level 参数被静默忽略；
「改动后」是同一批真实数据经过确定性筛选后的结果。报告写到 docs/assets/…/real-data.json。

用法：agent/.venv/Scripts/python.exe scripts/_verify_scfy_multi_query.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from aios_ai.tools import heritage_query as hq  # noqa: E402
from aios_ai.tools import web_search  # noqa: E402

BASE = (os.getenv("AIOS_SCFY_BASE_URL") or "https://szbhpt.tsichuan.com/scfy").rstrip("/")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
OUT = ROOT / "docs" / "assets" / "scfy-multi-query" / "2026-11-29-real-data.json"

PATHS = {
    "mcp__scfy__project_list_by_area": "/show/project/getProjectListByArea",
    "mcp__scfy__inheritor_list_by_area": "/show/inheritor/getInheritorListByArea",
    "mcp__scfy__project_count_by_area": "/show/project/getProjectCountByArea",
    "mcp__scfy__project_type_data": "/show/project/getProjectTypeData",
    "mcp__scfy__project_batch_data": "/show/project/getProjectBatchData",
    "mcp__scfy__heritage_activity_by_year": "/show/acivity/getHeritageData",
}

results: list[tuple[str, bool, str]] = []
evidence: dict[str, Any] = {"base": BASE, "generatedAt": datetime.now(timezone.utc).isoformat()}


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))


@dataclass
class Outcome:
    ok: bool
    data: Any = None
    error: str = ""
    # 与真实 ToolOutcome 同契约：接入受控靠结构化布尔判定，不从错误文案猜。
    accessDenied: bool = False


def real_get(path: str, params: dict | None = None) -> dict:
    with httpx.Client(timeout=20.0, headers={"User-Agent": UA, "Accept": "application/json"},
                      trust_env=False) as client:
        resp = client.get(BASE + path, params=params or {})
        resp.raise_for_status()
        body = resp.json()
    if body.get("code") not in (0, None):
        raise RuntimeError(f"上游 code={body.get('code')} msg={body.get('msg')}")
    return body


async def invoke_fn(name: str, args: dict) -> Outcome:
    path = PATHS.get(name)
    if not path:
        return Outcome(False, None, f"未映射的工具：{name}")
    try:
        body = real_get(path, args)
    except Exception as exc:  # noqa: BLE001
        return Outcome(False, None, f"{type(exc).__name__}: {exc}")
    return Outcome(True, {"ok": True, "endpoint": path, "data": body.get("data")})


async def search_fn(args: dict):
    ok, data, error = await web_search.invoke(web_search.WEB_SEARCH_TOOL_NAME, args)
    return ok, data, error


async def run_query(filters: dict) -> dict:
    return await hq.invoke(filters, invoke_fn=invoke_fn, search_fn=search_fn)


async def main() -> int:
    # --------------------------------------------------------------- 改动前证据
    raw = real_get(PATHS["mcp__scfy__project_list_by_area"],
                   {"area": "成都市", "pageNum": 1, "pageSize": 100})
    raw_rows = (raw.get("data") or {}).get("dataList") or []
    evidence["before"] = {
        "tool": "project_list_by_area", "area": "成都市",
        "totalCount": (raw.get("data") or {}).get("totalCount"),
        "pageRows": len(raw_rows),
        "sampleNames": [r.get("project_name") for r in raw_rows[:8]],
        "levelParamIgnored": {},
    }
    check("B1 改动前：单接口返回的是整市州全量，不带项目名过滤",
          len(raw_rows) > 5 and any("蜀锦" in str(r.get("project_name")) for r in raw_rows),
          f"pageRows={len(raw_rows)}")
    # level 实测：county 与不传参的第一页首条应当一致（说明参数被静默忽略）
    county = real_get(PATHS["mcp__scfy__project_list_by_area"],
                      {"area": "成都市", "pageNum": 1, "pageSize": 3, "level": "county"})
    plain = real_get(PATHS["mcp__scfy__project_list_by_area"],
                     {"area": "成都市", "pageNum": 1, "pageSize": 3})
    c0 = ((county.get("data") or {}).get("dataList") or [{}])[0].get("project_name")
    p0 = ((plain.get("data") or {}).get("dataList") or [{}])[0].get("project_name")
    evidence["before"]["levelParamIgnored"] = {"level=county首条": c0, "不传level首条": p0}
    check("B2 改动前：level=county 被上游静默忽略（首条与不传参一致）", c0 == p0, f"{c0} vs {p0}")

    # --------------------------------------------------------------- 改动后：多维
    q1 = await run_query({"projectName": "蜀锦", "area": "成都市", "level": "country", "limit": 10})
    evidence["after_project"] = q1
    projects = [r for r in q1["results"] if r["kind"] == "project"]
    names = [r["fields"].get("project_name") for r in projects]
    check("A1 项目名+地区+级别三维筛选：只留蜀锦且级别为国家级",
          q1["ok"] and q1["mode"] == "api" and names
          and all(n == "蜀锦织造技艺" for n in names)
          and all(r["fields"].get("level_name") == "国家级" for r in projects),
          str(names))
    # 2026-12-09 刷新：来源字段在 2026-12-02 已收口为「数据源名称」，
    # endpoint / mcp__scfy__* 工具名属于调试信息，不允许再出现在结果里。
    check("A2 每条结果带 scfy 来源标识，且不泄漏 endpoint/工具名",
          all(r["source"]["kind"] == "scfy"
              and "四川非遗数据库" in r["source"].get("label", "")
              and "endpoint" not in r["source"]
              for r in q1["results"]))
    check("A3 级别有权威计数旁证（project_count_by_area）",
          "levelCount" in q1.get("stats", {}), str(q1.get("stats", {}).get("levelCount"))[:120])

    q2 = await run_query({"inheritor": "樊德然", "area": "成都市", "limit": 5})
    evidence["after_inheritor"] = q2
    inheritors = [r for r in q2["results"] if r["kind"] == "inheritor"]
    who = [r["fields"].get("name") for r in inheritors]
    check("A4 传承人姓名筛选：只要樊德然本人（同一人在不同级别会有多条真实记录）",
          q2["ok"] and who and all(n == "樊德然" for n in who)
          and not any(r["kind"] == "project" for r in q2["results"]), str(who))
    # 真实上游对同一姓名存在国家级/省级两条不同 UUID 记录，判据只认结构：
    # 36 位 UUID + "_" + 级别后缀；不硬编码某一条、也不假设主体相同。
    ids = [str(r["fields"].get("id", "")) for r in inheritors]
    check("A5 传承人字段含上游真实 id（36 位 UUID + 级别后缀）",
          bool(ids) and all(len(x.split("_")[0]) == 36 and "_" in x
                            and x.rsplit("_", 1)[1] in ("un", "country", "province", "city", "county")
                            for x in ids),
          str(ids))

    q3 = await run_query({"timeRange": "第一批", "limit": 5})
    evidence["after_time"] = q3
    check("A6 时间维度走批次接口，数值逐字取自上游",
          q3["ok"] and any(r["fields"].get("name") == "第一批" for r in q3["results"]),
          str(q3.get("stats", {}).get("batch"))[:120])

    q4 = await run_query({"category": "传统技艺", "area": "成都市", "limit": 5})
    evidence["after_category"] = q4
    check("A7 类别维度：给出门类统计且不谎称逐条筛过",
          q4["ok"] and "categoryCount" in q4.get("stats", {})
          and any("门类" in w for w in q4["warnings"]),
          str(q4["warnings"])[:120])

    # --------------------------------------------------------------- 联网兜底
    q5 = await run_query({"projectName": "根本不存在的非遗项目ZZZ999", "area": "成都市", "limit": 3})
    evidence["after_web_fallback"] = q5
    # docs/126 §3：搜到但判定无关要标 web_no_data，两者都算「真的搜过网」。
    check("A8 接口未命中 → 真实联网兜底（web_fallback / web_no_data）",
          q5["ok"] and q5["mode"] in ("web_fallback", "web_no_data"), f"mode={q5['mode']}")
    check("A9 兜底条目逐条带来源 url 与「未经非遗库核验」警告",
          all(r["source"].get("url", "").startswith("http") for r in q5["results"])
          and any("未经四川非遗数据库核验" in w for w in q5["warnings"]),
          str(q5.get("webQuery")))

    # --------------------------------------------------------------- 异常
    async def denied(_name, _args):
        return Outcome(False, None, "接入受控：本机构未开通该连接器", accessDenied=True)

    q6 = await hq.invoke({"projectName": "蜀锦"}, invoke_fn=denied, search_fn=search_fn)
    check("A10 接入受控不联网兜底（不绕过租户闸门）",
          not q6["ok"] and q6["mode"] == "denied" and q6["results"] == [])

    async def broken(_name, _args):
        return Outcome(False, None, "非遗服务返回 HTTP 503")

    q7 = await hq.invoke({"projectName": "蜀锦"}, invoke_fn=broken, search_fn=search_fn)
    # 用户可见错误已收口（docs/108/126）：只说「数据源暂时不可用」，
    # HTTP 状态码/接口地址只进服务端日志，不能回注模型。
    check("A11 上游 503 判失败，不说成「没有这个非遗」也不泄漏状态码",
          not q7["ok"] and q7["mode"] == "error"
          and "503" not in (q7.get("error") or "")
          and "稍后重试" in (q7.get("error") or ""), str(q7.get("error")))

    # --------------------------------------------------------------- 格式稳定
    check("A12 三种模式返回形状稳定（ok/tool/query/results/sources/warnings 恒在）",
          all({"ok", "tool", "query", "results", "sources", "warnings"} <= set(x)
              for x in (q1, q5, q6)))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"报告：{OUT}")

    bad = [n for n, ok, _ in results if not ok]
    for name, ok, detail in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ← {detail}" if detail else ""))
    print(f"\n{len(results) - len(bad)}/{len(results)} 通过")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
