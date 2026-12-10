# -*- coding: utf-8 -*-
"""构建四川非遗本地索引（Phase 1）。

数据源：CLI 的 scfy_client（已入库到 tools/scfy_cli/client.py）。
输出：agent/data/ich_index.sqlite3，供 agent 的 ich_search 工具毫秒级检索。

用法（仓库根目录）：
    # 全量（21 个市州，约 1–2 分钟）
    ./agent/.venv/Scripts/python.exe scripts/scfy_build_index.py

    # 快速验证（只抓几个市州）
    ./agent/.venv/Scripts/python.exe scripts/scfy_build_index.py \
        --cities 成都市,自贡市,泸州市,甘孜州

    # 自定义输出
    ./agent/.venv/Scripts/python.exe scripts/scfy_build_index.py \
        --out agent/data/ich_index.sqlite3
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "tools"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from aios_ai.knowledge import ich_index  # noqa: E402
from scfy_cli.client import ScfyClient, ScfyError  # noqa: E402

SICHUAN_CITIES = [
    "成都市", "自贡市", "攀枝花市", "泸州市", "德阳市", "绵阳市", "广元市",
    "遂宁市", "内江市", "乐山市", "南充市", "眉山市", "宜宾市", "广安市",
    "达州市", "雅安市", "巴中市", "资阳市", "甘孜州", "阿坝州", "凉山州",
]


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="构建四川非遗本地索引")
    p.add_argument("--out", default=str(ROOT / "agent" / "data" / "ich_index.sqlite3"),
                   help="输出 SQLite 路径")
    p.add_argument("--cities", default=",".join(SICHUAN_CITIES),
                   help="市州列表，逗号分隔；默认四川 21 个市州")
    p.add_argument("--page-size", type=int, default=500)
    p.add_argument("--max-pages", type=int, default=None)
    p.add_argument("--skip-shops", action="store_true", help="跳过工坊")
    p.add_argument("--skip-relations", action="store_true", help="跳过关系构建")
    p.add_argument("--max-resume-links", type=int, default=5,
                   help="每个传承人最多关联项目数（简历文本匹配）")
    p.add_argument("--aliases", default="", help="别名 JSON 文件（可选）")
    p.add_argument("--base-url", default=None)
    p.add_argument("--timeout", type=float, default=20.0)
    return p.parse_args()


def _load_aliases(path: str) -> list[dict]:
    if not path:
        return []
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return data if isinstance(data, list) else []


def _add_project(store: dict[str, dict], row: dict, area: str) -> bool:
    pid = row.get("project_base_id")
    if not pid:
        return False
    item = store.setdefault(str(pid), {
        "id": str(pid),
        "name": row.get("project_name") or "",
        "level": row.get("project_level") or "",
        "level_name": row.get("level_name") or "",
        "areas": [],
    })
    item["areas"].append(area)
    return True


def _norm(value) -> str:
    return re.sub(r"\s+", "", str(value or "")).lower()


def _canonical(items, name_key: str = "name") -> dict[str, str]:
    """名称 → 最高级别实体 id（同名多级别时只保留一个，用于工坊关联）。"""
    out: dict[str, tuple[str, int]] = {}
    for item in items:
        name = _norm(item.get(name_key))
        if not name:
            continue
        score = ich_index.LEVEL_RANK.get(str(item.get("level") or ""), 0)
        if name not in out or score > out[name][1]:
            out[name] = (item["id"], score)
    return {name: value[0] for name, value in out.items()}


def _variants(items, name_key: str = "name") -> dict[str, list[str]]:
    """名称 → 所有级别变体 id（关系要挂到每个变体，按级别过滤时 related 才不会丢）。"""
    out: dict[str, list[str]] = {}
    for item in items:
        name = _norm(item.get(name_key))
        if name:
            out.setdefault(name, []).append(item["id"])
    return out


def _circular_rows(client, area: str) -> list[dict]:
    try:
        data = client.get("/nmch/projectStatistics/getInheritorTypeCircular",
                          area=area)
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] 统计口径关系 {area} 失败：{exc}")
        return []
    rows = data.get("data") if isinstance(data, dict) else data
    return rows if isinstance(rows, list) else []


def _build_relations(client, cities: list[str], projects: dict[str, dict],
                     inheritors: dict[str, dict], shops: list[dict],
                     max_resume_links: int) -> tuple[list[dict], list[dict]]:
    """构建项目↔传承人、工坊↔项目关系。

    来源与置信度：
      · stat_circular：统计口径接口自带「关联项目」，1.0；
      · resume_mention：传承人简历里出现完整项目名，0.6（文本关联，需标注）；
      · shop_table：工坊的 project_name 与项目名精确匹配，1.0。
    """
    pmap = _canonical(projects.values(), "name")
    pvariants = _variants(projects.values(), "name")
    ivariants = _variants(inheritors.values(), "name")

    rel: dict[tuple[str, str, str], dict] = {}
    for area in cities + ["四川省"]:
        for row in _circular_rows(client, area):
            pname = _norm(row.get("project_name"))
            iname = _norm(row.get("name"))
            for pid in pvariants.get(pname, []):
                for iid in ivariants.get(iname, []):
                    rel[(pid, iid, "stat_circular")] = {
                        "project_id": pid, "inheritor_id": iid,
                        "source": "stat_circular", "confidence": 1.0}

    # 简历文本关联：只取 >=3 字的完整项目名，按长度倒序，每个传承人最多 N 个。
    names = sorted(
        ((name, pids) for name, pids in pvariants.items() if len(name) >= 3),
        key=lambda x: -len(x[0]))
    for iid, item in inheritors.items():
        resume = _norm(item.get("resume"))
        if not resume:
            continue
        hits = 0
        for name, pids in names:
            if name in resume:
                for pid in pids:
                    rel[(pid, iid, "resume_mention")] = {
                        "project_id": pid, "inheritor_id": iid,
                        "source": "resume_mention", "confidence": 0.6}
                hits += 1
                if hits >= max_resume_links:
                    break

    shop_projects: dict[tuple[str, str, str], dict] = {}
    for shop in shops:
        pid = pmap.get(_norm(shop.get("project_name")))
        if pid:
            shop_projects[(shop["id"], pid, "shop_table")] = {
                "shop_id": shop["id"], "project_id": pid,
                "source": "shop_table", "confidence": 1.0}
    return list(rel.values()), list(shop_projects.values())


def _add_inheritor(store: dict[str, dict], row: dict, area: str) -> bool:
    iid = row.get("id")
    if not iid:
        return False
    item = store.setdefault(str(iid), {
        "id": str(iid),
        "name": row.get("name") or "",
        "level": row.get("inheritor_level") or "",
        "level_name": row.get("level_name") or "",
        "areas": [],
        "resume": row.get("resume") or "",
        "unit": row.get("unit") or "",
    })
    item["areas"].append(area)
    return True


def main() -> int:
    args = _parse_args()
    cities = [c.strip() for c in args.cities.split(",") if c.strip()]
    if not cities:
        print("ERROR: --cities 为空")
        return 2

    client = ScfyClient(base_url=args.base_url, timeout=args.timeout)
    projects: dict[str, dict] = {}
    inheritors: dict[str, dict] = {}
    started = time.perf_counter()

    try:
        for city in cities:
            before_p, before_i = len(projects), len(inheritors)
            for row in client.iter_project_list(city, args.page_size, args.max_pages):
                _add_project(projects, row, city)
            for row in client.iter_inheritor_list(city, args.page_size, args.max_pages):
                _add_inheritor(inheritors, row, city)
            print(f"[{city}] +项目 {len(projects) - before_p} / "
                  f"+传承人 {len(inheritors) - before_i} "
                  f"(累计 {len(projects)} / {len(inheritors)})")

        # 省级补漏：部分项目/传承人不在任何市州列表里（省级保护单位等）。
        # 再扫一遍全省，按 id 合并、areas 追加“四川省”，保证总数对齐 1411/1644。
        before_p, before_i = len(projects), len(inheritors)
        for row in client.iter_project_list("四川省", args.page_size, args.max_pages):
            _add_project(projects, row, "四川省")
        for row in client.iter_inheritor_list("四川省", args.page_size, args.max_pages):
            _add_inheritor(inheritors, row, "四川省")
        print(f"[四川省] +项目 {len(projects) - before_p} / "
              f"+传承人 {len(inheritors) - before_i} "
              f"(累计 {len(projects)} / {len(inheritors)})")
    except ScfyError as exc:
        print(f"ERROR 上游返回：{exc}")
        return 1
    except KeyboardInterrupt:
        print("已中断")
        return 130

    shops: list[dict] = []
    if not args.skip_shops:
        try:
            data = client.shop_list()
            rows = data.get("list") or data.get("dataList") or []
            for row in rows:
                sid = row.get("id")
                if sid is None:
                    continue
                shops.append({
                    "id": str(sid),
                    "name": row.get("subject_name") or "",
                    "project_name": row.get("project_name") or "",
                    "platform": row.get("platform_name") or "",
                    "sales": row.get("sales"),
                    "sales_num": row.get("sales_num"),
                    "areas": ["四川省"],
                })
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] 工坊抓取失败（索引继续）：{exc}")

    project_inheritors: list[dict] = []
    shop_projects: list[dict] = []
    if not args.skip_relations:
        print("构建关系（统计口径 + 简历文本 + 工坊项目）...")
        project_inheritors, shop_projects = _build_relations(
            client, cities, projects, inheritors, shops, args.max_resume_links)
        print(f"关系：project_inheritor={len(project_inheritors)} "
              f"shop_project={len(shop_projects)}")

    meta = ich_index.build_index(
        args.out,
        projects=projects.values(),
        inheritors=inheritors.values(),
        shops=shops,
        aliases=_load_aliases(args.aliases),
        project_inheritors=project_inheritors,
        shop_projects=shop_projects,
        meta={"base_url": client.base_url, "cities": ",".join(cities)},
    )
    elapsed = time.perf_counter() - started
    print("\nDONE", json.dumps({**meta, "elapsedSec": round(elapsed, 2)},
                                ensure_ascii=False))
    print(f"索引文件：{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
