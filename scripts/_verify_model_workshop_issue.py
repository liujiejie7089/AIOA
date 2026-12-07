# -*- coding: utf-8 -*-
"""多模型对比：非遗工坊查询「慢且差」到底是不是模型问题（2026-12-07）。

用户问「查看其他模型是否有这个问题」。根因排查已定位在**编排层**
（intent_filter 族映射 + builder 工坊分支），发生在模型调用之前 ⇒ 理论上模型无关。
本脚本用真实上游做受控实验验证：

  模型（DeepSeek / 通义千问）× 场景（修复前编排 / 修复后编排）
    · 修复前：旧 prompt（无工坊分支）+ 全量 84 个 scfy 工具全塞给模型
    · 修复后：新 prompt（含工坊分支）+ 收窄到 shop/facility 族 + 编排工具
  观察：模型是否选中工坊工具、是否拒答、输入词元（= 慢的直接来源）。

不依赖 hub/Java（那些只影响「工具执行」，本实验只测「工具选择」这一决策环节）。
密钥只读环境变量，绝不落盘、不打印。

运行：agent/.venv/Scripts/python.exe scripts/_verify_model_workshop_issue.py
"""
from __future__ import annotations

try:
    import sys
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import json
import os
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

QUESTION = "四川非遗工坊的分布和类别情况怎么样？"
CATALOG = ROOT / "mcp-hub" / "mcp_hub" / "scfy" / "catalog.json"
OUT = ROOT / "docs" / "screenshots" / "model-workshop-compare-2026-12-07"

# 本机三家：DeepSeek / 通义走环境变量，MiniMax 从 agent/.env 补读（值绝不打印）
MODELS = [
    {"name": "minimax", "url": "https://api.minimax.chat/v1/chat/completions",
     "env": "MINIMAX_API_KEY", "model": "MiniMax-M3.1-Flash"},
    {"name": "deepseek", "url": "https://api.deepseek.com/chat/completions",
     "env": "DEEPSEEK_API_KEY", "model": "deepseek-chat"},
    {"name": "qwen", "url": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
     "env": "DASHSCOPE_API_KEY", "model": "qwen-plus"},
]


def load_dotenv_keys() -> None:
    """从 agent/.env 补读缺失的密钥到进程内存（不打印、不落盘）。"""
    env_file = ROOT / "agent" / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k.endswith("_API_KEY") and v and not os.environ.get(k):
            os.environ[k] = v

# 修复后 prompt 里新增的工坊分支 —— 用它还原「修复前」的 system（精确回退这几句）
NEW_BRANCH = (
    "用户问非遗工坊/店铺的分布、数量、类别、清单、销售额时，"
    "**优先调用 heritage_workshop_query**，它一次返回工坊数量、项目类型分布、"
    "区域分布、经营汇总和清单；不要用 heritage_query 冒充工坊查询，"
    "也不要联网或凭记忆补数。工具表里没有 heritage_workshop_query 时，"
    "才直接调用 mcp__scfy__shop_pie_and_stores / shop_map_chart / "
    "shop_category_sum / shop_table，并把返回字段逐字写进回答。"
)
OLD_DATA_SRC = (
    "如果本轮工具表里既没有 heritage_query / heritage_workshop_query，"
    "也没有任何 mcp__scfy__ 工具，就是非遗数据源未开通："
    "只能如实告知用户，不得调用 web_search 或用联网资料/记忆补答非遗项目、工坊、传承人、数量，"
)
NEW_DATA_SRC_OLD = (
    "如果本轮工具表里没有 heritage_query 或任何 mcp__scfy__ 工具，就是非遗数据源未开通："
    "只能如实告知用户，不得调用 web_search 或用联网资料/记忆补答非遗项目、传承人、数量，"
)


def real_system() -> str:
    from aios_ai.contracts import RunRequest, UserContext
    from aios_ai.prompt import builder
    req = RunRequest(run_id="cmp", conversation_id=1, text=QUESTION,
                     user_context=UserContext(user_id=1, tenant_id=1))
    return builder.build_messages(req)[0]["content"]


def old_system(new: str) -> str:
    """把新增的工坊分支精确回退，得到修复前的 system。"""
    s = new.replace(NEW_BRANCH, "")
    s = s.replace(OLD_DATA_SRC, NEW_DATA_SRC_OLD)
    return s


def load_tools() -> list[dict]:
    cat = json.loads(CATALOG.read_text(encoding="utf-8"))
    out = []
    for t in cat["tools"]:
        out.append({"type": "function", "function": {
            "name": "mcp__scfy__" + t["id"],
            "description": str(t.get("summary") or "")[:200],
            "parameters": t.get("inputSchema") or {"type": "object", "properties": {}},
        }})
    return out


