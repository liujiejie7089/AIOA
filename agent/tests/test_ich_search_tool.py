# -*- coding: utf-8 -*-
"""ich_search 工具：本地索引检索、缺少索引时的回退信号。"""
from __future__ import annotations

import asyncio

import pytest

from aios_ai.config import settings
from aios_ai.knowledge import ich_index
from aios_ai.tools import ich_search as tool

PROJECTS = [
    {"id": "p1", "name": "蜀锦织造技艺", "level": "country",
     "level_name": "国家级", "areas": ["成都市"]},
    {"id": "p2", "name": "自贡彩灯制作技艺", "level": "province",
     "level_name": "省级", "areas": ["自贡市"]},
]
INHERITORS = [
    {"id": "i1", "name": "樊德然", "level": "country", "level_name": "国家级",
     "areas": ["成都市"], "resume": "特级糖画师", "unit": "成都市民间工艺"},
]
PROJECT_INHERITORS = [
    {"project_id": "p1", "inheritor_id": "i1",
     "source": "stat_circular", "confidence": 1.0},
]


@pytest.fixture
def index_path(tmp_path, monkeypatch):
    path = tmp_path / "ich.sqlite3"
    ich_index.build_index(path, projects=PROJECTS, inheritors=INHERITORS,
                          project_inheritors=PROJECT_INHERITORS,
                          meta={"base_url": "https://example.test/scfy"})
    monkeypatch.setattr(settings, "ich_index_path", str(path))
    monkeypatch.setattr(settings, "ich_index_enabled", True)
    return path


def test_invoke_local_project_search(index_path):
    out = asyncio.run(tool.invoke({"query": "蜀锦", "kind": "project"}))
    assert out["ok"] is True
    assert out["mode"] == "local"
    assert out["data"]["dataList"][0]["project_base_id"] == "p1"
    assert out["index"]["project_count"] == 2


def test_invoke_includes_related_inheritors(index_path):
    out = asyncio.run(tool.invoke({"query": "蜀锦", "kind": "project"}))
    related = out["data"]["dataList"][0]["related"]
    assert related["inheritors"][0]["id"] == "i1"
    assert related["inheritors"][0]["source"] == "stat_circular"


def test_invoke_inheritor_resume_search(index_path):
    out = asyncio.run(tool.invoke({"query": "糖画", "kind": "inheritor"}))
    assert out["ok"] is True
    assert out["data"]["dataList"][0]["id"] == "i1"


def test_invoke_requires_query(index_path):
    out = asyncio.run(tool.invoke({"query": "  "}))
    assert out["ok"] is False
    assert "query" in out["error"]


def test_available_respects_switch(index_path, monkeypatch):
    assert tool.available() is True
    monkeypatch.setattr(settings, "ich_index_enabled", False)
    assert tool.available() is False


def test_invoke_missing_index_falls_back(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "ich_index_path", str(tmp_path / "nope.sqlite3"))
    monkeypatch.setattr(settings, "ich_index_enabled", True)
    out = asyncio.run(tool.invoke({"query": "蜀锦"}))
    assert out["ok"] is False
    assert out["fallback"] == "hub"
