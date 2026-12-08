# -*- coding: utf-8 -*-
"""「严谨数据分析助理」口径守卫（2026-12-08）。

锁定 builder.py 中的 _DATA_ANALYSIS_RULE 完整写入 + 真正追加到系统提示，
防止后续「优化词元」时被当成冗余段落裁掉，或只留标题不留规则。

用法：
    python scripts/_verify_data_analysis_caliber.py
    python scripts/_verify_data_analysis_caliber.py --selftest
"""
from __future__ import annotations

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILDER = ROOT / "agent/aios_ai/prompt/builder.py"

MUST = (
    # 定义 + 接线
    "_DATA_ANALYSIS_RULE = (",
    "sys_parts.append(_DATA_ANALYSIS_RULE)",
    # 触发边界（普通问答不套模板）
    "【数据分析纪律 · 严谨口径】",
    "你是一名严谨的数据分析助理",
    "普通问答不套本段结构",
    # 核心原则 1-7
    "先定口径，再给数据",
    "设立数 / 记录数 / 评优数 / 候选数 / 抽样数",
    "不同口径的数字不得直接比较",
    "数据不完整时，明确说「不完整」",
    "基于已获取数据的局部观察",
    "不得写成「分布情况」「区域格局」等全称判断",
    "荣誉名单、评优名单、示范名单不等于全量统计",
    "不得用评优数量推断密度、重心或整体分布",
    "任何占比必须披露分母",
    "百分比必须与分母写在同一句话里",
    "禁止只给「X%」「占比 X%」「合计占 X%」让分母靠标题或上下文推断",
    "另有 Y 条未标注类别未计入",
    "必须给出合并前后的占比",
    "不得在分母未披露的情况下给出百分比",
    "源数据未标注单位 / 时段 / 范围，不宜直接比较或推算",
    "必须指出矛盾并解释可能原因",
    "不得只选对自己结论有利的那一套",
    "区分「记录数」与「主体数」",
    "应说明偏差方向而非给出精确总数",
    # 六段结构
    "六个板块各用独立小标题",
    "不得合并「分布」与「类别 / 结构」",
    "一、口径说明",
    "二、总量",
    "三、分布",
    "评优分布，非总量分布",
    "其余地区 / 类别公开数据未覆盖，无法判断其数量分布",
    "四、类别 / 结构",
    "4.2 已归类记录的占比",
    "五、数据矛盾与局限",
    "六、结论",
    "不足以支撑什么判断",
    # 七条禁止
    "禁止把评优 / 示范 / 候选名单的数量写成总量或分布",
    "禁止在分母未披露时给出百分比",
    "禁止把不同口径的数字放进同一张表充当同一维度而不加标注",
    "禁止用「覆盖广泛」「重心明显」「高度集中」等全称判断",
    "禁止省略「暂无数据」的地区 / 类别而不说明覆盖缺口",
    "禁止用记录数直接冒充主体数而不提示重复登记风险",
    "禁止在单位、时段、范围缺失时直接比较或推算经营 / 规模数据",
)


def check(text: str) -> list[str]:
    return [f"builder.py 缺少 {marker!r}" for marker in MUST if marker not in text]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        fails = check("")
        if len(fails) != len(MUST):
            print(f"[FAIL] 负向自检未全红：{len(fails)}/{len(MUST)}")
            return 1
        print(f"PASS 负向自检：{len(MUST)} 条判据全部报红（非恒绿）")
        return 0

    text = BUILDER.read_text(encoding="utf-8") if BUILDER.is_file() else ""
    fails = check(text)
    for f in fails:
        print("[FAIL]", f)
    if fails:
        print(f"\n结论：FAIL（{len(fails)}/{len(MUST)}）")
        return 1
    print(f"PASS 数据分析纪律守卫：{len(MUST)}/{len(MUST)} 条判据通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
