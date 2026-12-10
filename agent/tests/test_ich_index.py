# -*- coding: utf-8 -*-
"""本地非遗索引：构建、元数据、名称/简历/工坊检索与过滤。"""
from __future__ import annotations

import pytest

from aios_ai.knowledge import ich_index

PROJECTS = [
    {"id": "p1", "name": "蜀锦织造技艺", "level": "country",
     "level_name": "国家级", "areas": ["成都市"]},
    {"id": "p2", "name": "自贡彩灯制作技艺", "level": "province",
     "level_name": "省级", "areas": ["自贡市"]},
    {"id": "p3", "name": "格萨（斯）尔", "level": "un",
     "level_name": "联合国教科文组织", "areas": ["甘孜州"]},
    {"id": "p4", "name": "蜀绣", "level": "country",
     "level_name": "国家级", "areas": ["成都市"]},
    {"id": "p5", "name": "蜀锦织造技艺", "level": "province",
     "level_name": "省级", "areas": ["成都市"]},
    {"id": "p6", "name": "建新手工茶传统制作技艺", "level": "province",
     "level_name": "省级", "areas": ["泸州市"]},
]
INHERITORS = [
    {"id": "i1", "name": "樊德然", "level": "country", "level_name": "国家级",
     "areas": ["成都市"], "resume": "特级糖画师", "unit": "成都市民间工艺"},
    {"id": "i2", "name": "张三", "level": "city", "level_name": "市级",
     "areas": ["泸州市"], "resume": "钱棍第六代传承人", "unit": "万源市"},
]
SHOPS = [
    {"id": "s1", "name": "古蔺县建兴茶叶种植专业合作社",
     "project_name": "建新手工茶传统制作技艺", "platform": "其他",
     "sales": 3.74, "sales_num": 170, "areas": ["四川省"]},
    {"id": "s2", "name": "蜀锦织造工坊", "project_name": "蜀锦织造技艺",
     "platform": "淘宝", "sales": 1.0, "sales_num": 10, "areas": ["成都市"]},
]
PROJECT_INHERITORS = [
    {"project_id": "p1", "inheritor_id": "i1",
     "source": "stat_circular", "confidence": 1.0},
    {"project_id": "p1", "inheritor_id": "i2",
     "source": "resume_mention", "confidence": 0.6},
]
SHOP_PROJECTS = [
    {"shop_id": "s1", "project_id": "p6",
     "source": "shop_table", "confidence": 1.0},
    {"shop_id": "s2", "project_id": "p1",
     "source": "shop_table", "confidence": 1.0},
]


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "ich.sqlite3"
    meta = ich_index.build_index(
        path, projects=PROJECTS, inheritors=INHERITORS, shops=SHOPS,
        project_inheritors=PROJECT_INHERITORS, shop_projects=SHOP_PROJECTS,
        meta={"base_url": "https://example.test/scfy"})
    return path, meta


def test_build_and_meta(db):
    path, meta = db
    assert path.exists()
    assert meta["project_count"] == 6
    assert meta["inheritor_count"] == 2
    assert meta["shop_count"] == 2
    assert meta["project_inheritor_count"] == 2
    assert meta["shop_project_count"] == 2
    assert ich_index.available(path)
    loaded = ich_index.load_meta(path)
    assert loaded["project_count"] == 6
    assert loaded["schema_version"] == ich_index.SCHEMA_VERSION


def test_exact_and_prefix_ranking(db):
    path, _ = db
    rows = ich_index.search(path, "蜀锦", kind="project")
    assert rows[0]["project_base_id"] == "p1"
    assert rows[0]["match"] in ("exact", "prefix", "name")

    rows = ich_index.search(path, "蜀锦织造技艺", kind="project")
    assert rows[0]["project_base_id"] == "p1"
    assert rows[0]["match"] == "exact"


def test_same_name_same_area_prefers_highest_level(db):
    path, _ = db
    rows = ich_index.search(path, "蜀锦织造技艺", kind="project")
    assert len(rows) == 1
    assert rows[0]["project_base_id"] == "p1"

    rows = ich_index.search(path, "蜀锦织造技艺", kind="project", level="province")
    assert [r["project_base_id"] for r in rows] == ["p5"]


def test_short_query_searches_resume(db):
    path, _ = db
    rows = ich_index.search(path, "糖画", kind="inheritor")
    assert [r["id"] for r in rows] == ["i1"]
    assert rows[0]["match"] == "resume"


def test_area_alias_filter(db):
    path, _ = db
    rows = ich_index.search(path, "蜀", kind="project", area="成都")
    assert rows and all("成都市" in r["areas"] for r in rows)

    rows = ich_index.search(path, "张三", kind="inheritor", area="泸州")
    assert rows[0]["id"] == "i2"


def test_level_filter(db):
    path, _ = db
    rows = ich_index.search(path, "蜀", kind="project", level="country")
    assert {r["project_base_id"] for r in rows} == {"p1", "p4"}

    rows = ich_index.search(path, "樊", kind="inheritor", level="country")
    assert rows[0]["id"] == "i1"


def test_project_search_includes_related_inheritors_and_shops(db):
    path, _ = db
    rows = ich_index.search(path, "蜀锦织造技艺", kind="project")
    related = rows[0]["related"]
    assert {r["id"] for r in related["inheritors"]} == {"i1", "i2"}
    # 统计口径关系优先于文本关联
    assert related["inheritors"][0]["id"] == "i1"
    assert related["inheritors"][0]["source"] == "stat_circular"
    assert [r["id"] for r in related["shops"]] == ["s2"]


def test_inheritor_search_includes_related_projects(db):
    path, _ = db
    rows = ich_index.search(path, "樊德然", kind="inheritor")
    assert [r["project_base_id"] for r in rows[0]["related"]["projects"]] == ["p1"]


def test_shop_search_includes_related_project(db):
    path, _ = db
    rows = ich_index.search(path, "手工茶", kind="shop")
    assert rows[0]["related"]["project"]["project_base_id"] == "p6"


def test_shop_search_by_project(db):
    path, _ = db
    rows = ich_index.search(path, "手工茶", kind="shop")
    assert rows[0]["id"] == "s1"
    assert rows[0]["project_name"] == "建新手工茶传统制作技艺"


def test_auto_kind_merges(db):
    path, _ = db
    rows = ich_index.search(path, "蜀锦", kind="auto")
    assert rows[0]["kind"] == "project"
    assert rows[0]["project_base_id"] == "p1"


def test_empty_query_and_missing_index(db, tmp_path):
    path, _ = db
    assert ich_index.search(path, "   ") == []
    assert not ich_index.available(tmp_path / "nope.sqlite3")
    with pytest.raises(FileNotFoundError):
        ich_index.search(tmp_path / "nope.sqlite3", "蜀锦")
