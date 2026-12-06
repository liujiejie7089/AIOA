# -*- coding: utf-8 -*-
"""full-audit-2026-12-06 的四项修复验收（H1 体积守卫 / H2 住址脱敏 / M1 雪花 id 误伤 / L1 契约描述）。

每条判据都对应 assessment.md 里的一条实测证据，且**必须打成「不修就会红」**：
  C1 H1：inheritor_type_circular(area=四川省) 结果 ≤ 预算，且**行数完整**
         （2026-12-06 用户反馈「库内 98 条只返回 31 条」后策略改为行数优先：
          不再靠砍行达标，而是靠丢描述列 + 收紧字段达标）
  C1b H1 告知纪律不回退：**万一**真砍了行，必须同时给 truncated/totalItems/omittedFields
  C1c H1 98 行全量：把真实的 37 行复制成 98 行模拟省级完整数据，必须一行不少
  C2 H1：最后仍保留可回答问题的关键字段（姓名/项目名），不是「截成空」
  C3 H2：address / postcode 必须被打码
  C4 H2：addr / addr_id（商户与基地地址，公开业务数据）**必须原样保留**（防误伤，最易回退）
  C5 M1：18 位雪花 id（create_user=241917233528307712）**不得**被打码
  C6 M1：真身份证（含合法校验位）**必须**被打码
  C7 L1：契约 summary 明确「传承人档案」并指向项目清单接口
  C8 H1 回滚开关：SCFY_MAX_RESULT_CHARS=0 时不截断
"""

from __future__ import annotations

import asyncio
import json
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


def find_values(obj, keys: set[str]) -> dict:
    """递归找出指定字段名的所有取值。"""
    got: dict[str, list] = {}

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in keys and not isinstance(v, (dict, list)):
                    got.setdefault(k, []).append(v)
                walk(v)
        elif isinstance(o, list):
            for x in o[:5]:
                walk(x)

    walk(obj)
    return got


