# -*- coding: utf-8 -*-
"""2026-12-06：验证 scfy 族过滤在目录扩到 84 后不会把新接口静默丢掉。

真机回归用例（必须全部通过）：
  Q1 「抢救性记录做了多少？民族和年龄结构？」 → 必须放行 rescue_*（历史 bug：被 inheritor 族吸走）
  Q2 「传习设施总共多少？哪个市州最多？」      → 必须放行 learning_facilities_*
  Q3 「成都统计口径下有哪些名录项目？」        → 必须放行 nmch_project_type_circular* 与 inheritor_type_circular*
  Q4 「成都有哪些传承人？」                    → 不得放行 rescue/facility/stats（防误伤：收窄仍要生效）
  Q5 「四川省有哪些文化生态保护区？」          → eco 族正常
  Q6 「四川非遗工坊的分布和类别情况怎么样？」  → shop 工坊族正常（2026-12-07 新增）
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path("D:/aios/agent").resolve()))

from aios_ai.tools.intent_filter import (  # noqa: E402
    _scfy_tool_families,
    _tool_in_families,
    filter_mcp_tools_by_intent,
)

# 用真实目录的短名（从 catalog.json 读，避免手抄漂移）
import json  # noqa: E402

CATALOG = json.loads(Path("D:/aios/mcp-hub/mcp_hub/scfy/catalog.json")
                     .read_text(encoding="utf-8"))
SHORT = [t["id"] for t in CATALOG["tools"]]


def tools_for(text: str) -> list[str]:
    fam = _scfy_tool_families(text)
    if not fam:
        return SHORT[:]  # 未命中任何族 ⇒ scfy 全量
    return [s for s in SHORT if _tool_in_families(s, fam)]


CASES = [
    ("Q1 抢救性记录", "四川的非遗抢救性记录做了多少？被抢救的传承人民族和年龄结构是怎样的？",
     ["rescue_num", "rescue_record_type_list", "rescue_people_and_fund",
      "rescue_object_data", "rescue_outcome_list"],
     ["learning_facilities_num"]),
    ("Q2 传习设施", "四川全省的非遗传习设施总共有多少？哪个市州最多？",
     ["learning_facilities_num", "learning_facilities_area_count"],
     ["rescue_num"]),
    ("Q3 项目统计", "成都统计口径下有哪些非遗名录项目？",
     ["nmch_project_type_circular_info_list", "inheritor_type_circular",
      "inheritor_type_circular_info_list"],
     ["rescue_num", "learning_facilities_num"]),
    ("Q4 传承人(防误伤)", "成都有哪些非遗传承人？",
     ["inheritor_list_by_area"],
     ["rescue_num", "learning_facilities_num", "nmch_project_type_circular_info_list"]),
    ("Q5 保护区", "四川省有哪些文化生态保护区？",
     ["eco_area_top_list", "eco_pager_image"],
     ["rescue_num"]),
    ("Q6 非遗工坊", "四川非遗工坊的分布和类别情况怎么样？",
     ["shop_pie_and_stores", "shop_map_chart", "shop_category_sum", "shop_table"],
     ["rescue_num"]),
]


def main() -> int:
    ok = True
    for name, text, must_have, must_not in CASES:
        fam = _scfy_tool_families(text)
        kept = tools_for(text)
        print(f"\n== {name}  族={sorted(fam) or '无(全量)'}  放行 {len(kept)}/{len(SHORT)}")
        for t in must_have:
            good = t in kept
            print(f"   {'✓' if good else '✗'} 必须放行 {t}")
            ok = ok and good
        for t in must_not:
            good = t not in kept
            print(f"   {'✓' if good else '✗'} 必须拦掉 {t}")
            ok = ok and good

    # 顺带确认 filter_mcp_tools_by_intent 走的是同一条判据（防止改了函数忘了改调用点）
    fake = [{"function": {"name": f"mcp__scfy__{s}"}} for s in SHORT]
    fake.append({"function": {"name": "web_search"}})
    kept, hint = filter_mcp_tools_by_intent(
        fake, "四川的非遗抢救性记录做了多少？", scfy_available=True)
    names = [t["function"]["name"] for t in kept]
    print(f"\n== 端到端 filter_mcp_tools_by_intent  hint={hint}")
    print(f"   放行 {len(names)} 个；含 rescue_num={'mcp__scfy__rescue_num' in names}；"
          f"含 web_search={'web_search' in names}")
    if "mcp__scfy__rescue_num" not in names:
        ok = False
        print("   ✗ rescue_num 未被放行")

    print(f"\n[结果] {'全部通过' if ok else '存在失败项'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
