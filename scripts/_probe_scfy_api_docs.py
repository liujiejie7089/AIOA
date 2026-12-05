#!/usr/bin/env python3
"""按 api-docs 全量探测非遗服务「免登录可调用」的 GET 接口。

来源：http://192.168.0.205:16060/scfy/v2/api-docs（swagger 2.0）
做法：对每个 GET 路径（跳过含 {id} 占位符的）不带参数打一次，分类：
  PUBLIC_DATA  —— 200 且 code=0 且 data 非空（可直接接入）
  PUBLIC_EMPTY —— 200 且 code=0 但 data 为空（可能需要参数，需人工补参复测）
  DENIED       —— 401/403 或 code!=0 且提示登录（需要登录态，不接入）
  ERROR        —— 5xx / 非 JSON
不做任何写操作：只发 GET。

用法：agent/.venv/Scripts/python.exe scripts/_probe_scfy_api_docs.py [base]
"""
from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://192.168.0.205:16060/scfy").rstrip("/")
DOC = ROOT / "logs" / "tmp" / "scfy-api-docs.json"
OUT = ROOT / "logs" / "tmp" / "scfy-probe.json"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


def probe(path: str) -> dict:
    url = BASE + path
    try:
        r = httpx.get(url, timeout=15, headers={"User-Agent": UA, "Accept": "application/json"},
                      follow_redirects=False)
    except Exception as exc:  # noqa: BLE001
        return {"path": path, "kind": "ERROR", "detail": f"{type(exc).__name__}: {exc}"[:120]}
    ct = r.headers.get("content-type", "")
    if r.status_code in (401, 403):
        return {"path": path, "kind": "DENIED", "status": r.status_code,
                "detail": (r.text or "")[:120]}
    if r.status_code >= 500:
        return {"path": path, "kind": "ERROR", "status": r.status_code, "detail": (r.text or "")[:120]}
    if "json" not in ct:
        return {"path": path, "kind": "NON_JSON", "status": r.status_code,
                "detail": ct[:60] + " " + (r.text or "")[:80]}
    try:
        j = r.json()
    except Exception as exc:  # noqa: BLE001
        return {"path": path, "kind": "ERROR", "status": r.status_code, "detail": str(exc)[:100]}
    code = j.get("code")
    msg = str(j.get("msg") or j.get("message") or "")[:80]
    data = j.get("data")
    if code not in (0, None):
        low = (msg + json.dumps(j, ensure_ascii=False)[:200]).lower()
        denied = any(k in low for k in ("登录", "login", "token", "未授权", "权限", "unauthorized"))
        return {"path": path, "kind": "DENIED" if denied else "ERROR",
                "status": r.status_code, "code": code, "detail": msg}
    empty = data in (None, "", [], {}) or (isinstance(data, dict) and not data)
    sample = ""
    if isinstance(data, dict):
        sample = ",".join(list(data.keys())[:8])
    elif isinstance(data, list) and data:
        sample = f"list[{len(data)}] " + json.dumps(data[0], ensure_ascii=False)[:120]
    return {"path": path, "kind": "PUBLIC_EMPTY" if empty else "PUBLIC_DATA",
            "status": r.status_code, "code": code, "detail": msg, "sample": sample[:200]}


def main() -> int:
    doc = json.loads(DOC.read_text(encoding="utf-8"))
    paths = doc["paths"]
    covered = {t["path"] for t in json.loads(
        (ROOT / "mcp-hub" / "mcp_hub" / "scfy" / "catalog.json").read_text(encoding="utf-8"))["tools"]}
    todo = []
    skipped = []
    for p, ops in paths.items():
        if "get" not in ops:
            continue
        if "{" in p:
            skipped.append(p)
            continue
        todo.append(p)
    print(f"GET 路径 {len(todo)} 条（含占位符跳过 {len(skipped)} 条），开始探测 {BASE}")
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(probe, todo))

    for r in results:
        r["covered"] = r["path"] in covered
    OUT.write_text(json.dumps({"base": BASE, "results": results, "skippedPlaceholders": skipped},
                              ensure_ascii=False, indent=2), encoding="utf-8")

    from collections import Counter
    print(Counter(r["kind"] for r in results))
    new_data = [r for r in results if r["kind"] == "PUBLIC_DATA" and not r["covered"]]
    print(f"\n=== 未接入且免登录有数据：{len(new_data)} 条 ===")
    for r in new_data:
        print(f"  {r['path']}  | {r.get('sample','')[:110]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
