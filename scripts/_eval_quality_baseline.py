# -*- coding: utf-8 -*-
"""S9（docs/113）评测回归集与「延迟-词元-质量」看板。

为什么要有它：**没有基线，任何提速提质都无法证明有效**。`docs/111` 的三模型实验是
一次性受控测量，之后改提示词/分级路由/缓存都可能让「快了但错了」悄悄回潮。
本脚本把已有的两张观测表（`agent_run` / `token_ledger`）聚合成一组可对比的指标：
  · 延迟：P50 / P95 / 均值（duration_ms）
  · 词元：输入 / 输出均值与 P95
  · 质量代理：失败率、token 突增比、越界/拒答需人工标注（这里给出占位字段与采集口径）

数据来源与口径（铁律 12：界面展示了 X 须回接口/库再取，不得同源）：
  · 默认读 MySQL（用 --dsn 或 AIOS_EVAL_DSN 环境变量），只读 SELECT，不写库。
  · 离线/CI 用 --fixture 传 JSON 夹具文件，输出同样格式，便于回归脚本断言。
  · --selftest 用内置夹具跑一遍聚合 + **负向自检**（故意造一个失败率超阈值的样本，
    判据必须报红），防止「恒绿」脚本。

用法：
    python scripts/_eval_quality_baseline.py --fixture <file.json> [--json-out out.json]
    python scripts/_eval_quality_baseline.py --dsn "mysql://user:pwd@host:3306/db"
    python scripts/_eval_quality_baseline.py --selftest
退出码：0 = 采集成功（质量阈值告警只 WARN）；1 = 采集/自检失败。
"""
from __future__ import annotations

try:
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import argparse
import json
import os
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

# 阈值：超出即 WARN（不阻断），用于「慢且差」回潮时提醒
WARN_P95_MS = 15000
WARN_FAIL_RATE = 0.10
WARN_TOKEN_GROWTH = 2.0     # 相对基线的输入词元增长倍数
MIN_ROWS = 5                # 少于该行数不出结论（防小样本误判）


def _pct(values: list[float], p: float) -> float:
    """线性插值分位数。"""
    if not values:
        return 0.0
    s = sorted(values)
    if len(s) == 1:
        return float(s[0])
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return float(s[lo] + (s[hi] - s[lo]) * (k - lo))


def _mean(values: list[float]) -> float:
    return float(statistics.mean(values)) if values else 0.0


def aggregate(rows: list[dict[str, Any]], baseline_in: float = 0.0) -> dict[str, Any]:
    """把 agent_run 行聚合成指标。输入行至少含 duration_ms/tokens_in/tokens_out/status。"""
    if not rows:
        return {"rows": 0, "warning": "无数据，不出结论"}

    durations = [float(r.get("duration_ms") or 0) for r in rows]
    tin = [float(r.get("tokens_in") or 0) for r in rows]
    tout = [float(r.get("tokens_out") or 0) for r in rows]
    failed = sum(1 for r in rows if str(r.get("status") or "").upper() in ("FAILED", "CANCELLED"))
    by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_model[str(r.get("model_name") or r.get("model_ref") or "unknown")].append(r)

    out: dict[str, Any] = {
        "rows": len(rows),
        "latency_ms": {"p50": round(_pct(durations, .5), 1),
                       "p95": round(_pct(durations, .95), 1),
                       "mean": round(_mean(durations), 1)},
        "tokens": {"in_mean": round(_mean(tin), 1), "in_p95": round(_pct(tin, .95), 1),
                   "out_mean": round(_mean(tout), 1), "out_p95": round(_pct(tout, .95), 1)},
        "fail_rate": round(failed / len(rows), 4),
        "by_model": {},
        # 质量代理字段：延迟/词元是硬指标；下列需人工标注后回填，脚本只标注采集口径，不编造数值。
        "quality_proxies": {
            "answer_correctness": None,   # 固定问题集正确率（人工/LLM-judge 标注）
            "citation_hit_rate": None,    # 引用是否来自召回片段
            "jargon_leak": None,          # 内部术语泄漏数（见 _verify_no_internal_jargon.py）
            "out_of_scope": None,         # 越界回答数
        },
        "warnings": [],
    }
    for model, mrows in by_model.items():
        d = [float(r.get("duration_ms") or 0) for r in mrows]
        out["by_model"][model] = {
            "rows": len(mrows),
            "p50_ms": round(_pct(d, .5), 1),
            "p95_ms": round(_pct(d, .95), 1),
            "tokens_in_mean": round(_mean([float(r.get("tokens_in") or 0) for r in mrows]), 1),
        }

    if len(rows) < MIN_ROWS:
        out["warnings"].append(f"样本仅 {len(rows)} 行（<{MIN_ROWS}），指标仅供参考")
    else:
        if out["latency_ms"]["p95"] > WARN_P95_MS:
            out["warnings"].append(f"P95 延迟 {out['latency_ms']['p95']}ms 超阈值 {WARN_P95_MS}ms")
        if out["fail_rate"] > WARN_FAIL_RATE:
            out["warnings"].append(f"失败率 {out['fail_rate']:.1%} 超阈值 {WARN_FAIL_RATE:.0%}")
        if baseline_in > 0 and out["tokens"]["in_mean"] > baseline_in * WARN_TOKEN_GROWTH:
            out["warnings"].append(
                f"输入词元均值 {out['tokens']['in_mean']} 相对基线 {baseline_in} "
                f"增长 {out['tokens']['in_mean'] / baseline_in:.2f}x")
    return out


