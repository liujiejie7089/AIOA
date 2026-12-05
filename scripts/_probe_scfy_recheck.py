# -*- coding: utf-8 -*-
"""2026-12-06 二次实测：改 ScfyCatalog 契约前，把「与现有登记冲突」的候选接口逐个用真实参数打一遍。

为什么必须重测：契约里 deprecated_eco_pager_image 写着「只返回 pager、没有任何数据列表」，
而第一轮探测结论说内网能返 105 张图。两者不能同时为真 —— 契约是唯一事实源，
写错会直接把「能用的接口」永久标成废弃。冲突项一律以本脚本实测为准。

双环境：内网 http://192.168.0.205:16060/scfy 与公网 https://szbhpt.tsichuan.com/scfy。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx

INNER = "http://192.168.0.205:16060/scfy"
PUBLIC = "https://szbhpt.tsichuan.com/scfy"
OUT = Path("D:/aios/logs/tmp/scfy-recheck.json")

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
}


def shape(obj, depth=0):
    """把回包压成一行可读形状：列表给出条数与首项键，字典给键名。"""
    if isinstance(obj, dict):
        return ",".join(obj.keys())[:220]
    if isinstance(obj, list):
        if not obj:
            return "list[0]"
        return f"list[{len(obj)}] " + json.dumps(obj[0], ensure_ascii=False)[:200]
    return str(obj)[:120]


def probe(client, base, path, params):
    try:
        r = client.get(base + path, params=params, timeout=20)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "err": f"{type(exc).__name__}: {exc}"[:160]}
    if r.status_code != 200:
        return {"ok": False, "http": r.status_code}
    try:
        body = r.json()
    except Exception:  # noqa: BLE001
        return {"ok": False, "nonjson": r.text[:160]}
    if not isinstance(body, dict):
        return {"ok": True, "raw": shape(body)}
    code = body.get("code")
    data = body.get("data")
    # code 缺失（None）也是成功：/nmch/projectStatistics 这一组回包没有 code 字段
    if code not in (0, "0", None):
        return {"ok": False, "code": code, "msg": str(body.get("msg"))[:120]}
    return {"ok": True, "code": code, "shape": shape(data),
            "data": data}


def main() -> int:
    cases: list[tuple[str, str, dict]] = []

    with httpx.Client(headers=HEADERS, follow_redirects=False) as c:
        # ---------- 先取真实 id ----------
        video_id = None
        eco_id = None
        addr_id = None
        try:
            r = c.get(INNER + "/show/image/statisticalList",
                      params={"imageType": "1"}, timeout=20)
            d = r.json().get("data") or []
            if isinstance(d, list) and d:
                video_id = str(d[0].get("id"))
            elif isinstance(d, dict):
                lst = d.get("dataList") or d.get("list") or []
                if lst:
                    video_id = str(lst[0].get("id"))
        except Exception as exc:  # noqa: BLE001
            print("[warn] 取 videoId 失败:", exc)
        try:
            r = c.get(INNER + "/show/ecologicalArea/getAreasTopFewList", timeout=20)
            d = r.json().get("data") or {}
            lst = d.get("areasTopFewList") or d.get("list") or []
            if lst:
                eco_id = str(lst[0].get("ecologicalarea_id"))
        except Exception as exc:  # noqa: BLE001
            print("[warn] 取 ecologicalAreaId 失败:", exc)
        try:
            r = c.get(INNER + "/show/shop/healthDemonstrationBaseList",
                      params={"pageNum": 1, "pageSize": 3}, timeout=20)
            d = r.json().get("data") or {}
            lst = d.get("dataList") or d.get("list") or []
            if lst:
                addr_id = str(lst[0].get("addr_id") or lst[0].get("id"))
        except Exception as exc:  # noqa: BLE001
            print("[warn] 取 addrId 失败:", exc)

        print(f"[ids] videoId={video_id} ecologicalAreaId={eco_id} addrId={addr_id}")

        # ---------- 冲突项：保护区图片分页（现有契约登记为「无数据列表」）----------
        if eco_id:
            for extra in ({}, {"pageNum": 1, "pageSize": 5},
                          {"pageNum": 1, "pageSize": 5, "type": "2"}):
                cases.append(("/show/ecologicalArea/getPagerTravelImageUrl",
                              f"eco={eco_id} extra={extra}",
                              {"ecologicalAreaId": eco_id, **extra}))
            cases.append(("/show/ecologicalArea/getEcologicalAreaImageUrl",
                          f"eco={eco_id} type=2",
                          {"ecologicalAreaId": eco_id, "type": "2"}))

        # ---------- 冲突项：影像明细（需要 videoId）----------
        if video_id:
            for p in ("/show/image/inheritorInfo", "/show/image/platformList",
                      "/show/image/platformStatistical"):
                cases.append((p, f"videoId={video_id}", {"videoId": video_id}))
        # 不传 videoId 的形态，确认必填性
        for p in ("/show/image/inheritorInfo", "/show/image/platformList",
                  "/show/image/platformStatistical"):
            cases.append((p, "no videoId", {}))

        # ---------- getShowImageList（登记 dataList 恒空）----------
        for it in ("0", "1"):
            cases.append(("/show/image/getShowImageList", f"imageType={it}",
                          {"imageType": it, "pageNum": 1, "pageSize": 5}))

        # ---------- 中医药基地详情 ----------
        if addr_id:
            cases.append(("/show/shop/healthDemonstrationBaseDetail", f"addrId={addr_id}",
                          {"addrId": addr_id}))

        # ---------- 项目统计环形：确认 area 必填 & 简称/全称 ----------
        for p in ("/nmch/projectStatistics/getInheritorTypeCircular",
                  "/nmch/projectStatistics/getNmchProjectTypeCircular"):
            cases.append((p, "no area", {}))
            cases.append((p, "area=成都市(简称)", {"area": "成都市"}))
            cases.append((p, "area=甘孜州(简称)", {"area": "甘孜州"}))
            cases.append((p, "area=甘孜藏族自治州(全称)", {"area": "甘孜藏族自治州"}))
        for p in ("/nmch/projectStatistics/getInheritorTypeCircularInfoList",
                  "/nmch/projectStatistics/getNmchProjectTypeCircularInfoList"):
            cases.append((p, "area=成都市 page", {"area": "成都市", "pageNum": 1, "pageSize": 5}))
            cases.append((p, "no area page", {"pageNum": 1, "pageSize": 5}))

        # ---------- 舆情 5 个新接口：登记「列表全空」，需确认 ----------
        for p, params in (
            ("/show/opinion/opinionData", {"topNum": 5}),
            ("/show/opinion/opinionVolumeTrend", {"nearDays": 30}),
            ("/show/opinion/opinionWarnData", {"topNum": 5}),
            ("/show/opinion/originMap", {"topNum": 5}),
            ("/show/opinion/proportionMedia", {"topNum": 5}),
        ):
            cases.append((p, "default", params))

        # ---------- 参数陷阱复核：reportPeriod / project_type ----------
        cases.append(("/show/learningFacilities/getLearningFacilitiesNum",
                      "reportPeriod=2023", {"reportPeriod": "2023"}))
        cases.append(("/show/rescue/getRescueNum", "reportPeriod=2023",
                      {"reportPeriod": "2023"}))

        # ---------- 逐项双环境执行 ----------
        results = []
        for path, label, params in cases:
            row = {"path": path, "label": label, "params": params}
            for env_name, base in (("inner", INNER), ("public", PUBLIC)):
                row[env_name] = probe(c, base, path, params)
                time.sleep(0.15)
            results.append(row)
            i, p = row["inner"], row["public"]
            print(f"\n== {path}  [{label}]")
            print(f"   inner : {i.get('shape') or i}")
            print(f"   public: {p.get('shape') or p}")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[done] {len(results)} 条 -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