def builtin_tools() -> list[dict]:
    """修复后的内置编排工具（含工坊一站式）。"""
    from aios_ai.tools import heritage_query as hq
    from aios_ai.tools import heritage_workshop_query as hw
    return [hw.HERITAGE_WORKSHOP_QUERY_TOOL, hq.HERITAGE_QUERY_TOOL]


def old_builtin_tools() -> list[dict]:
    """修复前只有 heritage_query，没有工坊编排工具。"""
    from aios_ai.tools import heritage_query as hq
    return [hq.HERITAGE_QUERY_TOOL]


def narrow_tools(all_scfy: list[dict]) -> list[dict]:
    """修复后的收窄口径：shop/facility 族 + 编排工具 + 内置工具。"""
    from aios_ai.tools.intent_filter import (
        _scfy_tool_families, _tool_in_families, mcp_tool_short_name,
    )
    fam = _scfy_tool_families(QUESTION)
    kept = [t for t in all_scfy
            if _tool_in_families(mcp_tool_short_name(t), fam)]
    return builtin_tools() + kept


def call(model: dict, system: str, tools: list[dict]) -> dict:
    key = os.environ.get(model["env"], "")
    if not key:
        return {"error": "no key"}
    body = {
        "model": model["model"],
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": QUESTION}],
        "tools": tools,
        "tool_choice": "auto",
        "temperature": 0.1,
        "max_tokens": 600,
    }
    t0 = time.time()
    try:
        r = httpx.post(model["url"],
                       headers={"Authorization": "Bearer " + key,
                                "Content-Type": "application/json"},
                       json=body, timeout=90, trust_env=False)
        ms = int((time.time() - t0) * 1000)
        if r.status_code != 200:
            return {"error": f"HTTP {r.status_code}", "ms": ms, "detail": r.text[:200]}
        msg = r.json()["choices"][0]["message"]
        calls = [c.get("function", {}).get("name", "") for c in (msg.get("tool_calls") or [])]
        return {"ms": ms, "calls": calls,
                "content": (msg.get("content") or "")[:400],
                "usage": r.json().get("usage") or {}}
    except Exception as exc:  # noqa: BLE001
        return {"error": type(exc).__name__, "ms": int((time.time() - t0) * 1000),
                "detail": str(exc)[:200]}


def judge(res: dict) -> str:
    if res.get("error"):
        return "ERROR"
    calls = res.get("calls") or []
    if any("heritage_workshop_query" in c or "shop_" in c for c in calls):
        return "TOOL_OK"
    if any("heritage_query" in c for c in calls):
        return "WRONG_TOOL"
    if calls:
        return "OTHER_TOOL:" + ",".join(calls)
    txt = res.get("content") or ""
    if any(w in txt for w in ("无法查询", "无法获取", "抱歉", "没有权限", "不能查询")):
        return "REFUSAL"
    return "NO_TOOL"


def main() -> int:
    load_dotenv_keys()
    new_sys = real_system()
    old_sys = old_system(new_sys)
    assert "heritage_workshop_query" in new_sys, "新 prompt 必须含工坊分支"
    assert "heritage_workshop_query" not in old_sys, "旧 prompt 还原失败"
    all_scfy = load_tools()
    narrow = narrow_tools(all_scfy)

    scenarios = [
        ("修复前", old_sys, all_scfy + old_builtin_tools()),   # 旧 prompt + 全量 84 + 只有 heritage_query
        ("修复后", new_sys, narrow),
    ]
    report: dict = {"question": QUESTION, "models": {}, "tools": {
        "all_scfy": len(all_scfy), "narrow": len(narrow)}}
    print(f"工具数：修复前 {len(all_scfy)}+ | 修复后 {len(narrow)}\n")

    for m in MODELS:
        if not os.environ.get(m["env"]):
            print(f"[{m['name']}] 无密钥，跳过")
            continue
        report["models"][m["name"]] = {}
        print(f"=== {m['name']} ===")
        for sname, system, tools in scenarios:
            res = call(m, system, tools)
            verdict = judge(res)
            res["verdict"] = verdict
            report["models"][m["name"]][sname] = res
            usage = res.get("usage") or {}
            print(f"  {sname}: {verdict} | {res.get('ms')}ms | "
                  f"in={usage.get('prompt_tokens')} | calls={res.get('calls')}")
            if verdict in ("REFUSAL", "NO_TOOL", "WRONG_TOOL"):
                print(f"    content={res.get('content') or res.get('detail') or ''}")

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "result.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n报告：{OUT / 'result.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
