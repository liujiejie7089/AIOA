# -*- coding: utf-8 -*-
"""scfy 工具目录（只读）。

事实源是 Java 侧 `cn.aios.integration.scfy.contract.ScfyCatalog`，由
`ScfyMcpCatalogExportTest -Dscfy.mcp.export=true` 导出成本目录的 catalog.json。
本文件只读它、不重述任何接口事实 —— 接口参数名/必填性/枚举在 scfy 里错一个就会
「静默返回空集」，绝不手抄第二份。

base-url 由环境变量 AIOS_SCFY_BASE_URL 注入，默认直连官网域名
https://szbhpt.tsichuan.com/scfy（免登录 /show/*）。本机测试服务
http://127.0.0.1:16060/scfy 仅排障时显式覆盖，不给默认值。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

SERVER_CODE = "scfy"
SERVER_NAME = "四川非遗（scfy）"

_CATALOG_PATH = Path(__file__).with_name("catalog.json")


def _load() -> list[dict]:
    if not _CATALOG_PATH.is_file():
        raise RuntimeError(
            f"scfy 工具目录缺失：{_CATALOG_PATH}。"
            "请在 server/ 下运行 mvn -pl aios-integration-scfy test "
            "-Dtest=ScfyMcpCatalogExportTest -Dscfy.mcp.export=true 生成"
        )
    data = json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
    tools = data["tools"]
    # Java 导出器用 id/summary/inputSchema；registry.probe 与通用代理按
    # name/description/input_schema/read_only 读取（与 wecom_cli/specs 同口径）。
    # 这里补别名，两处消费同一份数据，不改导出器也不改 probe。
    for t in tools:
        t.setdefault("name", t["id"])
        t.setdefault("description", t["summary"])
        t.setdefault("input_schema", t["inputSchema"])
        t.setdefault("read_only", True)
    return tools


# hub 原生编排工具（2026-12-10）：不来自 Java 契约，也不重述任何上游接口事实。
# 它们只在 hub 内部复用上面的分页接口，解决「名称检索只扫第一页 100 条」的漏检。
# 注意：catalog.json 仍是 Java 导出的 84 条；META_TOOLS 追加在内存目录里，
# 因此 tool_count()/manifest/tools-list 是 86，而 Java 侧的契约测试不受影响。
META_TOOLS: list[dict] = [
    {
        "id": "project_search",
        "kind": "meta",
        "group": "项目",
        "summary": ("按名称/地区/级别/门类在服务端翻页搜索非遗项目"
                    "（覆盖全量，不只看第一页）"),
        "note": ("服务端最多扫描 SCFY_SEARCH_MAX_PAGES 页；返回 "
                 "scannedCount/totalCount/pages/truncated。名称是子串匹配，"
                 "不做同义词或语义检索。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string",
                            "description": "项目名称或编号关键词，如 蜀锦、2-GJ-92"},
                "area": {"type": "string",
                         "description": "市州正式名或简称，如 成都市 / 泸州；不传为全省"},
                "level": {"type": "string",
                          "enum": ["un", "country", "province", "city", "county"],
                          "description": "级别；按 level_name 本地过滤（上游 level 参数不可靠）"},
                "category": {"type": "string",
                             "description": "门类，如 传统技艺；仅对返回行含门类字段时生效"},
                "limit": {"type": "integer",
                          "description": "最多返回条数，默认 20，上限 50"},
            },
            "required": ["keyword"],
        },
    },
    {
        "id": "inheritor_search",
        "kind": "meta",
        "group": "传承人",
        "summary": ("按姓名/地区/级别在服务端翻页搜索代表性传承人"
                    "（覆盖全量，不只看第一页）"),
        "note": ("服务端最多扫描 SCFY_SEARCH_MAX_PAGES 页；返回 "
                 "scannedCount/totalCount/pages/truncated。姓名是子串匹配，"
                 "不做同义词或语义检索。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string",
                            "description": "传承人姓名关键词，如 樊德然"},
                "area": {"type": "string",
                         "description": "市州正式名或简称，如 成都市 / 泸州；不传为全省"},
                "level": {"type": "string",
                          "enum": ["un", "country", "province", "city", "county"],
                          "description": "级别；按 level_name 本地过滤（上游 level 参数不可靠）"},
                "limit": {"type": "integer",
                          "description": "最多返回条数，默认 20，上限 50"},
            },
            "required": ["keyword"],
        },
    },
]
for _meta in META_TOOLS:
    _meta.setdefault("name", _meta["id"])
    _meta.setdefault("description", _meta["summary"])
    _meta.setdefault("input_schema", _meta["inputSchema"])
    _meta.setdefault("read_only", True)

TOOLS: list[dict] = _load() + META_TOOLS

# name -> 工具定义，供 server 动态注册时查 schema / 必填 / 路径
BY_NAME: dict[str, dict] = {t["id"]: t for t in TOOLS}


def base_url() -> str:
    return os.environ.get("AIOS_SCFY_BASE_URL", "https://szbhpt.tsichuan.com/scfy").rstrip("/")


def tool_count() -> int:
    return len(TOOLS)
