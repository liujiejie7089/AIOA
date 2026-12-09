# -*- coding: utf-8 -*-
"""「连接器不可用 → 联网兜底」纪律守卫（2026-12-08）。

截图场景：用户问「四川省有哪些国家级非遗代表性项目？按类别说说」，
旧版因非遗连接器不可用而撤掉 web 三工具 + 注入「不得联网补答」硬提示，
整段拒答。本守卫锁定新版五处接线，防止回退。

2026-12-09 口径刷新（docs/126 §3）：
  · 不再要求写「已使用网络搜索」动作句（docs/125 已判为后台过程泄漏）；
  · 接入受控（denied）是**安全闸门**，不得联网绕过，只如实说明；
  · 搜到无关门户页要标 web_no_data，不能冒充成功兜底；
  · 补齐轮不挂工具，不得再诱导「先调用 web_search」。
新判据仍锁真正的纪律：必须联网、必须给来源、不得编造、不得绕过闸门。

用法：
    python scripts/_verify_web_fallback_on_unavailable.py
    python scripts/_verify_web_fallback_on_unavailable.py --selftest
"""
from __future__ import annotations

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FILES = {
    "nodes": "agent/aios_ai/graph/nodes.py",
    "builder": "agent/aios_ai/prompt/builder.py",
    "filter": "agent/aios_ai/tools/intent_filter.py",
    "heritage": "agent/aios_ai/tools/heritage_query.py",
    "delivery": "agent/aios_ai/graph/delivery.py",
}

MUST = {
    "nodes": (
        "【非遗连接器不可用 · 联网兜底】",
        "必须改用 web_search 检索与当前问题相关的最新公开信息",
        "必要时用 web_fetch 打开权威页面核实",
        "不要写「已使用网络搜索」这类动作句",
        "然后列出主要信息来源（来源名称 + 链接）",
        "web_search 返回的是搜索摘要（标题/片段/链接），不是完整名录文件",
        "公开资料未给出确切统计，无法确认",
        "不得宣称「数据已核实」「全部来自官方发布」",
        "链接必须逐字取自 web_search / web_fetch 的返回结果",
        "摘要里没有完整清单时不要把零散信息凑成完整数字",
        "明确指出「无法确认」",
        'effective["webFallbackHint"] = True',
    ),
    "builder": (
        "必须调用 web_search 检索与问题相关的最新公开信息",
        "基于检索结果给出明确答复，不得直接拒答",
        "不要写「已使用网络搜索」这类动作句",
        "然后列出主要信息来源（来源名称 + 链接）",
        "web_search 返回的是搜索摘要（标题/片段/链接），不是完整名录文件",
        "公开资料未给出确切统计，无法确认",
        "不得宣称「数据已核实」「全部来自官方发布」",
        "链接必须逐字取自 web_search / web_fetch 的返回结果",
        "摘要没有完整清单时不要把零散信息凑成完整数字",
        "明确指出「无法确认」",
        "不得把联网公开资料说成非遗数据库官方数据",
    ),
    "filter": ('hint += "/web-fallback"',),
    "heritage": (
        "非遗连接器接入受控，未执行查询",
        "无法核实的部分明确指出无法确认",
        "公开检索未取得该口径的可引用数据",
    ),
    "delivery": (
        "web_search / web_fetch 的联网结果也算可用工具结果",
        "若上轮已有联网工具结果，基于它作答",
    ),
}

# 旧闸门文案：任何一处回退都能让模型重新整段拒答。
FORBIDDEN = {
    "nodes": ("不得用联网搜索、网页资料、", "只能如实告知用户「非遗数据源未开通」",
              "答复开头说明「已使用网络搜索」"),
    "builder": ("不得调用 web_search 或用联网资料/记忆补答非遗项目",
                "只能如实告知用户，不得调用 web_search",
                "答复开头说明「已使用网络搜索」"),
    "filter": ('hint += "/no-web"', "_tool_name(t) not in _WEB_TOOL_NAMES"),
    "heritage": ("这类失败不能用联网结果替代", "请改用 web_search 检索公开信息"),
    # delivery 的正向判据已锁「若上轮已有联网工具结果」，足以挡住旧诱导；
    # 旧句只作为历史注释保留在源码里，不加粗粒度的字符串负向判据（会误报）。
    "delivery": ("就保持「无法查询 / 数据源未开通」的如实结论并结束",),
}


def check(sources: dict[str, str]) -> tuple[list[str], int]:
    fails: list[str] = []

    def want(ok: bool, label: str) -> None:
        if not ok:
            fails.append(label)

    for key, markers in MUST.items():
        text = sources.get(key, "")
        for marker in markers:
            want(marker in text, f"{FILES[key]} 缺少 {marker!r}")
    for key, markers in FORBIDDEN.items():
        text = sources.get(key, "")
        want(bool(text), f"{FILES[key]} 不可读")
        for marker in markers:
            # 加 bool(text) 让负向自检（空源码）也能报红，避免恒绿。
            want(bool(text) and marker not in text,
                 f"{FILES[key]} 仍含旧闸门 {marker!r}")
    return fails, sum(len(v) for v in MUST.values()) + len(FORBIDDEN) + sum(
        len(v) for v in FORBIDDEN.values())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        fails, required = check({k: "" for k in FILES})
        if len(fails) != required:
            print(f"[FAIL] 负向自检未全红：{len(fails)}/{required}")
            return 1
        print(f"PASS 负向自检：{required} 条判据全部报红（非恒绿）")
        return 0

    sources = {}
    for key, rel in FILES.items():
        path = ROOT / rel
        sources[key] = path.read_text(encoding="utf-8") if path.is_file() else ""

    fails, checked = check(sources)
    for f in fails:
        print("[FAIL]", f)
    if fails:
        print(f"\n结论：FAIL（{len(fails)}/{checked}）")
        return 1
    print(f"PASS 联网兜底纪律守卫：{checked}/{checked} 条判据通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
