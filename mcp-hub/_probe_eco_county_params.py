# -*- coding: utf-8 -*-
"""排查「羌族文化生态保护区项目：茂县/理县首次查不到」——上游参数形态实测。

截图（2026-12-11 13:53）：思考过程称「汶川县、松潘县、黑水县已返回项目记录；
茂县、理县当前未获取到项目数据」。怀疑是**参数形态**导致静默空集：
  · eco_tourist_county_data 的 area 只认 12 位行政区划编码，传县名返回全零不报错；
  · nmch_project_type_circular_info_list 的 area 只认市州简称 / 「四川省」，
    传区县名可能同样静默 total=0。

本探针直接打上游（绕过 hub schema），对每个县跑两种参数，记录 code / 数据量。

用法：agent/.venv/Scripts/python.exe mcp-hub/_probe_eco_county_params.py
"""
from __future__ import annotations

import json
import os
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx

BASE = os.environ.get("AIOS_SCFY_BASE_URL",
                      "https://szbhpt.tsichuan.com/scfy").rstrip("/")
C = httpx.Client(trust_env=False, timeout=30,
                 headers={"User-Agent": "Mozilla/5.0 (scfy-probe)"})


def get(path, params=None):
    try:
        r = C.get(BASE + path, params=params or {})
    except Exception as e:
        return {"http": None, "code": None, "detail": "异常 " + str(e)[:100], "data": None}
    if r.status_code != 200:
        return {"http": r.status_code, "code": None, "detail": "HTTP %d" % r.status_code, "data": None}
    try:
        p = r.json()
    except Exception:
        return {"http": 200, "code": None, "detail": "非JSON " + r.text[:80], "data": None}
    d = p.get("data") if isinstance(p, dict) else p
    size = (len(d) if isinstance(d, (list, dict))
            else (len(str(d)) if d else 0))
    return {"http": 200, "code": p.get("code") if isinstance(p, dict) else None,
            "msg": str(p.get("msg") or "")[:60] if isinstance(p, dict) else "",
            "size": size, "data": d,
            "detail": ("%s:%s" % (type(d).__name__, size))}


def main():
    print("BASE", BASE)
    # 1) 合法 areaId 入口
    r = get("/show/ecologicalArea/getTouristCountyList")
    print("\n[1] touristCountyList", r["code"], r["detail"])
    d = r["data"]
    rows = []
    if isinstance(d, list):
        rows = d
    elif isinstance(d, dict):
        for v in d.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                rows = v
                break
    print("  样例:", json.dumps(rows[:2], ensure_ascii=False)[:500])
    targets = ["汶川县", "松潘县", "黑水县", "茂县", "理县"]
    codes = {}
    for row in rows:
        name = str(row.get("short_name") or row.get("name") or "")
        for t in targets:
            if t in name or name in t:
                codes[t] = str(row.get("id") or row.get("areaId") or "")
    print("  命中编码:", codes)

    # 2) eco_tourist_county_data：县名 vs 编码
    print("\n[2] eco_tourist_county_data（area=县名 / area=12位编码）")
    for t in targets:
        by_name = get("/show/ecologicalArea/getTouristCountyData", {"area": t})
        time.sleep(0.35)
        by_code = (get("/show/ecologicalArea/getTouristCountyData", {"area": codes[t]})
                   if codes.get(t) else {"code": None, "size": 0, "detail": "无编码"})
        time.sleep(0.35)
        print("  %-5s name→code=%s size=%s | code=%s→code=%s size=%s"
              % (t, by_name["code"], by_name["size"],
                 codes.get(t) or "-", by_code["code"], by_code["size"]))

    # 3) nmch 名录项目明细：县名 vs 市州简称
    print("\n[3] nmch_project_type_circular_info_list（area=县名 / 阿坝州 / 四川省）")
    for t in targets:
        for area in (t, "阿坝州", "四川省"):
            r = get("/nmch/projectStatistics/getNmchProjectTypeCircularInfoList",
                    {"area": area, "pageNum": 1, "pageSize": 100})
            time.sleep(0.35)
            total = None
            if isinstance(r["data"], dict):
                total = r["data"].get("totalCount") or r["data"].get("total")
            print("  %-5s area=%-6s code=%s size=%-4s total=%s"
                  % (t, area, r["code"], r["size"], total))


if __name__ == "__main__":
    main()