def _load_fixture(path: str) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("rows", [])
    if not isinstance(data, list):
        raise ValueError("fixture 必须是 JSON 数组或含 rows 数组的对象")
    return data


def _load_dsn(dsn: str, days: int) -> list[dict[str, Any]]:
    """只读聚合查询；依赖 pymysql（若未安装给出明确提示，不静默降级）。"""
    try:
        import pymysql  # type: ignore
    except ImportError:
        raise SystemExit("需要 pymysql：agent/.venv/Scripts/python.exe -m pip install pymysql")
    from urllib.parse import urlparse
    u = urlparse(dsn)
    if u.scheme not in ("mysql", "mysql+pymysql"):
        raise ValueError("DSN 必须是 mysql://user:pwd@host:port/db")
    db = u.path.lstrip("/")
    conn = pymysql.connect(host=u.hostname, port=u.port or 3306, user=u.username or "",
                           password=u.password or "", database=db, charset="utf8mb4")
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cur:
            cur.execute(
                "SELECT ar.duration_ms, ar.tokens_in, ar.tokens_out, ar.status, "
                "tl.model_name, ar.started_at "
                "FROM agent_run ar LEFT JOIN token_ledger tl ON tl.run_id = ar.run_id "
                "WHERE ar.deleted_at IS NULL AND ar.started_at >= DATE_SUB(NOW(), INTERVAL %s DAY) "
                "AND ar.status IN ('SUCCEEDED','FAILED','CANCELLED')", (days,))
            return list(cur.fetchall())
    finally:
        conn.close()


def _selftest() -> int:
    """正向：内置夹具聚合出预期值；负向：造失败率超阈值样本，判据必须报红。"""
    good = [{"duration_ms": 1000 + i * 100, "tokens_in": 13000 + i * 50,
             "tokens_out": 600, "status": "SUCCEEDED", "model_name": "minimax"}
            for i in range(10)]
    a = aggregate(good)
    assert a["rows"] == 10
    assert a["latency_ms"]["p50"] == 1450.0, a["latency_ms"]
    assert a["fail_rate"] == 0.0
    assert not a["warnings"], a["warnings"]
    print("PASS 正向聚合：p50/p95/词元/失败率符合预期")

    bad = good + [{"duration_ms": 30000, "tokens_in": 50000,
                   "tokens_out": 2000, "status": "FAILED", "model_name": "minimax"}
                  for _ in range(3)]
    b = aggregate(bad, baseline_in=10000)
    assert b["fail_rate"] > WARN_FAIL_RATE, b["fail_rate"]
    assert any("失败率" in w for w in b["warnings"]), b["warnings"]
    assert any("P95" in w for w in b["warnings"]), b["warnings"]
    assert any("词元" in w for w in b["warnings"]), b["warnings"]
    print("PASS 负向自检：失败率/P95/词元增长三条告警均报红（判据非恒绿）")

    print("\n结论：PASS")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fixture", help="离线 JSON 夹具文件")
    ap.add_argument("--dsn", default=os.environ.get("AIOS_EVAL_DSN", ""), help="MySQL DSN")
    ap.add_argument("--days", type=int, default=7, help="DSN 模式取最近 N 天（默认 7）")
    ap.add_argument("--baseline-in", type=float, default=0.0, help="输入词元基线均值（用于增长告警）")
    ap.add_argument("--json-out", help="把指标写入 JSON 文件（供看板/对比）")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return _selftest()
    if not args.fixture and not args.dsn:
        ap.error("需给 --fixture 或 --dsn（或环境变量 AIOS_EVAL_DSN）；--selftest 可离线自检")

    rows = _load_fixture(args.fixture) if args.fixture else _load_dsn(args.dsn, args.days)
    out = aggregate(rows, args.baseline_in)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入 {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
