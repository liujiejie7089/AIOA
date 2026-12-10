# -*- coding: utf-8 -*-
"""实测 scfy shop 族 13 个接口：**不传 cityName** 上游是否接受（2026-12-11）。

★ 背景（坑 208）：`catalog.json` 把这 13 个工具的 `cityName` 列入 `required`，
而同一条 description 写着「不传该参数表示全省数据」—— schema 与描述自相矛盾。
`_make_tool_fn` 按 `required` 决定参数有没有默认值 ⇒ FastMCP 生成的 inputSchema
**强制模型必须传** ⇒ 模型层面无法一次查全省，只能逐市州枚举 ⇒ 用户拿到「4 个市州」
的表却以为是全省（静默覆盖不全，不报错）。

改契约前必须先证明上游到底接受什么 —— 本脚本直接打上游（绕过 hub 的 required 校验），
对每个接口跑两次：不传 cityName / 传 cityName=成都市，并记录 code / msg / data 规模。

用法：agent/.venv/Scripts/python.exe mcp-hub/_probe_shop_cityname.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx

BASE = os.environ.get("AIOS_SCFY_BASE_URL",
                      "https://szbhpt.tsichuan.com/scfy").rstrip("/")
CATALOG = Path(__file__).resolve().parent / "mcp_hub" / "scfy" / "catalog.json"
DELAY = 0.4          # 官网有行为风控，逐个请求留间隔


def shop_tools() -> list[dict]:
    data = json.loads(CATALOG.read_text(encoding="utf-8"))
    return [t for t in data["tools"] if str(t["id"]).startswith("shop_")]


def summarize(data) -> str:
    if isinstance(data, dict):
        parts = []
        for k, v in list(data.items())[:5]:
            if isinstance(v, list):
                parts.append(f"{k}:{len(v)}条")
            elif isinstance(v, dict):
                parts.append(f"{k}:{len(v)}键")
            else:
                parts.append(f"{k}={str(v)[:20]}")
        return "；".join(parts)
    if isinstance(data, list):
        return f"列表 {len(data)} 条"
    return str(data)[:100] if data else "空"


def probe(c: httpx.Client, path: str, params: dict) -> dict:
    try:
        r = c.get(BASE + path, params=params)
    except Exception as exc:
        return {"http": None, "code": None, "msg": f"异常 {str(exc)[:120]}",
                "size": 0, "detail": ""}
    if r.status_code != 200:
        return {"http": r.status_code, "code": None, "msg": f"HTTP {r.status_code}",
                "size": 0, "detail": r.text[:120]}
    try:
        p = r.json()
    except Exception:
        return {"http": 200, "code": None, "msg": "非 JSON", "size": 0,
                "detail": r.text[:120]}
    code = p.get("code") if isinstance(p, dict) else None
    msg = str(p.get("msg") or "") if isinstance(p, dict) else ""
    data = p.get("data") if isinstance(p, dict) else p
    size = len(data) if isinstance(data, (list, dict)) else (len(str(data)) if data else 0)
    return {"http": 200, "code": code, "msg": msg, "size": size,
            "detail": summarize(data)}


def main() -> int:
    tools = shop_tools()
    print(f"base={BASE}  shop 工具 {len(tools)} 个\n")
    c = httpx.Client(trust_env=False, timeout=30,
                     headers={"User-Agent": "Mozilla/5.0 (scfy-probe)"})

    # 先拿一个真实 shop id（详情类接口必须带 id，否则上游回空对象且 code=0）
    shop_id = None
    r = probe(c, "/show/shop/shopTable", {"cityName": "成都市"})
    print(f"[发现] shopTable(成都市) code={r['code']} {r['detail'][:80]}")
    try:
        raw = c.get(BASE + "/show/shop/shopTable", params={"cityName": "成都市"}).json()
        rows = (raw.get("data") or {}).get("list") or []
        if rows and isinstance(rows[0], dict):
            shop_id = str(rows[0].get("id") or "")
    except Exception as exc:
        print("  取 shop id 失败：", exc)
    print(f"[发现] shop_id={shop_id}\n")
    time.sleep(DELAY)

    results = []
    for t in tools:
        tid, path = t["id"], t["path"]
        req = t["inputSchema"].get("required") or []
        props = t["inputSchema"].get("properties") or {}
        base_params: dict = {}
        if "id" in props and shop_id:
            base_params["id"] = shop_id
        # 对照组：带上 cityName（现状）
        with_city = dict(base_params, cityName="成都市")
        # 实验组：不传 cityName（本次要验证的）
        without = dict(base_params)

        a = probe(c, path, without)
        time.sleep(DELAY)
        b = probe(c, path, with_city)
        time.sleep(DELAY)

        accepts = a["code"] in (0, "0", None) and a["size"] > 0
        results.append({"id": tid, "path": path, "required": req,
                        "without": a, "with": b, "acceptsMissing": accepts})
        flag = "接受缺参" if accepts else "不接受  "
        print(f"[{flag}] {tid:<26} required={req}")
        print(f"    不传: http={a['http']} code={a['code']} size={a['size']} "
              f"msg={a['msg'][:40]!r} {a['detail'][:70]}")
        print(f"    传  : http={b['http']} code={b['code']} size={b['size']} "
              f"msg={b['msg'][:40]!r} {b['detail'][:70]}")

    out = Path(__file__).resolve().parent.parent / "docs" / "scfy-shop-cityname-probe-2026-12-11.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"baseUrl": BASE, "shopId": shop_id, "rows": results},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n报告：{out}")
    ok = [r["id"] for r in results if r["acceptsMissing"]]
    no = [r["id"] for r in results if not r["acceptsMissing"]]
    print(f"接受缺参 {len(ok)} 个：{ok}")
    print(f"不接受   {len(no)} 个：{no}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