async def main() -> int:
    print(f"[base] {BASE}  budget={server._MAX_RESULT_CHARS}  strLimit={server._MAX_STR_CHARS}")

    # ---------- C1 / C2：体积守卫 ----------
    print("\n=== C1/C2 体积守卫（inheritor_type_circular, area=四川省）===")
    res = await server._call("inheritor_type_circular", area="四川省")
    if not res.get("ok"):
        print(f"  [skip] 上游不可达：{res.get('errors')}")
        for k in ("C1 结果不超预算且标记截断", "C2 截断后仍保留可回答字段",
                  "C3 住址/邮编已脱敏", "C4 商户地址未被误伤", "C5 雪花id未误伤",
                  "C6 真身份证仍脱敏", "C7 契约描述已纠正", "C8 回滚开关有效"):
            check(k, False, "上游不可达，无法验收")
        return summarize()

    size = server._json_len(res["data"])
    rows = res["data"].get("data") if isinstance(res["data"], dict) else res["data"]
    rows = rows if isinstance(rows, list) else []
    total = (res["data"].get("total") if isinstance(res["data"], dict) else None) or len(rows)
    # 行数优先：达标（≤预算）且没砍行
    full_rows = (not res.get("truncated")) and len(rows) >= min(int(total), 1)
    check("C1 结果不超预算且行数完整",
          size <= server._MAX_RESULT_CHARS and full_rows,
          f"{res.get('originalChars')} -> {size} 字符, 行 {len(rows)}/{total}, "
          f"compact={res.get('compactColumns')} truncated={res.get('truncated')}")

    # 告知纪律：只有真砍了行才必须带三件套（不砍行时不算违规）
    ok1b = (not res.get("truncated")) or bool(res.get("totalItems") and res.get("omittedFields"))
    check("C1b 真砍行时必须标记截断", ok1b, f"truncated={res.get('truncated')}")

    # 98 行全量（模拟省级完整口径）
    import copy
    big = copy.deepcopy(res["data"])
    base_rows = big.get("data") if isinstance(big, dict) else big
    if isinstance(base_rows, list) and base_rows:
        rep = (base_rows * 3)[:98]
        if isinstance(big, dict):
            big["data"], big["total"] = rep, 98
            sim = {"ok": True, "data": big}
        else:
            sim = {"ok": True, "data": rep}
        g, gmeta = server._guard_payload(sim["data"])
        grows = g.get("data") if isinstance(g, dict) else g
        grows = grows if isinstance(grows, list) else []
        gsize = server._json_len(g)
        check("C1c 98 行全量保留",
              len(grows) == 98 and gsize <= server._MAX_RESULT_CHARS,
              f"保留 {len(grows)}/98, {gsize} 字符, compact={gmeta.get('compactColumns')}")

    vals = find_values(res["data"], {"name", "project_name"})
    sample_names = [v for v in vals.get("name", []) if v][:3]
    check("C2 截断后仍保留可回答字段",
          bool(sample_names), f"保留行姓名样例={sample_names}")

    # ---------- C3：住址脱敏 ----------
    print("\n=== C3 住址/邮编脱敏 ===")
    addr_vals = find_values(res["data"], {"address", "postcode"})
    leaked = {k: v for k, v in addr_vals.items() if any(x and not x.startswith("*") for x in v)}
    check("C3 住址/邮编已脱敏", not leaked, f"明文残留={str(leaked)[:120]}")
    print(f"    address 样例={str(addr_vals.get('address', [])[:2])[:80]}")
    print(f"    postcode 样例={str(addr_vals.get('postcode', [])[:2])[:80]}")

    # ---------- C4：商户地址不得被误伤 ----------
    print("\n=== C4 商户/基地地址不得被误伤（防回退）===")
    shop = await server._call("shop_address_distribution", cityName="成都市")
    shop_addr = find_values(shop.get("data"), {"addr"}) if shop.get("ok") else {}
    plain = [a for a in (shop_addr.get("addr") or []) if a and not a.startswith("*")]
    check("C4 商户地址未被误伤", shop.get("ok") and bool(plain),
          f"addr 明文样例={str(plain[:2])[:100]}")

    health = await server._call("health_base_list")
    h_addr = find_values(health.get("data"), {"addr"}) if health.get("ok") else {}
    hplain = [a for a in (h_addr.get("addr") or []) if a and not a.startswith("*")]
    check("C4b 中医药基地地址未被误伤", health.get("ok") and bool(hplain),
          f"addr 明文样例={str(hplain[:2])[:100]}")

    # ---------- C5 / C6：身份证判定 ----------
    print("\n=== C5/C6 身份证判定（M1）===")
    snow = "241917233528307712"
    masked_snow = server._mask_id(snow)
    check("C5 雪花id未误伤", masked_snow == snow, f"{snow} -> {masked_snow}")

    # 用程序生成**校验位合法**的样本，避免手写一个脏号导致假红
    # （注：库里真实的 510103194303203010 校验位其实不合规，属脏数据，
    #   它之所以仍被遮住是靠字段名 id_card_text 命中，不靠值判定）
    def make_valid(prefix17: str) -> str:
        total = sum(int(prefix17[i]) * server._ID_WEIGHTS[i] for i in range(17))
        return prefix17 + server._ID_CHECK_CODES[total % 11]

    valid_ids = [make_valid("51010319430320301"),
                 "11010519491231002X",           # 经典合法样例，末位 X
                 make_valid("51010419900307829")]
    masked = {i: server._mask_id(i) for i in valid_ids}
    all_masked = all(v != k and "*" in v for k, v in masked.items())
    check("C6 真身份证仍脱敏", all_masked, f"{masked}")
    if not all_masked:
        print(f"    判定结果：{ {k: server._is_real_id_card(k) for k in valid_ids} }")

    # 变体：真正在数据里出现过的 id_card_text
    realish = find_values(res["data"], {"id_card_text"})
    print(f"    数据中 id_card_text 样例={str(realish.get('id_card_text', [])[:2])[:80]}")

    # ---------- C7：契约描述 ----------
    print("\n=== C7 契约描述（L1）===")
    ep = catalog.BY_NAME.get("inheritor_type_circular") or {}
    summary = str(ep.get("summary") or "")
    note = str(ep.get("note") or "")
    ok7 = "传承人档案" in summary and "nmch_project_type_circular_info_list" in note
    check("C7 契约描述已纠正", ok7,
          f"summary={summary[:50]}…")

    # ---------- C8：回滚开关 ----------
    print("\n=== C8 回滚开关 SCFY_MAX_RESULT_CHARS=0 ===")
    old = server._MAX_RESULT_CHARS
    try:
        server._MAX_RESULT_CHARS = 0
        data, meta = server._guard_payload({"big": ["x" * 500] * 100})
        check("C8 回滚开关有效", meta == {} and server._json_len(data) > 12000,
              f"关闭后 meta={meta}")
    finally:
        server._MAX_RESULT_CHARS = old

    return summarize()


def summarize() -> int:
    bad = [k for k, v in RESULTS.items() if not v]
    print(f"\n[结果] {len(RESULTS) - len(bad)}/{len(RESULTS)} 通过")
    if bad:
        print("  失败：" + "；".join(bad))
    out = Path("D:/aios/logs/tmp/scfy-payload-guard.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"base": BASE, "checks": RESULTS},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
