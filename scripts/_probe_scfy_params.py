# -*- coding: utf-8 -*-
"""第三轮：把要写进契约的参数行为逐个钉死（必填性 / 参数是否被忽略 / 分页是否生效）。

上一轮已确认内容层结论，本轮只补「参数契约」需要的证据：
1. getPagerTravelImageUrl 的 pageNum/pageSize/type 是否生效（现有废弃登记说它没有数据列表，实测有）
2. 影像明细三接口缺 videoId 的失败形态（已见 500，再确认参数名是否就是 videoId）
3. healthDemonstrationBaseDetail 缺 addrId 的形态 + 参数名
4. 环形接口 area 的必填性与简称要求（已确认，再确认 name 字段含义）
5. 传习设施/抢救性记录的 reportPeriod（已见 500，确认是否任何值都炸）
"""

from __future__ import annotations

import sys

import httpx

INNER = "http://192.168.0.205:16060/scfy"
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
}
ECO = "5f199a336e2e44efab9c5541f4138fe9"
VIDEO = "1000002"


def get(c, path, params):
    try:
        r = c.get(INNER + path, params=params, timeout=20)
    except Exception as exc:  # noqa: BLE001
        return f"ERR {exc}"
    if r.status_code != 200:
        return f"HTTP {r.status_code} {r.text[:100]}"
    try:
        b = r.json()
    except Exception:  # noqa: BLE001
        return f"NONJSON {r.text[:100]}"
    return b


def main() -> int:
    with httpx.Client(headers=HEADERS, follow_redirects=False) as c:
        print("=== [1] getPagerTravelImageUrl 分页/类型参数是否生效 ===")
        for params in ({"ecologicalAreaId": ECO},
                       {"ecologicalAreaId": ECO, "pageNum": 1, "pageSize": 50},
                       {"ecologicalAreaId": ECO, "pageNum": 2, "pageSize": 5},
                       {"ecologicalAreaId": ECO, "pageNum": 1, "pageSize": 5, "type": "2"},
                       {"ecologicalAreaId": ECO, "pageNum": 1, "pageSize": 5, "imageType": "2"},
                       {"ecologicalAreaId": ECO, "pageNum": 1, "pageSize": 5, "type": "1"}):
            b = get(c, "/show/ecologicalArea/getPagerTravelImageUrl", params)
            if isinstance(b, dict) and isinstance(b.get("data"), dict):
                p = b["data"].get("pager") or {}
                lst = p.get("list") or []
                first = lst[0] if lst else {}
                print(f"  {params}")
                print(f"    pageNumber={p.get('pageNumber')} pageSize={p.get('pageSize')}"
                      f" totalCount={p.get('totalCount')} listLen={len(lst)}")
                if isinstance(first, dict):
                    print(f"    firstKeys={list(first.keys())}")
                    print(f"    first={ {k: (str(v)[:40]) for k, v in first.items()} }")
            else:
                print(f"  {params} -> {str(b)[:150]}")
        # 缺 ecologicalAreaId
        print("  缺 ecologicalAreaId ->",
              str(get(c, "/show/ecologicalArea/getPagerTravelImageUrl", {}))[:150])

        print("\n=== [2] 影像明细参数名与必填性 ===")
        for path in ("/show/image/inheritorInfo", "/show/image/platformList",
                     "/show/image/platformStatistical"):
            for label, params in (("videoId", {"videoId": VIDEO}),
                                  ("id", {"id": VIDEO}),
                                  ("无", {})):
                b = get(c, path, params)
                if isinstance(b, dict):
                    code = b.get("code")
                    d = b.get("data")
                    tag = "ok" if code in (0, "0", None) and d else "FAIL"
                    print(f"  {path.split('/')[-1]} [{label}] code={code} {tag} data={str(d)[:110]}")
                else:
                    print(f"  {path.split('/')[-1]} [{label}] {str(b)[:110]}")

        print("\n=== [3] healthDemonstrationBaseDetail 参数名与必填性 ===")
        for label, params in (("addrId=1", {"addrId": "1"}), ("addrId=2", {"addrId": "2"}),
                              ("id=1", {"id": "1"}), ("无", {})):
            b = get(c, "/show/shop/healthDemonstrationBaseDetail", params)
            if isinstance(b, dict):
                d = b.get("data")
                print(f"  [{label}] code={b.get('code')} msg={str(b.get('msg'))[:40]} "
                      f"data={str(d)[:130]}")
            else:
                print(f"  [{label}] {str(b)[:130]}")

        print("\n=== [4] 环形接口：area 必填 / name 含义 / 其他市州 ===")
        for path in ("/nmch/projectStatistics/getInheritorTypeCircular",
                     "/nmch/projectStatistics/getInheritorTypeCircularInfoList",
                     "/nmch/projectStatistics/getNmchProjectTypeCircularInfoList"):
            for city in ("成都市", "甘孜州", "阿坝州", "凉山州", "绵阳市", "宜宾市", "四川省"):
                params = {"area": city}
                if "InfoList" in path:
                    params.update({"pageNum": 1, "pageSize": 3})
                b = get(c, path, params)
                if isinstance(b, dict) and isinstance(b.get("data"), dict):
                    d = b["data"]
                    data = d.get("data")
                    n = len(data) if isinstance(data, list) else "-"
                    print(f"  {path.split('/')[-1]} area={city} total={d.get('total')!r} "
                          f"dataLen={n} name={d.get('name')!r}")
                    if isinstance(data, list) and data:
                        print(f"      first={str(data[0])[:160]}")
                else:
                    print(f"  {path.split('/')[-1]} area={city} -> {str(b)[:120]}")

        print("\n=== [5] reportPeriod 是否任何值都 500 ===")
        for path in ("/show/learningFacilities/getLearningFacilitiesNum",
                     "/show/rescue/getRescueNum"):
            for v in ("2023", "2024", "1", "all"):
                b = get(c, path, {"reportPeriod": v})
                print(f"  {path.split('/')[-1]} reportPeriod={v} -> "
                      f"{str(b)[:100] if not isinstance(b, dict) else 'code=' + str(b.get('code'))}")

        print("\n=== [6] 传习设施/抢救性记录无参回包字段（写 summary 用） ===")
        for path in ("/show/learningFacilities/getLearningFacilitiesNum",
                     "/show/learningFacilities/getLearningFacilitiesAreaCountList",
                     "/show/rescue/getRescueNum",
                     "/show/rescue/getRecordTypeList",
                     "/show/rescue/getRecordPeopleAndFundList",
                     "/show/rescue/getRecordObjectData",
                     "/show/rescue/getOutComeList"):
            b = get(c, path, {})
            if isinstance(b, dict) and isinstance(b.get("data"), dict):
                d = b["data"]
                print(f"  {path.split('/')[-1]}: keys={list(d.keys())}")
                for k, v in d.items():
                    if isinstance(v, list) and v:
                        print(f"      {k}[0]={str(v[0])[:170]}")
                    elif not isinstance(v, list):
                        print(f"      {k}={str(v)[:80]}")
            else:
                print(f"  {path.split('/')[-1]} -> {str(b)[:130]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
