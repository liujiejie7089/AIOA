# -*- coding: utf-8 -*-
"""2026-12-06「DeepSeek/豆包说泸州 254 人，我们系统说 68 人」的口径对齐验收。

根因链（实测钉死）：
  · 外部 254 = 泸州官方 2026-05 口径「国家级 7 + 省级 64 + 市级 183」；
  · 库内泸州全市 = 94（国家级 2 + 省级 63 + 市级 29），来自不传 name 的 21 市州行；
  · 68 = `inheritor_count_by_area(name="泸州市")` 返回的**7 个下辖区县**加总
    （国 2 + 省 54 + 市 12）—— 26 条记录没有区县归属，区县行统计不到；
  · 模型拿到 7 行区县就加总当总数，于是答 68（还把加总算错过一次成 78）。

判据：
  C1 name=泸州市 返回区县行，且回包带 cityTotal=94 + notice（确定性纠偏）
  C2 区县加总(68) ≠ 全市(94)，差距专门写在 notice 里
  C3 不传 name 返回 21 个市州（不是 23 —— 上游对达州市返回 3 行，2 行是历史空壳）
  C4 全省合计 1532 与去重前一致（去重只删空壳行，不丢数据）
  C5 name=四川省 不做纠偏（那 23 行 all 全 0，纠不了，靠契约描述劝退）
  C6 契约里 name 参数不得再有示例值（老 example="四川省" 正是教模型踩坑的元凶）
  C7 含接口话术的括号整块删，业务句与数字必须留下
  C8 裸「权威」不得被清洗削掉（真机曾产出「当前最的官方统计口径」）
  C9 「数据来源：」只删前缀，同一单元格里的 94 不能跟着丢
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

BASE = os.environ.get("AIOS_SCFY_BASE_URL", "https://szbhpt.tsichuan.com/scfy")
os.environ["AIOS_SCFY_ACCESS_CHECK"] = "0"
os.environ["AIOS_SCFY_BASE_URL"] = BASE
sys.path.insert(0, str(Path("D:/aios/mcp-hub").resolve()))

from mcp_hub.scfy import catalog, server  # noqa: E402

RESULTS: dict[str, bool] = {}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS[name] = ok
    print(("  ✓ " if ok else "  ✗ ") + name + (f"  [{detail}]" if detail else ""))


async def main() -> int:
    print(f"[base] {BASE}")

    print("\n=== C1/C2 传市州名：区县行 + 全市总数纠偏 ===")
    r = await server._call("inheritor_count_by_area", name="泸州市")
    if not r.get("ok"):
        print(f"  [skip] 上游不可达：{r.get('errors')}")
        for k in ("C1 返回区县行且带 cityTotal", "C2 区县加总与全市总数在 notice 里点明",
                  "C3 不传 name 返回 21 市州", "C4 全省合计不变", "C5 name=四川省 不纠偏",
                  "C6 契约 name 无示例值", "C7 正文清洗不吃掉业务句",
                  "C8 裸「权威」不被删", "C9 删前缀留数字"):
            check(k, False, "上游不可达")
        return summarize()

    rows = r.get("data") or []
    ct = r.get("cityTotal") or {}
    sub = sum(int(x.get("all") or 0) for x in rows if isinstance(x, dict))
    check("C1 返回区县行且带 cityTotal",
          len(rows) == 7 and str(ct.get("short_name")) == "泸州市" and int(ct.get("all") or 0) == 94,
          f"{len(rows)} 行区县, cityTotal.all={ct.get('all')}, 加总={sub}")

    notice = str(r.get("notice") or "")
    check("C2 区县加总与全市总数在 notice 里点明",
          bool(notice) and "94" in notice and str(sub) in notice and "不是全市总数" in notice,
          f"notice={notice[:60]}…")
    print("    notice:", notice)

    print("\n=== C3/C4 不传 name：21 市州 + 去重 ===")
    r2 = await server._call("inheritor_count_by_area")
    rows2 = r2.get("data") or []
    names = [x.get("short_name") for x in rows2]
    total = sum(int(x.get("all") or 0) for x in rows2)
    check("C3 不传 name 返回 21 市州",
          len(rows2) == 21 and len(set(names)) == 21,
          f"{len(rows2)} 行 / {len(set(names))} 个不重复, deduped={r2.get('dedupedRows')}")
    check("C4 全省合计不变", total == 1532, f"合计={total}")

    print("\n=== C5 name=四川省 ===")
    r3 = await server._call("inheritor_count_by_area", name="四川省")
    check("C5 name=四川省 不纠偏", not r3.get("notice"),
          f"rows={len(r3.get('data') or [])} notice={str(r3.get('notice'))[:40]}")

    print("\n=== C6 契约：name 不得有示例值 ===")
    ep = catalog.BY_NAME.get("inheritor_count_by_area") or {}
    prop = ((ep.get("inputSchema") or {}).get("properties") or {}).get("name") or {}
    check("C6 契约 name 无示例值",
          not prop.get("example") and "不要传" in str(prop.get("description") or ""),
          f"example={prop.get('example')}")

    print("\n=== C7 正文清洗：括号内的接口话术不能让业务句一起消失 ===")
    from aios_ai.graph.answer_sanitize import strip_internal_jargon  # noqa: E402
    src = "泸州市共有 94 名非遗传承人（数据来源：四川非遗管理平台接口，2026年最新纳统数据）。"
    out = strip_internal_jargon(src)
    check("C7 正文清洗不吃掉业务句", "94" in out and "接口" not in out and "）" not in out,
          f"out={out!r}")

    print("\n=== C8 正文清洗不得把「最权威」削成「最」（2026-12-06 真机回归） ===")
    # 成因：`权威(?:统计|数据)?` 的后缀可选，裸「权威」也被删，答案里出现用户可见错别字
    # 「是当前最的官方统计口径」。修饰词只认「权威统计」「权威数据」两个完整词组。
    src8 = "该数据覆盖泸州市全域，是当前最权威的官方统计口径。"
    out8 = strip_internal_jargon(src8)
    check("C8 裸「权威」不被删", "最权威" in out8 and "最的" not in out8, f"out={out8!r}")

    print("\n=== C9 「数据来源：」前缀只删前缀，不连数字一起丢 ===")
    src9 = "| **合计** | **94 个** | 数据来源：该数据覆盖泸州市全域，是当前最权威的官方统计口径。"
    out9 = strip_internal_jargon(src9)
    check("C9 删前缀留数字", "数据来源" not in out9 and "94" in out9, f"out={out9!r}")

    return summarize()


def summarize() -> int:
    bad = [k for k, v in RESULTS.items() if not v]
    print(f"\n[结果] {len(RESULTS) - len(bad)}/{len(RESULTS)} 通过")
    if bad:
        print("  失败：" + "；".join(bad))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.path.insert(0, str(Path("D:/aios/agent").resolve()))
    sys.exit(asyncio.run(main()))
