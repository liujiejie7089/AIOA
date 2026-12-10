# -*- coding: utf-8 -*-
"""四川非遗本地索引（Phase 1，2026-12-10）。

为什么要有这一层
----------------
上游接口每次名称检索都要翻 3–4 页（项目 0.39s / 传承人 1.64s），并发一高就打上游；
而且列表接口不返回门类/地区，名称只能子串匹配。把 3.5k 条实体同步到本地 SQLite 后：

  · 名称/简历/工坊检索变成一次本地查询（毫秒级）；
  · 地区/级别过滤在本地完成；
  · 不再占用上游配额，也不再受 8s 超时约束。

数据量很小（项目 1411 + 传承人 1644 + 工坊 492），所以这里用 SQLite 表 + LIKE +
Python 排序，不引入 FTS/向量库；等数据量或语义需求上来再升级。

本模块只做「建库 + 查询」，不联网。ETL 见 ``scripts/scfy_build_index.py``。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 2

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "ich_index.sqlite3"

# 上游只认市州正式名；口语简称会静默返回 0 条。
AREA_ALIASES = {
    "成都": "成都市", "自贡": "自贡市", "攀枝花": "攀枝花市", "泸州": "泸州市",
    "德阳": "德阳市", "绵阳": "绵阳市", "广元": "广元市", "遂宁": "遂宁市",
    "内江": "内江市", "乐山": "乐山市", "南充": "南充市", "眉山": "眉山市",
    "宜宾": "宜宾市", "广安": "广安市", "达州": "达州市", "雅安": "雅安市",
    "巴中": "巴中市", "资阳": "资阳市",
    "甘孜": "甘孜州", "阿坝": "阿坝州", "凉山": "凉山州",
    "四川": "四川省",
    "甘孜藏族自治州": "甘孜州", "阿坝藏族羌族自治州": "阿坝州",
    "凉山彝族自治州": "凉山州",
}

LEVEL_LABELS = {
    "un": ("联合国", "教科文"),
    "country": ("国家级", "国家"),
    "province": ("省级", "省"),
    "city": ("市级", "市（州）级", "市"),
    "county": ("区县级", "县级"),
}
LEVEL_RANK = {"un": 5, "country": 4, "province": 3, "city": 2, "county": 1}


def resolve_path(path: str | Path | None = None) -> Path:
    raw = path or os.environ.get("AIOS_ICH_INDEX") or str(DEFAULT_PATH)
    return Path(raw).expanduser()


def available(path: str | Path | None = None) -> bool:
    """索引文件存在、可读、schema 版本匹配。"""
    target = resolve_path(path)
    if not target.is_file():
        return False
    try:
        con = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
        try:
            row = con.execute(
                "SELECT value FROM meta WHERE key='schema_version'").fetchone()
        finally:
            con.close()
        return bool(row and int(row[0]) == SCHEMA_VERSION)
    except Exception:
        return False


def _norm(value: Any) -> str:
    return re.sub(r"\s+", "", str(value if value is not None else "")).lower()


def normalize_area(value: Any) -> str:
    raw = str(value or "").strip()
    return AREA_ALIASES.get(raw, raw)


def _normalize_areas(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw = re.split(r"[,，;；|]", value)
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = [value]
    return sorted({str(x).strip() for x in raw if str(x).strip()})


def _areas_blob(areas: Iterable[str]) -> str:
    return "|" + "|".join(sorted(set(areas))) + "|"


def _parse_areas(blob: Any) -> list[str]:
    return [x for x in str(blob or "").split("|") if x]


def _area_label(areas: list[str]) -> str:
    if not areas:
        return ""
    if len(areas) == 1:
        return areas[0]
    return "、".join(areas)


def _area_match(areas: list[str], area: str) -> bool:
    area = normalize_area(area)
    if not area or area == "四川省":
        return True
    return area in areas


def _level_match(level: Any, level_name: Any, target: str) -> bool:
    if not target:
        return True
    text = _norm(f"{level or ''} {level_name or ''}")
    if _norm(target) == _norm(level):
        return True
    return any(_norm(label) in text for label in LEVEL_LABELS.get(target, ()))


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _dedupe(rows: Iterable[dict], id_keys: tuple[str, ...]) -> list[dict]:
    out: dict[str, dict] = {}
    for row in rows:
        rid = next((row.get(k) for k in id_keys if row.get(k)), None)
        if rid in (None, ""):
            continue
        rid = str(rid)
        areas = _normalize_areas(row.get("areas") or row.get("area"))
        if rid in out:
            out[rid]["areas"] = sorted(set(out[rid]["areas"]) | set(areas))
        else:
            item = dict(row)
            item["id"] = rid
            item["areas"] = areas
            out[rid] = item
    return list(out.values())


_DDL = """
CREATE TABLE projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    level TEXT,
    level_name TEXT,
    areas TEXT NOT NULL
);
CREATE TABLE inheritors (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    level TEXT,
    level_name TEXT,
    areas TEXT NOT NULL,
    resume TEXT,
    unit TEXT
);
CREATE TABLE shops (
    id TEXT PRIMARY KEY,
    name TEXT,
    project_name TEXT,
    platform TEXT,
    sales REAL,
    sales_num INTEGER,
    areas TEXT NOT NULL
);
CREATE TABLE aliases (
    alias TEXT,
    kind TEXT,
    target_id TEXT,
    weight REAL DEFAULT 1.0
);
CREATE TABLE project_inheritor (
    project_id TEXT NOT NULL,
    inheritor_id TEXT NOT NULL,
    source TEXT NOT NULL,
    confidence REAL NOT NULL,
    PRIMARY KEY (project_id, inheritor_id, source)
);
CREATE TABLE shop_project (
    shop_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    source TEXT NOT NULL,
    confidence REAL NOT NULL,
    PRIMARY KEY (shop_id, project_id, source)
);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX idx_projects_name ON projects(name);
CREATE INDEX idx_inheritors_name ON inheritors(name);
CREATE INDEX idx_shops_name ON shops(name);
"""


def build_index(
    db_path: str | Path,
    *,
    projects: Iterable[dict] = (),
    inheritors: Iterable[dict] = (),
    shops: Iterable[dict] = (),
    aliases: Iterable[dict] = (),
    project_inheritors: Iterable[dict] = (),
    shop_projects: Iterable[dict] = (),
    meta: dict | None = None,
) -> dict:
    """重建索引（原子替换）。返回写入的 meta（含条数）。"""
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    if tmp.exists():
        tmp.unlink()

    project_rows = _dedupe(projects, ("id", "project_base_id"))
    inheritor_rows = _dedupe(inheritors, ("id", "inheritor_base_id"))
    shop_rows = _dedupe(shops, ("id",))

    con = sqlite3.connect(tmp)
    try:
        con.executescript(_DDL)
        con.executemany(
            "INSERT INTO projects(id,name,level,level_name,areas) VALUES (?,?,?,?,?)",
            [(r["id"], r.get("name") or "", r.get("level") or "",
              r.get("level_name") or "", _areas_blob(r["areas"]))
             for r in project_rows])
        con.executemany(
            "INSERT INTO inheritors(id,name,level,level_name,areas,resume,unit) "
            "VALUES (?,?,?,?,?,?,?)",
            [(r["id"], r.get("name") or "", r.get("level") or "",
              r.get("level_name") or "", _areas_blob(r["areas"]),
              r.get("resume") or "", r.get("unit") or "")
             for r in inheritor_rows])
        con.executemany(
            "INSERT INTO shops(id,name,project_name,platform,sales,sales_num,areas) "
            "VALUES (?,?,?,?,?,?,?)",
            [(r["id"], r.get("name") or r.get("subject_name") or "",
              r.get("project_name") or "", r.get("platform") or "",
              r.get("sales"), r.get("sales_num"),
              _areas_blob(r["areas"] or ["四川省"]))
             for r in shop_rows])
        con.executemany(
            "INSERT INTO aliases(alias,kind,target_id,weight) VALUES (?,?,?,?)",
            [(str(a.get("alias") or "").strip(), a.get("kind") or "",
              str(a.get("target_id") or ""), float(a.get("weight") or 1.0))
             for a in aliases if str(a.get("alias") or "").strip()])

        pi_rows: dict[tuple[str, str, str], tuple] = {}
        for r in project_inheritors:
            pid = str(r.get("project_id") or "")
            iid = str(r.get("inheritor_id") or "")
            source = str(r.get("source") or "unknown")
            if pid and iid:
                pi_rows[(pid, iid, source)] = (
                    pid, iid, source, float(r.get("confidence") or 1.0))
        con.executemany(
            "INSERT OR REPLACE INTO project_inheritor"
            "(project_id,inheritor_id,source,confidence) VALUES (?,?,?,?)",
            list(pi_rows.values()))

        sp_rows: dict[tuple[str, str, str], tuple] = {}
        for r in shop_projects:
            sid = str(r.get("shop_id") or "")
            pid = str(r.get("project_id") or "")
            source = str(r.get("source") or "unknown")
            if sid and pid:
                sp_rows[(sid, pid, source)] = (
                    sid, pid, source, float(r.get("confidence") or 1.0))
        con.executemany(
            "INSERT OR REPLACE INTO shop_project"
            "(shop_id,project_id,source,confidence) VALUES (?,?,?,?)",
            list(sp_rows.values()))

        merged = {
            "schema_version": SCHEMA_VERSION,
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "project_count": len(project_rows),
            "inheritor_count": len(inheritor_rows),
            "shop_count": len(shop_rows),
            "project_inheritor_count": len(pi_rows),
            "shop_project_count": len(sp_rows),
        }
        merged.update(meta or {})
        con.executemany(
            "INSERT INTO meta(key,value) VALUES (?,?)",
            [(str(k), str(v)) for k, v in merged.items()])
        con.commit()
    finally:
        con.close()

    os.replace(tmp, target)
    return {str(k): v for k, v in merged.items()}


def load_meta(path: str | Path | None = None) -> dict:
    target = resolve_path(path)
    if not target.is_file():
        return {}
    con = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT key,value FROM meta").fetchall()
    finally:
        con.close()
    out: dict[str, Any] = {}
    for key, value in rows:
        if key in ("schema_version", "project_count", "inheritor_count", "shop_count",
                   "project_inheritor_count", "shop_project_count"):
            try:
                out[key] = int(value)
            except (TypeError, ValueError):
                out[key] = value
        else:
            out[key] = value
    return out


def _row_to_result(kind: str, row: sqlite3.Row, *, score: int, match: str) -> dict:
    areas = _parse_areas(row["areas"])
    base = {"kind": kind, "id": row["id"], "areas": areas,
            "area": _area_label(areas), "score": score, "match": match}
    if kind == "project":
        base.update({
            "project_base_id": row["id"],
            "project_name": row["name"],
            "project_level": row["level"],
            "level_name": row["level_name"],
        })
    elif kind == "inheritor":
        base.update({
            "name": row["name"],
            "inheritor_level": row["level"],
            "level_name": row["level_name"],
            "resume": row["resume"],
            "unit": row["unit"],
        })
    elif kind == "shop":
        base.update({
            "subject_name": row["name"],
            "project_name": row["project_name"],
            "platform_name": row["platform"],
            "sales": row["sales"],
            "sales_num": row["sales_num"],
        })
    return base


def _score_row(kind: str, row: sqlite3.Row, q: str) -> tuple[int, str] | None:
    name = _norm(row["name"])
    if name == q:
        return 100, "exact"
    if name.startswith(q):
        return 80, "prefix"
    if q in name:
        return 60, "name"
    if kind == "inheritor":
        if q in _norm(row["resume"]):
            return 40, "resume"
        if q in _norm(row["unit"]):
            return 30, "unit"
    if kind == "shop":
        if q in _norm(row["project_name"]):
            return 45, "project"
        if q in _norm(row["platform"]):
            return 20, "platform"
    return None


def _search_kind(con: sqlite3.Connection, kind: str, q: str, like: str,
                 area: str, level: str) -> list[dict]:
    if kind == "project":
        sql = ("SELECT * FROM projects WHERE name LIKE ? ESCAPE '\\' LIMIT 1000")
        params: tuple = (like,)
    elif kind == "inheritor":
        sql = ("SELECT * FROM inheritors WHERE name LIKE ? ESCAPE '\\' "
               "OR resume LIKE ? ESCAPE '\\' OR unit LIKE ? ESCAPE '\\' LIMIT 1000")
        params = (like, like, like)
    elif kind == "shop":
        sql = ("SELECT * FROM shops WHERE name LIKE ? ESCAPE '\\' "
               "OR project_name LIKE ? ESCAPE '\\' "
               "OR platform LIKE ? ESCAPE '\\' LIMIT 1000")
        params = (like, like, like)
    else:
        raise ValueError(f"kind 不支持：{kind}")

    out: list[dict] = []
    for row in con.execute(sql, params):
        areas = _parse_areas(row["areas"])
        if not _area_match(areas, area):
            continue
        # 工坊表没有级别维度；只在项目/传承人上做级别过滤。
        if kind != "shop" and not _level_match(row["level"], row["level_name"], level):
            continue
        scored = _score_row(kind, row, q)
        if scored is None:
            continue
        out.append(_row_to_result(kind, row, score=scored[0], match=scored[1]))
    return out


def _alias_results(con: sqlite3.Connection, q: str, kinds: list[str]) -> list[dict]:
    rows = con.execute(
        "SELECT alias,kind,target_id,weight FROM aliases WHERE alias=?", (q,)).fetchall()
    out: list[dict] = []
    for alias in rows:
        kind = alias["kind"]
        if kind not in kinds:
            continue
        table = {"project": "projects", "inheritor": "inheritors",
                 "shop": "shops"}[kind]
        row = con.execute(f"SELECT * FROM {table} WHERE id=?", (alias["target_id"],)).fetchone()
        if row is not None:
            score = int(90 * (float(alias["weight"] or 1.0)))
            out.append(_row_to_result(kind, row, score=score, match="alias"))
    return out


def _related_inheritors(con: sqlite3.Connection, project_id: str,
                        limit: int = 5) -> list[dict]:
    rows = con.execute(
        "SELECT i.id,i.name,i.level_name,i.areas,pi.source,pi.confidence "
        "FROM project_inheritor pi JOIN inheritors i ON i.id=pi.inheritor_id "
        "WHERE pi.project_id=? ORDER BY pi.confidence DESC, i.name",
        (project_id,)).fetchall()
    out: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        out.append({
            "kind": "inheritor", "id": row["id"], "name": row["name"],
            "level_name": row["level_name"], "areas": _parse_areas(row["areas"]),
            "source": row["source"], "confidence": row["confidence"],
        })
        if len(out) >= limit:
            break
    return out


def _related_shops(con: sqlite3.Connection, project_id: str,
                   limit: int = 5) -> list[dict]:
    rows = con.execute(
        "SELECT s.id,s.name,s.project_name,s.platform,sp.source,sp.confidence "
        "FROM shop_project sp JOIN shops s ON s.id=sp.shop_id "
        "WHERE sp.project_id=? ORDER BY sp.confidence DESC, s.name",
        (project_id,)).fetchall()
    out: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        out.append({
            "kind": "shop", "id": row["id"], "subject_name": row["name"],
            "project_name": row["project_name"], "platform_name": row["platform"],
            "source": row["source"], "confidence": row["confidence"],
        })
        if len(out) >= limit:
            break
    return out


def _related_projects(con: sqlite3.Connection, inheritor_id: str,
                      limit: int = 5) -> list[dict]:
    rows = con.execute(
        "SELECT p.id,p.name,p.level_name,p.areas,pi.source,pi.confidence "
        "FROM project_inheritor pi JOIN projects p ON p.id=pi.project_id "
        "WHERE pi.inheritor_id=? ORDER BY pi.confidence DESC, p.name",
        (inheritor_id,)).fetchall()
    out: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        out.append({
            "kind": "project", "id": row["id"], "project_base_id": row["id"],
            "project_name": row["name"], "level_name": row["level_name"],
            "areas": _parse_areas(row["areas"]),
            "source": row["source"], "confidence": row["confidence"],
        })
        if len(out) >= limit:
            break
    return out


def _shop_project(con: sqlite3.Connection, shop_id: str) -> dict | None:
    row = con.execute(
        "SELECT p.id,p.name,p.level_name,p.areas,sp.source,sp.confidence "
        "FROM shop_project sp JOIN projects p ON p.id=sp.project_id "
        "WHERE sp.shop_id=? ORDER BY sp.confidence DESC LIMIT 1",
        (shop_id,)).fetchone()
    if row is None:
        return None
    return {
        "kind": "project", "id": row["id"], "project_base_id": row["id"],
        "project_name": row["name"], "level_name": row["level_name"],
        "areas": _parse_areas(row["areas"]),
        "source": row["source"], "confidence": row["confidence"],
    }


def _attach_related(con: sqlite3.Connection, row: dict) -> None:
    kind, rid = row.get("kind"), row.get("id")
    if not kind or not rid:
        return
    if kind == "project":
        related: dict = {}
        inheritors = _related_inheritors(con, rid)
        shops = _related_shops(con, rid)
        if inheritors:
            related["inheritors"] = inheritors
        if shops:
            related["shops"] = shops
        if related:
            row["related"] = related
    elif kind == "inheritor":
        projects = _related_projects(con, rid)
        if projects:
            row["related"] = {"projects": projects}
    elif kind == "shop":
        project = _shop_project(con, rid)
        if project:
            row["related"] = {"project": project}


def search(
    path: str | Path | None,
    query: str,
    *,
    kind: str = "auto",
    area: str = "",
    level: str = "",
    limit: int = 20,
) -> list[dict]:
    """本地搜索。``kind`` ∈ auto/project/inheritor/shop。"""
    target = resolve_path(path)
    if not target.is_file():
        raise FileNotFoundError(f"本地非遗索引不存在：{target}")
    q_raw = str(query or "").strip()
    if not q_raw:
        return []
    limit = max(1, min(int(limit or 20), 200))
    kinds = (["project", "inheritor", "shop"] if kind == "auto"
             else [kind])
    for k in kinds:
        if k not in ("project", "inheritor", "shop"):
            raise ValueError(f"kind 不支持：{kind}")

    q = _norm(q_raw)
    like = f"%{_escape_like(q_raw)}%"
    con = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows: list[dict] = []
        for k in kinds:
            rows.extend(_search_kind(con, k, q, like, area, level))
        rows.extend(_alias_results(con, q_raw, kinds))

        deduped: dict[tuple[str, str], dict] = {}
        for row in rows:
            key = (row["kind"], row["id"])
            if key not in deduped or row["score"] > deduped[key]["score"]:
                deduped[key] = row

        ordered = sorted(
            deduped.values(),
            key=lambda r: (-r["score"], -LEVEL_RANK.get(_level_key(r), 0),
                           r.get("name") or r.get("project_name") or ""),
        )
        # 同名 + 同地区通常是同一实体的多个级别记录（联合国/国家/省）；
        # 未指定 level 时只保留排序最靠前（级别最高）的一条，避免回答里重复列 3 遍。
        unique: list[dict] = []
        seen: set[tuple] = set()
        for row in ordered:
            key = (row["kind"],
                   _norm(row.get("project_name") or row.get("name")),
                   tuple(sorted(row.get("areas") or [])))
            if key in seen:
                continue
            seen.add(key)
            unique.append(row)
        # Phase 2：给命中结果附上本地关系（项目↔传承人、工坊↔项目）。
        for row in unique:
            _attach_related(con, row)
        return unique[:limit]
    finally:
        con.close()


def _level_key(row: dict) -> str:
    return str(row.get("project_level") or row.get("inheritor_level") or "")
