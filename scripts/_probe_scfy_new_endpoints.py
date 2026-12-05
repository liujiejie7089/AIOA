#!/usr/bin/env python3
"""候选新接口的「双环境 + 真实参数」复测。

对每个候选：内网（192.168.0.205:16060）与公网（szbhpt.tsichuan.com）各打一次，
带真实参数（videoId / ecologicalAreaId / addrId 从其它免登录接口现取），
用来判断「能不能接进 catalog」以及「是否只在某个环境可用」。

用法：agent/.venv/Scripts/python.exe scripts/_probe_scfy_new_endpoints.py
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
INNER = "http://192.168.0.205:16060/scfy"
PUBLIC = "https://szbhpt.tsichuan.com/scfy"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
H = {"User-Agent": UA, "Accept": "application/json"}


def get(base: str, path: str, params: dict | None = None) -> dict:
    try:
        r = httpx.get(base + path, params=params or {}, timeout=20, headers=H,
                      follow_redirects=False)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "why": f"{type(exc).__name__}: {exc}"[:100]}
    try:
        j = r.json()
    except Exception:  # noqa: BLE001
        return {"ok": False, "why": f"non-json status={r.status_code} {(r.text or '')[:80]}"}
    code = j.get("code")
    data = j.get("data")
    empty = data in (None, "", [], {}) or (isinstance(data, dict) and not data)
    sample = ""
    if isinstance(data, dict):
        sample = ",".join(list(data.keys())[:8])
    elif isinstance(data, list) and data:
        sample = f"list[{len(data)}] " + json.dumps(data[0], ensure_ascii=False)[:100]
    return {"ok": code in (0, None) and not empty, "code": code, "status": r.status_code,
            "msg": str(j.get("msg") or "")[:60], "empty": empty, "sample": sample[:160]}


def main() -> int:
    # 先取真实 id
    vids, eco_ids, addr_ids = [], [], []
    r = get(INNER, "/show/image/getShowImageList", {"imageType": "1", "pageNum": 1, "pageSize": 3})
    print("影像展播列表：", r)
    try:
        raw = httpx.get(INNER + "/show/image/getShowImageList",
                        params={"imageType": "1", "pageNum": 1, "pageSize": 3},
                        timeout=20, headers=H).json()
        for it in (raw.get("data") or {}).get("dataList") or []:
            for k in ("id", "videoId", "video_id"):
                if it.get(k):
                    vids.append(str(it[k]))
                    break
    except Exception as exc:  # noqa: BLE001
        print("取 videoId 失败", exc)
    try:
        raw = httpx.get(INNER + "/show/ecologicalArea/getAreasTopFewList",
                        timeout=20, headers=H).json()
        data = raw.get("data")
        items = data if isinstance(data, list) else (data or {}).get("list") or (data or {}).get("dataList") or []
        for it in items[:3]:
            for k in ("id", "ecologicalAreaId", "areaId"):
                if isinstance(it, dict) and it.get(k):
                    eco_ids.append(str(it[k]))
                    break
    except Exception as exc:  # noqa: BLE001
        print("取 ecologicalAreaId 失败", exc)
    try:
        raw = httpx.get(INNER + "/show/shop/healthDemonstrationBaseList",
                        timeout=20, headers=H).json()
        data = raw.get("data")
        items = data if isinstance(data, list) else (data or {}).get("list") or (data or {}).get("dataList") or []
        for it in items[:3]:
            for k in ("addrId", "id"):
                if isinstance(it, dict) and it.get(k):
                    addr_ids.append(str(it[k]))
                    break
    except Exception as exc:  # noqa: BLE001
        print("取 addrId 失败", exc)
    print("videoId:", vids[:3], "ecoId:", eco_ids[:3], "addrId:", addr_ids[:3])

    cands: list[tuple[str, dict]] = [
        ("/show/learningFacilities/getLearningFacilitiesNum", {}),
        ("/show/learningFacilities/getLearningFacilitiesAreaCountList", {}),
        ("/show/rescue/getRescueNum", {}),
        ("/show/rescue/getRecordTypeList", {}),
        ("/show/rescue/getRecordPeopleAndFundList", {}),
        ("/show/rescue/getRecordObjectData", {}),
        ("/show/rescue/getOutComeList", {}),
        ("/show/opinion/opinionData", {"topNum": 5}),
        ("/show/opinion/opinionVolumeTrend", {"nearDays": 30}),
        ("/show/opinion/opinionWarnData", {"topNum": 5}),
        ("/show/opinion/originMap", {"topNum": 5}),
        ("/show/opinion/proportionMedia", {"topNum": 5}),
        ("/show/image/getShowImageList", {"imageType": "1", "pageNum": 1, "pageSize": 5}),
        ("/nmch/projectStatistics/getInheritorTypeCircular", {}),
        ("/nmch/projectStatistics/getNmchProjectTypeCircular", {}),
        ("/nmch/projectStatistics/getInheritorTypeCircularInfoList", {"pageNum": 1, "pageSize": 5}),
        ("/nmch/projectStatistics/getNmchProjectTypeCircularInfoList", {"pageNum": 1, "pageSize": 5}),
    ]
    if vids:
        cands += [
            ("/show/image/inheritorInfo", {"videoId": vids[0]}),
            ("/show/image/platformList", {"videoId": vids[0]}),
            ("/show/image/platformStatistical", {"videoId": vids[0]}),
        ]
    if eco_ids:
        cands += [
            ("/show/ecologicalArea/getEcologicalAreaImageUrl", {"ecologicalAreaId": eco_ids[0]}),
            ("/show/ecologicalArea/getPagerTravelImageUrl", {"ecologicalAreaId": eco_ids[0]}),
        ]
    if addr_ids:
        cands += [("/show/shop/healthDemonstrationBaseDetail", {"addrId": addr_ids[0]})]

    out = []
    for path, params in cands:
        i = get(INNER, path, params)
        p = get(PUBLIC, path, params)
        out.append({"path": path, "params": params, "inner": i, "public": p})
        print(f"\n{path} {params}\n  内网 ok={i['ok']} {i.get('msg','')} {i.get('sample','')[:90]}"
              f"\n  公网 ok={p['ok']} {p.get('msg','')} {p.get('sample','')[:90]}")
    (ROOT / "logs" / "tmp" / "scfy-new-endpoints.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
