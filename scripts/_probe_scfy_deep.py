# -*- coding: utf-8 -*-
"""深入查看二次实测回包的实际内容：顶层键名不足以判断「有没有数据」。

重点核对：
1. getPagerTravelImageUrl 的 pager 里到底有没有图片列表（现有契约登记为「没有」）
2. getEcologicalAreaImageUrl 的 imageList 长度
3. getShowImageList 的 dataList 长度
4. 舆情 5 接口的 *List 长度
5. 环形接口的 total 与 area 简称/全称差异
"""

from __future__ import annotations

import json
import sys

import httpx

INNER = "http://192.168.0.205:16060/scfy"
PUBLIC = "https://szbhpt.tsichuan.com/scfy"
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
}
ECO = "5f199a336e2e44efab9c5541f4138fe9"
VIDEO = "1000002"


def lenof(v):
    if v is None:
        return "None"
    if isinstance(v, list):
        return f"list[{len(v)}]"
    if isinstance(v, dict):
        return "dict{" + ",".join(v.keys()) + "}"
    return repr(v)[:80]


def show(c, base, tag, path, params, keys):
    try:
        r = c.get(base + path, params=params, timeout=20)
        body = r.json()
    except Exception as exc:  # noqa: BLE001
        print(f"  {tag}: ERR {exc}")
        return
    d = body.get("data") if isinstance(body, dict) else body
    parts = []
    for k in keys:
        if isinstance(d, dict):
            parts.append(f"{k}={lenof(d.get(k))}")
        else:
            parts.append(f"data={lenof(d)}")
            break
    print(f"  {tag}: " + " | ".join(parts))
    return d


def main() -> int:
    with httpx.Client(headers=HEADERS, follow_redirects=False) as c:
        for base, tag in ((INNER, "inner"), (PUBLIC, "public")):
            print(f"\n===== {tag} {base} =====")

            print("[1] getPagerTravelImageUrl")
            for extra in ({}, {"pageNum": 1, "pageSize": 5},
                          {"pageNum": 1, "pageSize": 5, "type": "2"},
                          {"pageNum": 1, "pageSize": 5, "type": "3"}):
                d = show(c, base, tag, "/show/ecologicalArea/getPagerTravelImageUrl",
                         {"ecologicalAreaId": ECO, **extra}, ["pager"])
                if isinstance(d, dict) and isinstance(d.get("pager"), dict):
                    p = d["pager"]
                    print("      pager keys:", list(p.keys()))
                    for k, v in p.items():
                        print(f"        {k} = {lenof(v)}")
                print("      params:", extra)

            print("[2] getEcologicalAreaImageUrl type=2")
            for t in ("1", "2", "3", "4", "5"):
                d = show(c, base, tag, "/show/ecologicalArea/getEcologicalAreaImageUrl",
                         {"ecologicalAreaId": ECO, "type": t}, ["imageList"])

            print("[3] getAllTravelImageUrl（现有可用接口，对照）")
            show(c, base, tag, "/show/ecologicalArea/getAllTravelImageUrl",
                 {"ecologicalAreaId": ECO}, ["imageList"])

            print("[4] getShowImageList")
            for it in ("0", "1"):
                d = show(c, base, tag, "/show/image/getShowImageList",
                         {"imageType": it, "pageNum": 1, "pageSize": 5},
                         ["dataList", "totalCount"])

            print("[5] 影像明细 videoId=" + VIDEO)
            show(c, base, tag, "/show/image/inheritorInfo", {"videoId": VIDEO}, ["inheritorInfo"])
            show(c, base, tag, "/show/image/platformList", {"videoId": VIDEO}, ["platformList"])
            show(c, base, tag, "/show/image/platformStatistical", {"videoId": VIDEO},
                 ["tvPlayData", "netPlayData", "playTotal"])

            print("[6] 舆情 5 接口")
            show(c, base, tag, "/show/opinion/opinionData", {"topNum": 5},
                 ["positiveNum", "positiveList", "negativeList", "negativeNum"])
            show(c, base, tag, "/show/opinion/opinionVolumeTrend", {"nearDays": 30},
                 ["volumeTrendList"])
            show(c, base, tag, "/show/opinion/opinionWarnData", {"topNum": 5},
                 ["warnDataCount", "warnDataList"])
            show(c, base, tag, "/show/opinion/originMap", {"topNum": 5},
                 ["totalNum", "OriginRankingList", "provinceDataList"])
            show(c, base, tag, "/show/opinion/proportionMedia", {"topNum": 5}, ["proportion"])

            print("[7] 环形接口 total / name")
            for p in ("/nmch/projectStatistics/getInheritorTypeCircular",
                      "/nmch/projectStatistics/getNmchProjectTypeCircular"):
                for label, params in (("no area", {}), ("成都市", {"area": "成都市"}),
                                      ("甘孜州", {"area": "甘孜州"}),
                                      ("甘孜藏族自治州", {"area": "甘孜藏族自治州"})):
                    try:
                        r = c.get(base + p, params=params, timeout=20)
                        d = r.json().get("data") or {}
                        print(f"  {p.split('/')[-1]} [{label}] total={d.get('total')!r}"
                              f" name={d.get('name')!r} data={lenof(d.get('data'))}"
                              f" projectTypeMap={lenof(d.get('projectTypeMap'))}")
                    except Exception as exc:  # noqa: BLE001
                        print(f"  {p.split('/')[-1]} [{label}] ERR {exc}")

            print("[8] 环形明细 list")
            for p in ("/nmch/projectStatistics/getInheritorTypeCircularInfoList",
                      "/nmch/projectStatistics/getNmchProjectTypeCircularInfoList"):
                for label, params in (("成都市", {"area": "成都市", "pageNum": 1, "pageSize": 5}),
                                      ("no area", {"pageNum": 1, "pageSize": 5})):
                    try:
                        r = c.get(base + p, params=params, timeout=20)
                        d = r.json().get("data") or {}
                        print(f"  {p.split('/')[-1]} [{label}] total={d.get('total')!r}"
                              f" data={lenof(d.get('data'))}")
                    except Exception as exc:  # noqa: BLE001
                        print(f"  {p.split('/')[-1]} [{label}] ERR {exc}")

            print("[9] 中医药基地详情 addrId=1")
            show(c, base, tag, "/show/shop/healthDemonstrationBaseDetail", {"addrId": "1"},
                 ["addr_id", "name", "detail"])

            print("[10] 传习设施/抢救性记录（无参可用）")
            show(c, base, tag, "/show/learningFacilities/getLearningFacilitiesNum", {}, ["all"])
            show(c, base, tag, "/show/learningFacilities/getLearningFacilitiesAreaCountList", {},
                 ["list"])
            show(c, base, tag, "/show/rescue/getRescueNum", {}, ["province_total", "country_total"])
            show(c, base, tag, "/show/rescue/getRecordTypeList", {}, ["list"])
            show(c, base, tag, "/show/rescue/getRecordPeopleAndFundList", {}, ["list"])
            show(c, base, tag, "/show/rescue/getRecordObjectData", {},
                 ["recordNationList", "recordAgeList", "recordGenderList"])
            show(c, base, tag, "/show/rescue/getOutComeList", {}, ["list"])

    return 0


if __name__ == "__main__":
    sys.exit(main())
